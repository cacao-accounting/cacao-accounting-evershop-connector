# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Servicios de integración entre Cacao Accounting y EverShop.

El conector reutiliza el catálogo comercial del core para precios,
disponibilidad y grupos de variantes, y los servicios O2C para crear órdenes de
venta. Solo escribe en sus propias tablas ``evershop_*``; los documentos y
ledgers del core se crean por sus servicios oficiales.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from typing import Any, Iterable, Mapping, Sequence

from flask_babel import gettext as _
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from cacao_accounting.audit_trail_service import log_task_event
from cacao_accounting.database import (
    CompanyParty,
    Currency,
    EcommerceProductGroup,
    EcommerceProductGroupItem,
    Item,
    Party,
    SalesOrder,
    SalesOrderItem,
    database,
)
from cacao_accounting.ecommerce_catalog import (
    CatalogError,
    CatalogGroup,
    get_catalog_availability,
    get_catalog_group,
    get_catalog_item,
    get_catalog_price,
    validate_catalog_scope,
)
from cacao_accounting.runtime_mode import is_desktop_mode
from cacao_accounting.inventario.service import InsufficientStockError
from cacao_accounting.ventas.services import create_sales_order_from_lines

from .client import (
    EverShopClient,
    EverShopError,
    normalize_evershop_uuid,
    validate_store_url,
    verify_webhook_signature,
)
from .crypto import decrypt_secret, encrypt_secret
from .models import (
    EcommerceAttributeMap,
    EcommerceConnection,
    EcommerceGroupMap,
    EcommerceOptionMap,
    EcommerceOrderMap,
    EcommerceOrderCompensation,
    EcommerceProductMap,
    EcommerceSyncJob,
    EcommerceWebhookEvent,
)

MAX_WEBHOOK_BYTES = 1024 * 1024
MAX_SYNC_ATTEMPTS = 5
GROUP_SYNC_TOPIC = "catalog_sync"


class ConnectorError(RuntimeError):
    """Fallo controlado del conector con código estable para la interfaz."""

    def __init__(self, message: str, *, code: str = "connector_error", status_code: int = 400) -> None:
        """Conserva el mensaje visible y el código de error."""
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def require_cloud() -> None:
    """Bloquea toda operación del conector en modo Desktop."""
    if is_desktop_mode():
        raise ConnectorError(_("La integración con EverShop solo está disponible en modo Cloud."), status_code=404)


def _audit_connection(connection: EcommerceConnection, action: str, comment: str | None = None) -> None:
    """Registra auditoría sin incluir credenciales cifradas."""
    snapshot = {
        "id": connection.id,
        "document_type": "evershop_connection",
        "company": connection.company,
        "store_url": connection.store_url,
        "price_list_id": connection.price_list_id,
        "warehouse": connection.warehouse,
        "currency": connection.currency,
        "is_active": connection.is_active,
    }
    log_task_event(snapshot, action, comment or _("Configuración de conexión EverShop actualizada."))


def get_connection(connection_id: str, *, company: str | None = None) -> EcommerceConnection:
    """Carga una conexión y, si se indica, exige que pertenezca a la compañía."""
    connection = database.session.get(EcommerceConnection, str(connection_id or "").strip())
    if connection is None:
        raise ConnectorError(_("La conexión EverShop no existe."), code="connection_not_found", status_code=404)
    if company is not None and connection.company != company:
        raise ConnectorError(_("La conexión no pertenece a la compañía indicada."), code="scope_error", status_code=403)
    return connection


def list_connections(companies: Iterable[str] | None = None) -> list[EcommerceConnection]:
    """Lista conexiones visibles para las compañías autorizadas."""
    query = select(EcommerceConnection).order_by(EcommerceConnection.created)
    allowed = [code for code in (companies or []) if code]
    if allowed:
        query = query.where(EcommerceConnection.company.in_(allowed))
    return list(database.session.execute(query).scalars())


def _require_currency(currency: str | None) -> str:
    """Valida que la moneda exista y esté activa."""
    code = str(currency or "").strip()
    row = database.session.execute(select(Currency).filter_by(code=code)).scalar_one_or_none()
    if row is None or not row.active:
        raise ConnectorError(_("La moneda de la conexión no es válida."), code="currency_invalid", status_code=400)
    return code


def _optional_party(customer_id: str | None, company: str) -> str | None:
    """Valida el cliente por defecto y su vínculo vigente con la compañía."""
    value = str(customer_id or "").strip() or None
    if value is None:
        return None
    party = database.session.get(Party, value)
    membership = database.session.execute(
        select(CompanyParty.id).filter_by(party_id=value, company=company, is_active=True)
    ).first()
    if party is None or not party.is_active or not party.is_customer or membership is None:
        raise ConnectorError(
            _("El cliente por defecto no está habilitado para la compañía."),
            code="customer_invalid",
        )
    return value


def _optional_shipping_item(item_code: str | None) -> str | None:
    """Valida el artículo de flete usado para importar pedidos con envío."""
    value = str(item_code or "").strip() or None
    if value is None:
        return None
    item = database.session.execute(select(Item).filter_by(code=value)).scalar_one_or_none()
    if item is None or not item.is_active or not item.is_sale_item:
        raise ConnectorError(_("El artículo de flete no está habilitado para venta."), code="shipping_item_invalid")
    return value


def validate_connection_scope(
    company: str,
    price_list_id: str,
    warehouse: str,
    currency: str,
    customer_id: str | None = None,
    shipping_item_code: str | None = None,
) -> None:
    """Valida compañía, lista, bodega, moneda, cliente y artículo de flete."""
    try:
        validate_catalog_scope(company, price_list_id=price_list_id, warehouse_code=warehouse)
    except CatalogError as exc:
        raise ConnectorError(str(exc), code=exc.code, status_code=exc.status_code) from exc
    _require_currency(currency)
    _optional_party(customer_id, company)
    _optional_shipping_item(shipping_item_code)


def _existing_connection(connection_id: str | None, company: str) -> EcommerceConnection | None:
    """Carga la conexión a editar y protege la compañía propietaria."""
    existing = get_connection(connection_id) if connection_id else None
    if existing is not None and existing.company != company:
        raise ConnectorError(_("La compañía de la conexión no se puede cambiar."), code="company_immutable", status_code=403)
    return existing


def _new_connection(company: str, email: str, password: str | None, webhook_secret: str) -> EcommerceConnection:
    """Construye una conexión nueva con sus secretos cifrados."""
    if not email or not password:
        raise ConnectorError(_("El usuario y la contraseña de EverShop son obligatorios."), code="credentials_required")
    return EcommerceConnection(
        company=company,
        api_email_encrypted=encrypt_secret(email),
        api_password_encrypted=encrypt_secret(str(password)),
        webhook_secret_encrypted=encrypt_secret(webhook_secret) if webhook_secret else None,
    )


def _apply_connection_fields(
    connection: EcommerceConnection,
    *,
    store_url: str,
    price_list_id: str,
    warehouse: str,
    currency: str,
    attribute_group_id: int,
    package_id: int | None,
    customer_id: str | None,
    shipping_item_code: str | None,
    visibility: str,
    import_orders: bool,
    inventory_sync_enabled: bool,
    is_active: bool,
) -> None:
    """Asigna los campos editables comunes a creación y edición."""
    connection.store_url = store_url
    connection.price_list_id = price_list_id
    connection.warehouse = warehouse
    connection.currency = currency
    connection.attribute_group_id = int(attribute_group_id)
    connection.package_id = int(package_id) if package_id else None
    connection.default_customer_id = customer_id
    connection.shipping_item_code = shipping_item_code
    connection.visibility = str(visibility or "1")
    connection.import_orders = bool(import_orders)
    connection.inventory_sync_enabled = bool(inventory_sync_enabled)
    connection.is_active = bool(is_active)


def _update_connection_secrets(
    connection: EcommerceConnection,
    email: str,
    password: str | None,
    webhook_secret: str,
) -> None:
    """Actualiza solo los secretos informados en una edición."""
    if email:
        connection.api_email_encrypted = encrypt_secret(email)
    if password:
        connection.api_password_encrypted = encrypt_secret(str(password))
    if webhook_secret:
        connection.webhook_secret_encrypted = encrypt_secret(webhook_secret)


def save_connection(
    *,
    company: str,
    store_url: str,
    email: str | None,
    password: str | None,
    price_list_id: str,
    warehouse: str,
    currency: str,
    attribute_group_id: int,
    package_id: int | None = None,
    customer_id: str | None = None,
    shipping_item_code: str | None = None,
    visibility: str = "1",
    import_orders: bool = True,
    inventory_sync_enabled: bool = False,
    is_active: bool = False,
    webhook_secret: str | None = None,
    connection_id: str | None = None,
) -> EcommerceConnection:
    """Crea o actualiza una conexión con credenciales cifradas.

    En actualizaciones, un usuario, contraseña o secreto de webhook vacío
    conserva el valor existente. El secreto de webhook lo genera EverShop y se
    guarda cifrado; nunca se devuelve desde la interfaz.
    """
    require_cloud()
    normalized_url = validate_store_url(store_url)
    validate_connection_scope(
        company,
        price_list_id,
        warehouse,
        currency,
        customer_id=customer_id,
        shipping_item_code=shipping_item_code,
    )
    if int(attribute_group_id or 0) <= 0:
        raise ConnectorError(_("El grupo de atributos de EverShop es obligatorio."), code="attribute_group_required")
    normalized_email = str(email or "").strip()
    normalized_secret = str(webhook_secret or "").strip()
    existing = _existing_connection(connection_id, company)
    connection = existing or _new_connection(company, normalized_email, password, normalized_secret)
    _apply_connection_fields(
        connection,
        store_url=normalized_url,
        price_list_id=price_list_id,
        warehouse=warehouse,
        currency=currency,
        attribute_group_id=attribute_group_id,
        package_id=package_id,
        customer_id=customer_id,
        shipping_item_code=shipping_item_code,
        visibility=visibility,
        import_orders=import_orders,
        inventory_sync_enabled=inventory_sync_enabled,
        is_active=is_active,
    )
    if existing is not None:
        _update_connection_secrets(connection, normalized_email, password, normalized_secret)
    database.session.add(connection)
    database.session.flush()
    _audit_connection(connection, "created" if existing is None else "updated")
    database.session.commit()
    return connection


def connection_client(connection: EcommerceConnection) -> EverShopClient:
    """Construye un cliente autenticado y persiste tokens renovados cifrados."""

    def token_sink(access: str, refresh: str | None, expires_at: datetime | None) -> None:
        connection.access_token_encrypted = encrypt_secret(access)
        if refresh:
            connection.refresh_token_encrypted = encrypt_secret(refresh)
        connection.token_expires_at = expires_at

    return EverShopClient(
        connection.store_url,
        decrypt_secret(connection.api_email_encrypted),
        decrypt_secret(connection.api_password_encrypted),
        access_token=decrypt_secret(connection.access_token_encrypted) if connection.access_token_encrypted else None,
        refresh_token=decrypt_secret(connection.refresh_token_encrypted) if connection.refresh_token_encrypted else None,
        token_sink=token_sink,
    )


def test_connection(connection: EcommerceConnection) -> dict[str, Any]:
    """Prueba autenticación y acceso administrativo de una conexión."""
    require_cloud()
    client = connection_client(connection)
    client.test_connection()
    connection.last_sync_at = datetime.now(tz=UTC)
    database.session.commit()
    return {"ok": True}


def _slug(value: str, fallback: str = "item") -> str:
    """Convierte un texto a la clave de URL aceptada por EverShop."""
    normalized = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    return slug[:200] or fallback


def _attribute_code(property_code: str) -> str:
    """Genera un código de atributo estable y con espacio de nombres de Cacao."""
    slug = re.sub(r"[^a-z0-9_]+", "_", _slug(property_code, "axis").replace("-", "_"))
    return f"cacao_{slug}"[:100]


def _price_for_evershop(value: Decimal) -> str:
    """Valida que el precio sea representable con dos decimales en EverShop."""
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ConnectorError(_("El precio publicado no es un número válido."), code="price_invalid") from exc
    quantized = price.quantize(Decimal("0.01"))
    if price < 0 or price != quantized:
        raise ConnectorError(
            _("El precio %(price)s no es compatible con la precisión de EverShop.") % {"price": price},
            code="price_precision",
        )
    return f"{quantized:.2f}"


def _quantity_for_evershop(value: Decimal) -> int:
    """Convierte disponibilidad a unidades enteras conservadoras."""
    return max(0, int(Decimal(str(value)).to_integral_value(rounding=ROUND_FLOOR)))


def _product_payload(
    connection: EcommerceConnection,
    *,
    item: Any,
    price: Decimal,
    qty: int,
    attributes: Sequence[Mapping[str, str]],
    create: bool,
) -> dict[str, Any]:
    """Construye el payload REST de un producto administrado por Cacao."""
    payload: dict[str, Any] = {
        "name": item.name,
        "sku": item.code,
        "status": "1",
        "visibility": connection.visibility,
        "price": _price_for_evershop(price),
    }
    if create:
        payload.update(
            {
                "url_key": _slug(item.code, "producto"),
                "group_id": int(connection.attribute_group_id),
            }
        )
    if attributes:
        payload["attributes"] = list(attributes)
    if item.is_stock_item:
        if connection.package_id is None:
            raise ConnectorError(
                _("Configure un paquete de EverShop para publicar artículos con inventario."),
                code="package_required",
            )
        if create:
            payload["package_id"] = int(connection.package_id)
        if connection.inventory_sync_enabled:
            payload.update(
                {
                    "manage_stock": True,
                    "qty": int(qty),
                    "stock_availability": bool(qty > 0),
                }
            )
        else:
            payload.update({"manage_stock": False, "qty": 0, "stock_availability": True})
    else:
        payload.update({"manage_stock": False, "qty": 0, "stock_availability": True})
        if create and not item.is_stock_item:
            payload["no_shipping_required"] = True
    return payload


def _find_or_create_product(
    connection: EcommerceConnection,
    client: EverShopClient,
    item_code: str,
    payload_factory: Any,
) -> EcommerceProductMap:
    """Publica o actualiza un producto y conserva el mapeo externo idempotente.

    ``payload_factory`` recibe ``create=True/False`` para no enviar en un PATCH
    campos editoriales como la clave de URL, que pertenecen a EverShop.
    """
    mapping = database.session.execute(
        select(EcommerceProductMap).filter_by(connection_id=connection.id, item_code=item_code)
    ).scalar_one_or_none()
    if mapping is None:
        mapping = EcommerceProductMap(connection_id=connection.id, item_code=item_code, external_product_id=None)
        database.session.add(mapping)
        database.session.flush()
    remote = None
    if not mapping.external_product_id:
        remote = client.find_product_by_sku(item_code)
        if remote:
            mapping.external_product_id = str(remote.get("uuid") or remote.get("productId") or "")
    if mapping.external_product_id:
        client.request("PATCH", f"/products/{mapping.external_product_id}", payload_factory(False))
    else:
        created = client.request("POST", "/products", payload_factory(True))
        data = created.get("data") or {}
        external_id = str(data.get("uuid") or data.get("product_id") or "")
        if not external_id:
            raise EverShopError("EverShop no devolvió el identificador del producto.", code="product_id_missing")
        mapping.external_product_id = external_id
    mapping.is_published = True
    mapping.sync_status = "synced"
    mapping.last_synced_at = datetime.now(tz=UTC)
    mapping.last_error = None
    database.session.flush()
    return mapping


def _group_values(group: CatalogGroup) -> dict[str, dict[str, str]]:
    """Extrae, por eje, los valores y etiquetas visibles usados por el grupo."""
    values: dict[str, dict[str, str]] = {axis: {} for axis in group.axes}
    for member in group.members:
        props = {prop.property_code: prop for prop in member.item.properties}
        for axis in group.axes:
            prop = props.get(axis)
            if prop and prop.value_code not in values[axis]:
                values[axis][prop.value_code] = prop.display_value or prop.value_code
    return values


def _attribute_payload(connection: EcommerceConnection, property_code: str, options: Mapping[str, str]) -> dict[str, Any]:
    """Construye el payload de creación de un atributo de selección."""
    return {
        "attribute_code": _attribute_code(property_code),
        "attribute_name": property_code.replace("_", " ").title()[:100],
        "type": "select",
        "is_required": 1,
        "display_on_frontend": 1,
        "is_filterable": 1,
        "sort_order": 0,
        "groups": [int(connection.attribute_group_id)],
        "options": [{"option_text": label} for label in options.values()],
    }


def _upsert_attribute(
    connection: EcommerceConnection,
    client: EverShopClient,
    property_code: str,
    options: Mapping[str, str],
) -> EcommerceAttributeMap:
    """Aprovisiona un atributo y sus opciones, sin alterar opciones existentes."""
    mapping = database.session.execute(
        select(EcommerceAttributeMap).filter_by(connection_id=connection.id, property_code=property_code)
    ).scalar_one_or_none()
    remote = client.find_attribute_by_code(_attribute_code(property_code))
    if remote is None:
        created = client.request("POST", "/attributes", _attribute_payload(connection, property_code, options))
        data = created.get("data") or {}
        remote = client.find_attribute_by_code(_attribute_code(property_code)) or data
    external_id = str(remote.get("uuid") or remote.get("attributeId") or "")
    if not external_id:
        raise EverShopError("EverShop no devolvió el identificador del atributo.", code="attribute_id_missing")
    if mapping is None:
        mapping = EcommerceAttributeMap(
            connection_id=connection.id,
            property_code=property_code,
            external_attribute_id=external_id,
            external_attribute_name=str(remote.get("attributeName") or property_code),
        )
        database.session.add(mapping)
        database.session.flush()
    else:
        mapping.external_attribute_id = external_id
    remote_options = {
        str(option.get("optionText") or "").strip().casefold(): str(option.get("attributeOptionId") or "")
        for option in (remote.get("options") or [])
        if option.get("attributeOptionId")
    }
    for value_code, label in options.items():
        option_id = remote_options.get(label.strip().casefold())
        if not option_id:
            raise ConnectorError(
                _("El atributo %(attribute)s no tiene la opción %(option)s. Créela en EverShop y repita la sincronización.")
                % {"attribute": property_code, "option": label},
                code="attribute_option_missing",
            )
        option = database.session.execute(
            select(EcommerceOptionMap).filter_by(
                connection_id=connection.id, attribute_map_id=mapping.id, value_code=value_code
            )
        ).scalar_one_or_none()
        if option is None:
            option = EcommerceOptionMap(
                connection_id=connection.id,
                attribute_map_id=mapping.id,
                value_code=value_code,
                external_option_id=option_id,
            )
            database.session.add(option)
        else:
            option.external_option_id = option_id
    database.session.flush()
    return mapping


def _option_map(connection_id: str, attribute_map_id: str) -> dict[str, str]:
    """Devuelve el mapeo valor de Cacao a identificador de opción remota."""
    rows = database.session.execute(
        select(EcommerceOptionMap).filter_by(connection_id=connection_id, attribute_map_id=attribute_map_id)
    ).scalars()
    return {row.value_code: row.external_option_id for row in rows}


def _group_attributes(
    connection: EcommerceConnection,
    client: EverShopClient,
    group: CatalogGroup,
) -> tuple[list[str], dict[str, list[dict[str, str]]]]:
    """Aprovisiona ejes y devuelve valores de atributo por SKU miembro."""
    if len(group.axes) > 5:
        raise ConnectorError(
            _("EverShop admite como máximo cinco ejes por grupo de variantes."),
            code="group_axes_limit",
        )
    values_by_axis = _group_values(group)
    attribute_maps: dict[str, EcommerceAttributeMap] = {}
    codes: list[str] = []
    for axis in group.axes:
        mapping = _upsert_attribute(connection, client, axis, values_by_axis[axis])
        attribute_maps[axis] = mapping
        codes.append(_attribute_code(axis))
    attributes_by_item: dict[str, list[dict[str, str]]] = {}
    for member in group.members:
        attributes: list[dict[str, str]] = []
        for axis in group.axes:
            option_id = _option_map(connection.id, attribute_maps[axis].id).get(member.values[axis])
            if not option_id:
                raise ConnectorError(
                    _("No se pudo resolver la opción remota del artículo %(item)s.") % {"item": member.item.code},
                    code="attribute_option_missing",
                )
            attributes.append({"attribute_code": _attribute_code(axis), "value": option_id})
        attributes_by_item[member.item.code] = attributes
    return codes, attributes_by_item


def _ensure_variant_group(
    connection: EcommerceConnection,
    client: EverShopClient,
    group: CatalogGroup,
    attribute_codes: Sequence[str],
) -> EcommerceGroupMap:
    """Crea o reutiliza el grupo de variantes remoto del grupo de Cacao."""
    mapping = database.session.execute(
        select(EcommerceGroupMap).filter_by(connection_id=connection.id, group_id=group.id)
    ).scalar_one_or_none()
    if mapping is not None:
        return mapping
    response = client.request(
        "POST",
        "/variantGroups",
        {"attribute_codes": list(attribute_codes), "attribute_group_id": int(connection.attribute_group_id)},
    )
    data = response.get("data") or {}
    external_id = str(data.get("uuid") or data.get("variant_group_id") or "")
    if not external_id:
        raise EverShopError("EverShop no devolvió el identificador del grupo de variantes.", code="group_id_missing")
    mapping = EcommerceGroupMap(
        connection_id=connection.id,
        group_id=group.id,
        external_variant_group_id=external_id,
        external_attribute_group_id=str(connection.attribute_group_id),
    )
    database.session.add(mapping)
    database.session.flush()
    return mapping


def _sync_group(connection: EcommerceConnection, client: EverShopClient, group_code: str) -> dict[str, Any]:
    """Publica un grupo de variantes y todos sus SKU miembros."""
    group = get_catalog_group(connection.company, group_code)
    if not group.is_active:
        return {"group": group.code, "published": 0, "skipped": "inactive"}
    attribute_codes, attributes_by_item = _group_attributes(connection, client, group)
    group_map = _ensure_variant_group(connection, client, group, attribute_codes)
    published = 0
    for member in group.members:
        price = get_catalog_price(
            connection.company,
            connection.price_list_id,
            member.item.code,
            qty=Decimal("1"),
            uom=member.item.sale_uom or member.item.default_uom,
            pricing_date=date.today(),
            currency=connection.currency,
        ).price
        qty = 0
        if connection.inventory_sync_enabled:
            availability = get_catalog_availability(
                connection.company, connection.warehouse, member.item.code, uom=member.item.sale_uom
            )
            external = pending_external_commitments(connection, member.item.code)
            qty = _quantity_for_evershop(availability.available_qty - external)
        mapping = _find_or_create_product(
            connection,
            client,
            member.item.code,
            lambda create, item=member.item, value=price, stock=qty, attrs=attributes_by_item[member.item.code]: (
                _product_payload(
                    connection,
                    item=item,
                    price=value,
                    qty=stock,
                    attributes=attrs,
                    create=create,
                )
            ),
        )
        client.request(
            "POST",
            f"/variantGroups/{group_map.external_variant_group_id}/items",
            {"product_id": mapping.external_product_id},
        )
        published += 1
    group_map.sync_status = "synced"
    group_map.last_synced_at = datetime.now(tz=UTC)
    group_map.last_error = None
    connection.last_sync_at = datetime.now(tz=UTC)
    database.session.commit()
    return {"group": group.code, "published": published}


def _selected_mappings(connection: EcommerceConnection) -> list[EcommerceProductMap]:
    """Devuelve los productos marcados para publicación en una conexión."""
    return list(
        database.session.execute(
            select(EcommerceProductMap)
            .filter_by(connection_id=connection.id, is_published=True)
            .order_by(EcommerceProductMap.item_code)
        ).scalars()
    )


def _sync_simple_item(connection: EcommerceConnection, client: EverShopClient, mapping: EcommerceProductMap) -> None:
    """Sincroniza un SKU publicado sin grupo de variantes."""
    item = get_catalog_item(connection.company, mapping.item_code, sale_only=True)
    price = get_catalog_price(
        connection.company,
        connection.price_list_id,
        item.code,
        qty=Decimal("1"),
        uom=item.sale_uom or item.default_uom,
        pricing_date=date.today(),
        currency=connection.currency,
    ).price
    qty = 0
    if connection.inventory_sync_enabled:
        availability = get_catalog_availability(connection.company, connection.warehouse, item.code, uom=item.sale_uom)
        external = pending_external_commitments(connection, item.code)
        qty = _quantity_for_evershop(availability.available_qty - external)
    _find_or_create_product(
        connection,
        client,
        item.code,
        lambda create: _product_payload(connection, item=item, price=price, qty=qty, attributes=(), create=create),
    )


def select_items(connection: EcommerceConnection, item_codes: Sequence[str]) -> dict[str, int]:
    """Marca artículos para publicación y despublica los no seleccionados.

    Despublicar actualiza el estado remoto a inactivo, nunca elimina el
    producto ni el mapeo histórico.
    """
    selected = {str(code or "").strip() for code in item_codes if str(code or "").strip()}
    if selected:
        existing_items = {
            row.code
            for row in database.session.execute(select(Item).where(Item.code.in_(selected))).scalars()
            if row.is_active and row.is_sale_item
        }
        unknown = selected - existing_items
        if unknown:
            raise ConnectorError(
                _("Los artículos %(items)s no están habilitados para venta.") % {"items": ", ".join(sorted(unknown))},
                code="item_not_sellable",
            )
    mappings = {
        row.item_code: row
        for row in database.session.execute(select(EcommerceProductMap).filter_by(connection_id=connection.id)).scalars()
    }
    for code in selected:
        mapping = mappings.get(code)
        if mapping is None:
            mapping = EcommerceProductMap(
                connection_id=connection.id,
                item_code=code,
                external_product_id=None,
                is_published=True,
                sync_status="pending",
            )
            database.session.add(mapping)
        else:
            mapping.is_published = True
            mapping.sync_status = "pending"
    for code, mapping in mappings.items():
        if code not in selected and mapping.is_published:
            mapping.is_published = False
            mapping.sync_status = "unpublished"
    database.session.commit()
    return {"selected": len(selected), "unpublished": sum(1 for code, row in mappings.items() if code not in selected)}


def sync_catalog(connection: EcommerceConnection, *, group_codes: Sequence[str] | None = None) -> dict[str, Any]:
    """Publica grupos, productos seleccionados, precios y disponibilidad.

    La disponibilidad solo se envía si la conexión la habilitó explícitamente;
    sin la prueba de concurrencia aprobada, el valor publicado es cero para
    artículos nuevos y no se sobreescribe el stock existente.
    """
    require_cloud()
    if not connection.is_active:
        raise ConnectorError(_("La conexión está inactiva."), code="connection_inactive")
    client = connection_client(connection)
    summary: dict[str, Any] = {"groups": [], "items": 0, "errors": []}
    groups: list[str] = list(group_codes or [])
    if not groups:
        groups = list(
            database.session.execute(
                select(func.distinct(EcommerceProductGroupItem.group_id))
                .join(EcommerceProductMap, EcommerceProductMap.item_code == EcommerceProductGroupItem.item_code)
                .where(
                    EcommerceProductMap.connection_id == connection.id,
                    EcommerceProductMap.is_published.is_(True),
                )
            ).scalars()
        )
    grouped_items: set[str] = set()
    for group_id in groups:
        group_row = database.session.get(EcommerceProductGroup, group_id)
        if group_row is None or group_row.company != connection.company:
            continue
        try:
            result = _sync_group(connection, client, group_row.code)
            summary["groups"].append(result)
            grouped_items.update(
                row.item_code
                for row in database.session.execute(
                    select(EcommerceProductGroupItem).filter_by(group_id=group_row.id)
                ).scalars()
            )
        except (ConnectorError, EverShopError, CatalogError, ValueError) as exc:
            database.session.rollback()
            summary["errors"].append({"group": group_row.code, "error": str(exc)})
    for mapping in _selected_mappings(connection):
        if mapping.item_code in grouped_items:
            continue
        try:
            _sync_simple_item(connection, client, mapping)
            summary["items"] += 1
        except (ConnectorError, EverShopError, CatalogError, ValueError) as exc:
            database.session.rollback()
            failed_mapping = database.session.get(EcommerceProductMap, mapping.id)
            if failed_mapping is not None:
                failed_mapping.sync_status = "error"
                failed_mapping.last_error = str(exc)[:2000]
                database.session.commit()
            summary["errors"].append({"item": failed_mapping.item_code if failed_mapping else "", "error": str(exc)})
    connection.last_sync_at = datetime.now(tz=UTC)
    database.session.commit()
    return summary


def sync_inventory(connection: EcommerceConnection, *, client: EverShopClient | None = None) -> dict[str, Any]:
    """Publica solo la disponibilidad vigente de los SKU seleccionados.

    La función está separada de la sincronización del catálogo para que un timer
    pueda actualizar cantidades sin volver a escribir precios, atributos ni
    contenido comercial. Cada cantidad parte de la disponibilidad oficial del
    Core y descuenta las reservas y compromisos externos conocidos.
    """
    require_cloud()
    if not connection.is_active:
        raise ConnectorError(_("La conexión está inactiva."), code="connection_inactive")
    if not connection.inventory_sync_enabled:
        raise ConnectorError(
            _("La publicación de disponibilidad está deshabilitada para esta conexión."),
            code="inventory_sync_disabled",
        )

    api = client or connection_client(connection)
    result: dict[str, Any] = {"items": 0, "errors": []}
    mappings = _selected_mappings(connection)
    for mapping in mappings:
        if not mapping.external_product_id:
            result["errors"].append(
                {"item": mapping.item_code, "error": str(_("El artículo aún no está publicado en EverShop."))}
            )
            continue
        try:
            item = get_catalog_item(connection.company, mapping.item_code, sale_only=True)
            if item.is_stock_item:
                availability = get_catalog_availability(
                    connection.company,
                    connection.warehouse,
                    item.code,
                    uom=item.sale_uom,
                )
                external = pending_external_commitments(connection, item.code)
                qty = _quantity_for_evershop(availability.available_qty - external)
                stock_payload = {
                    "manage_stock": True,
                    "qty": qty,
                    "stock_availability": qty > 0,
                }
            else:
                stock_payload = {"manage_stock": False, "qty": 0, "stock_availability": True}
            api.request("PATCH", f"/products/{mapping.external_product_id}", stock_payload)
            mapping.sync_status = "synced"
            mapping.last_synced_at = datetime.now(tz=UTC)
            mapping.last_error = None
            result["items"] += 1
        except (ConnectorError, EverShopError, CatalogError, ValueError) as exc:
            mapping.sync_status = "error"
            mapping.last_error = str(exc)[:2000]
            result["errors"].append({"item": mapping.item_code, "error": str(exc)})
        database.session.commit()
    connection.last_sync_at = datetime.now(tz=UTC)
    database.session.commit()
    return result


def unpublish_item(connection: EcommerceConnection, item_code: str) -> None:
    """Despublica un artículo sin eliminar su historial remoto."""
    mapping = database.session.execute(
        select(EcommerceProductMap).filter_by(connection_id=connection.id, item_code=item_code)
    ).scalar_one_or_none()
    if mapping is None:
        raise ConnectorError(_("El artículo no está mapeado en esta conexión."), code="product_not_mapped", status_code=404)
    if mapping.external_product_id:
        client = connection_client(connection)
        client.request("PATCH", f"/products/{mapping.external_product_id}", {"status": "0"})
    mapping.is_published = False
    mapping.sync_status = "unpublished"
    mapping.last_synced_at = datetime.now(tz=UTC)
    database.session.commit()


def _decimal_from(value: Any) -> Decimal:
    """Convierte importes de EverShop (escalar o ``{value}``) a ``Decimal``."""
    raw = value.get("value") if isinstance(value, Mapping) else value
    try:
        return Decimal(str(raw or "0"))
    except (InvalidOperation, ValueError) as exc:
        raise ConnectorError(_("EverShop devolvió un importe inválido."), code="order_amount_invalid") from exc


def _date_from(value: Any) -> date | None:
    """Convierte una fecha ISO de EverShop a ``date``."""
    raw = value.get("value") if isinstance(value, Mapping) else value
    text = str(raw or "").strip()
    if not text:
        return None
    if text.isdigit():
        timestamp = int(text)
        return datetime.fromtimestamp(timestamp / 1000 if timestamp > 10**11 else timestamp, tz=UTC).date()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _mapped_item(connection: EcommerceConnection, sku: str) -> Item:
    """Resuelve un SKU de pedido contra el mapeo publicado de la conexión."""
    mapping = database.session.execute(
        select(EcommerceProductMap).filter_by(connection_id=connection.id, item_code=sku)
    ).scalar_one_or_none()
    if mapping is None:
        raise ConnectorError(
            _("El SKU %(sku)s no está mapeado en la conexión EverShop.") % {"sku": sku},
            code="order_sku_unknown",
        )
    item = database.session.execute(select(Item).filter_by(code=sku)).scalar_one_or_none()
    if item is None or not item.is_active or not item.is_sale_item:
        raise ConnectorError(
            _("El SKU %(sku)s no está habilitado para venta.") % {"sku": sku},
            code="order_sku_not_sellable",
        )
    return item


def _catalog_rate(connection: EcommerceConnection, item: Item, qty: Decimal) -> Decimal:
    """Obtiene el precio vigente del catálogo para validar el pedido externo."""
    return get_catalog_price(
        connection.company,
        connection.price_list_id,
        item.code,
        qty=qty,
        uom=item.sale_uom or item.default_uom,
        pricing_date=date.today(),
        currency=connection.currency,
    ).price


def _order_lines(connection: EcommerceConnection, order: Mapping[str, Any]) -> tuple[list[dict[str, Any]], Decimal]:
    """Normaliza líneas de pedido y valida precios de catálogo y descuentos."""
    lines: list[dict[str, Any]] = []
    computed_total = Decimal("0")
    for raw in order.get("items") or []:
        sku = str(raw.get("productSku") or "").strip()
        if not sku:
            raise ConnectorError(_("El pedido contiene una línea sin SKU."), code="order_sku_missing")
        item = _mapped_item(connection, sku)
        qty = _decimal_from(raw.get("qty"))
        if qty <= 0:
            raise ConnectorError(
                _("La cantidad del SKU %(sku)s debe ser mayor a cero.") % {"sku": sku},
                code="order_qty_invalid",
            )
        rate = _decimal_from(raw.get("productPrice"))
        if rate != _catalog_rate(connection, item, qty):
            raise ConnectorError(
                _("El precio del SKU %(sku)s no coincide con el catálogo vigente.") % {"sku": sku},
                code="order_price_mismatch",
            )
        discount = _decimal_from(raw.get("discountAmount"))
        gross = (qty * rate).quantize(Decimal("0.0001"))
        if discount < 0 or discount > gross:
            raise ConnectorError(
                _("El descuento del SKU %(sku)s es inválido.") % {"sku": sku},
                code="order_discount_invalid",
            )
        lines.append(
            {
                "item_code": sku,
                "qty": qty,
                "uom": item.sale_uom or item.default_uom,
                "rate": rate,
                "discount_amount": discount,
                "warehouse": connection.warehouse,
                "description": raw.get("productName"),
            }
        )
        computed_total += gross - discount
    if not lines:
        raise ConnectorError(_("El pedido no tiene líneas."), code="order_empty")
    shipping = _decimal_from(order.get("shippingFeeExclTax"))
    if shipping > 0:
        if not connection.shipping_item_code:
            raise ConnectorError(
                _("Configure un artículo de flete para importar pedidos con envío."),
                code="shipping_item_required",
            )
        shipping_item = _mapped_item_or_sale(connection.shipping_item_code)
        lines.append(
            {
                "item_code": shipping_item.code,
                "qty": Decimal("1"),
                "uom": shipping_item.sale_uom or shipping_item.default_uom,
                "rate": shipping,
                "warehouse": connection.warehouse,
                "description": _("Flete de pedido %(order)s") % {"order": order.get("orderNumber")},
            }
        )
        computed_total += shipping
    return lines, computed_total


def _mapped_item_or_sale(item_code: str) -> Item:
    """Valida un artículo configurado para flete u otro cargo de la orden."""
    item = database.session.execute(select(Item).filter_by(code=item_code)).scalar_one_or_none()
    if item is None or not item.is_active or not item.is_sale_item:
        raise ConnectorError(_("El artículo de flete no está habilitado para venta."), code="shipping_item_invalid")
    return item


def _order_customer(connection: EcommerceConnection) -> str:
    """Resuelve el cliente único de importación sin fusionar terceros por email."""
    if not connection.default_customer_id:
        raise ConnectorError(
            _("Configure un cliente por defecto para importar pedidos de EverShop."),
            code="customer_required",
        )
    return connection.default_customer_id


def _validate_order_totals(order: Mapping[str, Any], computed_total: Decimal) -> None:
    """Compara el neto sin impuestos de EverShop con el calculado por Cacao."""
    expected = _decimal_from(order.get("subTotalWithDiscount")) + _decimal_from(order.get("shippingFeeExclTax"))
    if abs(expected - computed_total) > Decimal("0.05"):
        raise ConnectorError(
            _("Los totales del pedido %(order)s no coinciden con el catálogo de Cacao.")
            % {"order": order.get("orderNumber") or order.get("uuid")},
            code="order_total_mismatch",
        )


def _new_order_map(connection: EcommerceConnection, external_id: str, order: Mapping[str, Any]) -> EcommerceOrderMap:
    """Crea el registro idempotente del pedido externo."""
    status = (order.get("status") or {}).get("code") if isinstance(order.get("status"), Mapping) else None
    mapping = EcommerceOrderMap(
        connection_id=connection.id,
        external_order_id=external_id,
        external_status=str(status or "unknown"),
        external_updated_at=_to_datetime(order.get("updatedAt")),
        sync_status="pending",
    )
    database.session.add(mapping)
    database.session.flush()
    return mapping


def _to_datetime(value: Any) -> datetime | None:
    """Convierte una fecha ISO de EverShop a ``datetime`` con zona UTC."""
    raw = value.get("value") if isinstance(value, Mapping) else value
    text = str(raw or "").strip()
    if not text:
        return None
    if text.isdigit():
        timestamp = int(text)
        return datetime.fromtimestamp(timestamp / 1000 if timestamp > 10**11 else timestamp, tz=UTC)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _find_order_map(connection_id: str, external_id: str) -> EcommerceOrderMap | None:
    """Busca el mapeo de un pedido externo dentro de una conexión."""
    return database.session.execute(
        select(EcommerceOrderMap).filter_by(connection_id=connection_id, external_order_id=external_id)
    ).scalar_one_or_none()


def import_order(
    connection: EcommerceConnection, external_order_id: str, *, client: EverShopClient | None = None
) -> EcommerceOrderMap:
    """Importa un pedido de EverShop como una única orden de venta de Cacao.

    La operación es idempotente por ``(connection_id, external_order_id)``. El
    mapeo y la orden se confirman en la misma transacción local; si algo falla,
    no queda un documento parcial. Las diferencias de precio o total se
    rechazan para revisión y no se corrigen alterando importes.
    """
    require_cloud()
    if not connection.is_active or not connection.import_orders:
        raise ConnectorError(_("La importación de pedidos está deshabilitada."), code="orders_disabled")
    external_id = normalize_evershop_uuid(str(external_order_id or ""))
    if not external_id:
        raise ConnectorError(_("El identificador del pedido externo es obligatorio."), code="order_id_required")
    existing = _find_order_map(connection.id, external_id)
    if existing is not None and existing.sales_order_id:
        return existing
    if existing is not None and existing.sync_status == "rejected_stock":
        return existing
    api = client or connection_client(connection)
    order = api.get_order(external_id)
    if order is None:
        raise ConnectorError(_("El pedido no existe en EverShop."), code="order_not_found", status_code=404)
    external_status = order.get("status") or {}
    external_status = external_status.get("code") if isinstance(external_status, Mapping) else external_status
    if str(external_status or "").lower() in {"canceled", "closed"}:
        raise ConnectorError(_("No se importan pedidos cancelados o cerrados en EverShop."), code="order_not_importable")
    currency = str(order.get("currency") or "").strip()
    if currency != connection.currency:
        raise ConnectorError(
            _("La moneda del pedido no coincide con la conexión."),
            code="order_currency_mismatch",
        )
    lines, computed_total = _order_lines(connection, order)
    _validate_order_totals(order, computed_total)
    posting_date = _date_from(order.get("placedAt")) or _date_from(order.get("createdAt"))
    if posting_date is None:
        raise ConnectorError(_("El pedido no tiene fecha válida."), code="order_date_invalid")
    remarks = _order_remarks(order)
    try:
        with database.session.begin_nested():
            mapping = existing or _new_order_map(connection, external_id, order)
            sales_order = create_sales_order_from_lines(
                company=connection.company,
                customer_id=_order_customer(connection),
                posting_date=posting_date,
                transaction_currency=currency,
                lines=lines,
                remarks=remarks,
                strict_prices=False,
                reserve_stock=True,
            )
            remote_grand_total = _decimal_from(order.get("grandTotal"))
            cacao_grand_total = Decimal(str(sales_order.grand_total or 0))
            if abs(remote_grand_total - cacao_grand_total) > Decimal("0.05"):
                raise ConnectorError(
                    _("El total con impuestos de Cacao no coincide con el pedido EverShop."),
                    code="order_tax_total_mismatch",
                )
            mapping.sales_order_id = sales_order.id
            mapping.sync_status = "imported"
            mapping.last_synced_at = datetime.now(tz=UTC)
            mapping.last_error = None
            log_task_event(
                sales_order,
                "imported",
                _("Pedido EverShop %(order)s importado.") % {"order": order.get("orderNumber") or external_id},
            )
            database.session.flush()
    except IntegrityError as exc:
        duplicate = _find_order_map(connection.id, external_id)
        if duplicate is not None and duplicate.sales_order_id:
            return duplicate
        raise ConnectorError(
            _("El pedido fue importado por otra operación concurrente."),
            code="order_concurrent",
            status_code=409,
        ) from exc
    except InsufficientStockError as exc:
        # The failed savepoint leaves no partial SalesOrder. Persist a separate
        # incident before attempting any remote side effect so restarts can
        # recover without importing or compensating the order twice.
        mapping = existing or _new_order_map(connection, external_id, order)
        mapping.sync_status = "rejected_stock"
        mapping.last_error = str(exc)[:2000]
        payment_status = order.get("paymentStatus") or {}
        if isinstance(payment_status, Mapping):
            payment_status = payment_status.get("code")
        incident = database.session.execute(
            select(EcommerceOrderCompensation).filter_by(
                connection_id=connection.id,
                external_order_id=external_id,
            )
        ).scalar_one_or_none()
        if incident is None:
            database.session.add(
                EcommerceOrderCompensation(
                    connection_id=connection.id,
                    external_order_id=external_id,
                    status="pending",
                    attempts=0,
                    available_at=datetime.now(tz=UTC),
                    payment_method=str(order.get("paymentMethod") or "")[:100],
                    payment_status=str(payment_status or "")[:100],
                    last_error=str(exc)[:2000],
                )
            )
        log_task_event(
            mapping,
            "rejected",
            _("Pedido EverShop %(order)s rechazado por existencias insuficientes.")
            % {"order": order.get("orderNumber") or external_id},
        )
        database.session.commit()
        return mapping
    connection.last_order_sync_at = datetime.now(tz=UTC)
    database.session.commit()
    return mapping


def _order_remarks(order: Mapping[str, Any]) -> str:
    """Construye una referencia comercial sin datos de pago sensibles."""
    payment = order.get("paymentStatus") or {}
    shipment = order.get("shipmentStatus") or {}
    parts = [
        _("Pedido EverShop %(number)s (%(uuid)s)")
        % {"number": order.get("orderNumber") or "", "uuid": order.get("uuid") or ""},
        _("Total externo: %(total)s %(currency)s (impuestos %(tax)s)")
        % {
            "total": _decimal_from(order.get("grandTotal")),
            "currency": order.get("currency") or "",
            "tax": _decimal_from(order.get("totalTaxAmount")),
        },
        _("Pago: %(payment)s; envío: %(shipment)s")
        % {
            "payment": payment.get("code") if isinstance(payment, Mapping) else "",
            "shipment": shipment.get("code") if isinstance(shipment, Mapping) else "",
        },
    ]
    return " | ".join(parts)


def pending_external_commitments(connection: EcommerceConnection, item_code: str) -> Decimal:
    """Suma cantidades de pedidos importados aún no reservados en Cacao.

    Una orden ya aprobada reservó inventario en el core y no debe restarse de
    nuevo como compromiso externo. Solo se consideran órdenes en borrador no
    canceladas creadas por esta conexión.
    """
    rows = database.session.execute(
        select(SalesOrderItem.qty)
        .join(SalesOrder, SalesOrder.id == SalesOrderItem.sales_order_id)
        .join(EcommerceOrderMap, EcommerceOrderMap.sales_order_id == SalesOrder.id)
        .where(
            EcommerceOrderMap.connection_id == connection.id,
            SalesOrder.company == connection.company,
            SalesOrder.docstatus < 1,
            SalesOrder.cancelled_at.is_(None),
            SalesOrder.stock_reservation_status == "not_reserved",
            SalesOrderItem.item_code == item_code,
        )
    ).scalars()
    return sum((Decimal(str(value or 0)) for value in rows), Decimal("0"))


def receive_webhook(
    connection: EcommerceConnection,
    raw_body: bytes,
    *,
    signature: str | None,
    delivery_id: str | None,
    topic: str | None,
) -> tuple[EcommerceWebhookEvent, bool]:
    """Valida, deduplica y persiste un webhook antes de responder 2xx."""
    require_cloud()
    if len(raw_body) > MAX_WEBHOOK_BYTES:
        raise ConnectorError(_("El webhook supera el tamaño permitido."), code="webhook_too_large", status_code=413)
    if not connection.webhook_secret_encrypted:
        raise ConnectorError(
            _("Configure el secreto de webhook de EverShop antes de recibir eventos."),
            code="webhook_secret_missing",
        )
    verify_webhook_signature(decrypt_secret(connection.webhook_secret_encrypted), raw_body, signature)
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConnectorError(_("El webhook no contiene JSON válido."), code="webhook_invalid_json") from exc
    if not isinstance(payload, Mapping):
        raise ConnectorError(_("El payload del webhook es inválido."), code="webhook_invalid_payload")
    delivery = str(delivery_id or payload.get("id") or payload.get("event_id") or "").strip()
    if not delivery:
        raise ConnectorError(_("El webhook no incluye identificador de entrega."), code="webhook_delivery_missing")
    existing = database.session.execute(
        select(EcommerceWebhookEvent).filter_by(connection_id=connection.id, delivery_id=delivery)
    ).scalar_one_or_none()
    if existing is not None:
        return existing, False
    event = EcommerceWebhookEvent(
        connection_id=connection.id,
        delivery_id=delivery,
        topic=str(topic or payload.get("topic") or "unknown")[:100],
        # EverShop webhook bodies may contain customer names, addresses and
        # email addresses. Keep only fields needed for idempotency/recovery.
        payload=json.dumps(_minimal_webhook_payload(payload), ensure_ascii=False),
        status="received",
        received_at=datetime.now(tz=UTC),
    )
    try:
        with database.session.begin_nested():
            database.session.add(event)
            database.session.flush()
    except IntegrityError:
        duplicate = database.session.execute(
            select(EcommerceWebhookEvent).filter_by(connection_id=connection.id, delivery_id=delivery)
        ).scalar_one_or_none()
        if duplicate is None:
            raise ConnectorError(_("No se pudo registrar el webhook."), code="webhook_persist_failed", status_code=409)
        return duplicate, False
    return event, True


def _minimal_webhook_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Reduce a webhook envelope to identifiers and status metadata only."""
    source = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    order = source.get("order") if isinstance(source.get("order"), Mapping) else {}
    data: dict[str, Any] = {}
    for key in ("uuid", "order_uuid", "orderUuid", "updated_at", "updatedAt"):
        value = source.get(key)
        if value is not None and isinstance(value, (str, int, float)):
            data[key] = value
    for key in ("status", "new_status", "newStatus"):
        value = source.get(key)
        if isinstance(value, Mapping):
            value = value.get("code")
        if value is not None and isinstance(value, (str, int, float)):
            data[key] = value
    for key in ("uuid", "order_uuid", "orderUuid"):
        value = order.get(key)
        if value is not None and isinstance(value, (str, int, float)):
            data.setdefault(key, value)
    return {
        "id": payload.get("id"),
        "event_id": payload.get("event_id"),
        "topic": payload.get("topic"),
        "data": data,
    }


def _event_order_id(payload: Mapping[str, Any]) -> str | None:
    """Extrae el UUID del pedido del payload de un evento EverShop."""
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else payload
    for key in ("uuid", "order_uuid", "orderUuid"):
        value = str(data.get(key) or "").strip()
        if value:
            return value
    order = data.get("order") if isinstance(data.get("order"), Mapping) else {}
    for key in ("uuid", "order_uuid", "orderUuid"):
        value = str(order.get(key) or "").strip()
        if value:
            return value
    return None


def _refresh_order_map_status(
    connection: EcommerceConnection, event: EcommerceWebhookEvent, payload: Mapping[str, Any]
) -> None:
    """Actualiza la referencia de estado sin alterar el ciclo documental de Cacao."""
    order_id = _event_order_id(payload)
    if not order_id:
        event.status = "skipped"
        event.last_error = _("El evento no incluye UUID de pedido; se reconciliará por consulta periódica.")
        return
    mapping = _find_order_map(connection.id, order_id)
    if mapping is None:
        event.status = "skipped"
        event.last_error = _("El pedido aún no está importado.")
        return
    # Delivery order is not guaranteed. Re-read the current order so an older
    # event cannot roll the mapping back to a stale status.
    order = connection_client(connection).get_order(order_id)
    if order is None:
        raise ConnectorError(
            _("No se pudo reconciliar el estado actual del pedido EverShop."),
            code="order_reconciliation_not_found",
            status_code=502,
        )
    status = order.get("status")
    if isinstance(status, Mapping):
        status = status.get("code")
    if status:
        mapping.external_status = str(status)[:50]
    mapping.external_updated_at = _to_datetime(order.get("updatedAt"))
    payment = order.get("paymentStatus") or {}
    payment_code = payment.get("code") if isinstance(payment, Mapping) else payment
    if mapping.sales_order_id and (
        str(status or "").lower() == "canceled"
        or str(payment_code or "").lower() == "canceled"
        or str(payment_code or "").lower().endswith("refunded")
    ):
        mapping.sync_status = "external_review"
        mapping.last_error = _(
            "EverShop canceló o reembolsó este pedido. Revise y complete la anulación/devolución "
            "en el flujo de Cacao Accounting; el conector no altera documentos del core."
        )
    event.status = "processed"


def process_webhook_event(connection: EcommerceConnection, event: EcommerceWebhookEvent) -> None:
    """Procesa un evento persistido consultando primero el estado vigente."""
    require_cloud()
    payload = json.loads(event.payload)
    if not isinstance(payload, Mapping):
        raise ConnectorError(_("El payload del webhook es inválido."), code="webhook_invalid_payload")
    topic = str(event.topic or payload.get("topic") or "").strip()
    order_topics = {"order_created", "order_placed", "order_status_updated", "order_canceled", "order_refunded"}
    if topic not in order_topics:
        event.status = "skipped"
        event.last_error = _("Tópico no administrado por el conector: %(topic)s") % {"topic": topic}
        return
    if topic != "order_placed":
        _refresh_order_map_status(connection, event, payload)
        return
    order_id = _event_order_id(payload)
    if not order_id:
        raise ConnectorError(_("El evento order_placed no incluye UUID de pedido."), code="order_id_required")
    import_order(connection, order_id)
    event.status = "processed"


def process_pending_events(connection: EcommerceConnection, *, limit: int = 20) -> dict[str, int]:
    """Procesa webhooks pendientes con reintentos acotados y trazabilidad."""
    require_cloud()
    events = list(
        database.session.execute(
            select(EcommerceWebhookEvent)
            .where(
                EcommerceWebhookEvent.connection_id == connection.id,
                EcommerceWebhookEvent.status.in_(("received", "failed")),
                EcommerceWebhookEvent.attempts < MAX_SYNC_ATTEMPTS,
            )
            .order_by(EcommerceWebhookEvent.received_at)
            .limit(max(1, int(limit)))
        ).scalars()
    )
    result = {"processed": 0, "failed": 0, "skipped": 0}
    for event in events:
        event.attempts = int(event.attempts or 0) + 1
        try:
            process_webhook_event(connection, event)
            event.processed_at = datetime.now(tz=UTC)
            event.last_error = None
            result["processed" if event.status == "processed" else "skipped"] += 1
        except (ConnectorError, EverShopError, CatalogError, ValueError) as exc:
            event.status = "failed" if event.attempts < MAX_SYNC_ATTEMPTS else "dead"
            event.last_error = str(exc)[:2000]
            result["failed"] += 1
        database.session.commit()
    return result


def enqueue_sync_job(
    connection: EcommerceConnection, operation: str, payload: Mapping[str, Any] | None = None
) -> EcommerceSyncJob:
    """Registra un trabajo reintentable para el sincronizador del conector."""
    job = EcommerceSyncJob(
        connection_id=connection.id,
        operation=str(operation)[:50],
        payload=json.dumps(payload or {}, ensure_ascii=False),
        status="pending",
        available_at=datetime.now(tz=UTC),
    )
    database.session.add(job)
    database.session.flush()
    return job


def process_pending_jobs(connection: EcommerceConnection, *, limit: int = 10) -> dict[str, int]:
    """Ejecuta trabajos pendientes y aplica backoff simple ante fallos."""
    require_cloud()
    jobs = list(
        database.session.execute(
            select(EcommerceSyncJob)
            .where(
                EcommerceSyncJob.connection_id == connection.id,
                EcommerceSyncJob.status.in_(("pending", "failed")),
                EcommerceSyncJob.attempts < MAX_SYNC_ATTEMPTS,
            )
            .order_by(EcommerceSyncJob.available_at)
            .limit(max(1, int(limit)))
        ).scalars()
    )
    result = {"completed": 0, "failed": 0}
    for job in jobs:
        job.attempts = int(job.attempts or 0) + 1
        try:
            payload = json.loads(job.payload or "{}")
            if job.operation == "catalog_sync":
                sync_catalog(connection, group_codes=payload.get("group_codes") or None)
            elif job.operation == "import_order":
                import_order(connection, str(payload.get("external_order_id") or ""))
            else:
                raise ConnectorError(_("Operación de sincronización desconocida."), code="job_unknown")
            job.status = "completed"
            job.last_error = None
            result["completed"] += 1
        except (ConnectorError, EverShopError, CatalogError, ValueError) as exc:
            job.status = "failed" if job.attempts < MAX_SYNC_ATTEMPTS else "dead"
            job.last_error = str(exc)[:2000]
            result["failed"] += 1
        database.session.commit()
    return result


def _is_full_refund_confirmed(order: Mapping[str, Any]) -> bool:
    """Recognize EverShop's terminal full-refund status, excluding partial refunds."""
    payment = order.get("paymentStatus") or {}
    code = str(payment.get("code") or "") if isinstance(payment, Mapping) else str(payment)
    normalized = code.strip().lower()
    if normalized.endswith("_partial_refunded") or normalized == "partial_refunded":
        return False
    return normalized == "refunded" or normalized.endswith("_refunded")


def process_pending_compensations(
    connection: EcommerceConnection,
    *,
    limit: int = 10,
    client: EverShopClient | None = None,
) -> dict[str, int]:
    """Cancela pedidos sin cobro y reembolsa pagos confirmados cuando EverShop lo confirma.

    Los pagos fuera de línea/métodos desconocidos quedan en revisión manual.
    Un timeout en reembolso nunca se reintenta automáticamente: se relee el
    pedido y se requiere revisión si el resultado no puede demostrarse.
    """
    require_cloud()
    now = datetime.now(tz=UTC)
    api = client or connection_client(connection)
    result = {"completed": 0, "retry": 0, "manual_review": 0}
    # Claim one row per transaction. Keeping its PostgreSQL row lock through
    # the remote call prevents a second worker from issuing the same
    # cancellation/refund while allowing it to process other incidents.
    for attempt_index in range(max(1, int(limit))):
        incident = database.session.execute(
            select(EcommerceOrderCompensation)
            .where(
                EcommerceOrderCompensation.connection_id == connection.id,
                EcommerceOrderCompensation.status.in_(("pending", "retry")),
                EcommerceOrderCompensation.available_at <= datetime.now(tz=UTC),
            )
            .order_by(EcommerceOrderCompensation.available_at, EcommerceOrderCompensation.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).scalar_one_or_none()
        if incident is None:
            break
        incident.attempts = int(incident.attempts or 0) + 1
        refund_requested = False
        try:
            order = api.get_order(incident.external_order_id)
            if order is None:
                raise ConnectorError(_("EverShop no encontró el pedido para compensarlo."), code="compensation_order_missing")
            payment = order.get("paymentStatus") or {}
            payment_code = str(payment.get("code") or "") if isinstance(payment, Mapping) else str(payment)
            order_status = order.get("status") or {}
            order_code = str(order_status.get("code") or "") if isinstance(order_status, Mapping) else str(order_status)
            shipment_status = order.get("shipmentStatus") or {}
            shipment_code = (
                str(shipment_status.get("code") or "") if isinstance(shipment_status, Mapping) else str(shipment_status)
            )
            incident.payment_method = str(order.get("paymentMethod") or "")[:100]
            incident.payment_status = payment_code[:100]

            if order_code == "canceled" or payment_code == "canceled":
                incident.status = "completed"
            elif _is_full_refund_confirmed(order):
                incident.status = "completed"
            elif shipment_code == "delivered":
                incident.status = "manual_review"
                incident.last_error = _("EverShop ya marca el pedido como entregado; no se puede cancelarlo automáticamente.")
            elif payment_code in {"pending", "cod_pending", "paypal_authorized", "paypal_failed"}:
                try:
                    api.cancel_order(incident.external_order_id, "Insufficient stock in Cacao Accounting")
                except EverShopError:
                    # The request may have reached EverShop. Resolve by current
                    # state before scheduling another cancellation.
                    current = api.get_order(incident.external_order_id)
                    current_status = (current or {}).get("status") or {}
                    current_payment = (current or {}).get("paymentStatus") or {}
                    current_status = current_status.get("code") if isinstance(current_status, Mapping) else current_status
                    current_payment = current_payment.get("code") if isinstance(current_payment, Mapping) else current_payment
                    if current_status == "canceled" or current_payment == "canceled":
                        incident.status = "completed"
                    else:
                        raise
                if incident.status != "completed":
                    current = api.get_order(incident.external_order_id)
                    current_status = (current or {}).get("status") or {}
                    current_payment = (current or {}).get("paymentStatus") or {}
                    current_status = current_status.get("code") if isinstance(current_status, Mapping) else current_status
                    current_payment = current_payment.get("code") if isinstance(current_payment, Mapping) else current_payment
                    if current_status == "canceled" or current_payment == "canceled":
                        incident.status = "completed"
                    else:
                        raise ConnectorError(
                            _("EverShop no confirmó la cancelación del pedido."), code="compensation_cancel_unconfirmed"
                        )
            elif str(order.get("paymentMethod") or "").lower() not in {"cod", "cashondelivery"} and bool(
                order.get("canRefund")
            ):
                grand_total = order.get("grandTotal") or {}
                amount = grand_total.get("value") if isinstance(grand_total, Mapping) else grand_total
                refund_requested = True
                response = api.refund_order(incident.external_order_id, str(_decimal_from(amount)))
                response_data = response.get("data") or {}
                if response_data.get("isFullRefund") is not True:
                    raise ConnectorError(_("EverShop no confirmó el reembolso total."), code="compensation_refund_unconfirmed")
                incident.status = "completed"
            else:
                incident.status = "manual_review"
                incident.last_error = _("El método o estado de pago requiere revisión y reembolso manual en EverShop.")

            if incident.status == "completed":
                incident.completed_at = datetime.now(tz=UTC)
                incident.last_error = None
                result["completed"] += 1
            elif incident.status == "manual_review":
                result["manual_review"] += 1
        except EverShopError as exc:
            incident.last_error = str(exc)[:2000]
            if refund_requested:
                # EverShop/payment gateways do not provide a stable idempotency
                # key for refunds. Read the remote order once to recognize a
                # refund that succeeded despite the timeout; never send a
                # second refund automatically when the result is not conclusive.
                try:
                    reconciled_order = api.get_order(incident.external_order_id)
                except EverShopError as verify_exc:
                    reconciled_order = None
                    incident.last_error = (
                        f"{exc}; {_('No se pudo consultar el pedido después del timeout del reembolso')}: {verify_exc}"
                    )[:2000]
                if reconciled_order is not None and _is_full_refund_confirmed(reconciled_order):
                    incident.status = "completed"
                    incident.completed_at = datetime.now(tz=UTC)
                    incident.last_error = None
                    result["completed"] += 1
                else:
                    incident.status = "manual_review"
                    result["manual_review"] += 1
            elif exc.retryable and incident.attempts < MAX_SYNC_ATTEMPTS:
                incident.status = "retry"
                incident.available_at = now + timedelta(minutes=min(2**incident.attempts, 60))
                result["retry"] += 1
            else:
                incident.status = "manual_review"
                result["manual_review"] += 1
        except ConnectorError as exc:
            incident.last_error = str(exc)[:2000]
            incident.status = "manual_review"
            result["manual_review"] += 1
        database.session.commit()
    return result
