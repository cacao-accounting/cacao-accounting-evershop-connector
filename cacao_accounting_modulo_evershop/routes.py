# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Rutas administrativas del conector EverShop."""

from __future__ import annotations

from typing import Any

from cacao_accounting.audit_trail_service import log_update
from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database import (
    CompanyParty,
    Currency,
    EcommerceProductGroupAxis,
    EcommerceProductGroupItem,
    Entity,
    Item,
    Party,
    PriceList,
    Warehouse,
    database,
)
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre
from cacao_accounting.decorators import exige_acceso_compania, verifica_permiso
from cacao_accounting.ecommerce_catalog import (
    CatalogError,
    delete_catalog_group,
    get_catalog_group,
    get_catalog_item,
    list_catalog_groups,
    list_catalog_items,
    save_catalog_group,
    save_item_properties,
)
from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for
from flask_babel import gettext as _
from flask_login import current_user, login_required
from sqlalchemy import select

from .client import EverShopError
from .models import EcommerceGroupMap, EcommerceOrderCompensation, EcommerceOrderMap, EcommerceProductMap
from .services import (
    ConnectorError,
    get_connection,
    import_order,
    list_connections,
    process_pending_events,
    process_pending_jobs,
    process_pending_compensations,
    save_connection,
    select_items,
    sync_catalog,
    test_connection,
)

evershop = Blueprint("evershop", __name__, url_prefix="/integrations/evershop", template_folder="templates")


@evershop.after_request
def _prevent_storage(response: Response) -> Response:
    """Evita almacenar datos de conexión y pedidos en cachés HTTP."""
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _permissions() -> Permisos:
    """Devuelve los permisos del usuario en el módulo administrativo."""
    return Permisos(modulo=obtener_id_modulo_por_nombre("admin"), usuario=current_user.id)


def _company_codes() -> list[str]:
    """Compañías donde el usuario puede configurar integraciones."""
    return _permissions().obtener_companias_autorizadas()


def _companies() -> list[Entity]:
    """Entidades visibles para el usuario."""
    codes = _company_codes()
    if not codes:
        return []
    return list(database.session.execute(select(Entity).where(Entity.code.in_(codes)).order_by(Entity.name)).scalars())


def _require_company(company: str | None) -> str:
    """Exige acceso administrativo y de compañía para una acción."""
    code = str(company or "").strip()
    if not code:
        abort(400)
    exige_acceso_compania("admin", code, "configurar")
    return code


def _require_connection(connection_id: str) -> Any:
    """Carga una conexión y valida el acceso a su compañía."""
    connection = get_connection(connection_id)
    _require_company(connection.company)
    return connection


def _catalog_options(company: str) -> dict[str, Any]:
    """Carga listas, bodegas, monedas y artículos de flete de una compañía."""
    price_lists = list(
        database.session.execute(
            select(PriceList)
            .where(PriceList.company.in_((company, None)), PriceList.is_selling.is_(True), PriceList.is_active.is_(True))
            .order_by(PriceList.name)
        ).scalars()
    )
    warehouses = list(
        database.session.execute(
            select(Warehouse).where(Warehouse.company == company, Warehouse.is_active.is_(True)).order_by(Warehouse.name)
        ).scalars()
    )
    currencies = list(
        database.session.execute(select(Currency).where(Currency.active.is_(True)).order_by(Currency.code)).scalars()
    )
    items = list(
        database.session.execute(
            select(Item).where(Item.is_active.is_(True), Item.is_sale_item.is_(True)).order_by(Item.code)
        ).scalars()
    )
    customers = list(
        database.session.execute(
            select(Party)
            .join(CompanyParty, CompanyParty.party_id == Party.id)
            .where(
                CompanyParty.company == company,
                CompanyParty.is_active.is_(True),
                Party.is_active.is_(True),
                Party.is_customer.is_(True),
            )
            .order_by(Party.name)
        ).scalars()
    )
    return {
        "price_lists": price_lists,
        "warehouses": warehouses,
        "currencies": currencies,
        "items": items,
        "customers": customers,
    }


def _selected_map(connection_id: str) -> dict[str, EcommerceProductMap]:
    """Mapa de artículos publicados por código de SKU."""
    rows = database.session.execute(select(EcommerceProductMap).filter_by(connection_id=connection_id)).scalars()
    return {row.item_code: row for row in rows}


def _int_form(name: str) -> int | None:
    """Lee un entero opcional de un formulario."""
    raw = str(request.form.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ConnectorError(_("El valor de %(field)s es inválido.") % {"field": name}, code="form_invalid") from exc


def _connection_form_values(connection: Any = None) -> dict[str, Any]:
    """Extrae y normaliza los campos editables de una conexión."""
    return {
        "company": str(request.form.get("company") or getattr(connection, "company", "")).strip(),
        "store_url": str(request.form.get("store_url") or getattr(connection, "store_url", "")).strip(),
        "email": str(request.form.get("email") or "").strip(),
        "password": str(request.form.get("password") or ""),
        "price_list_id": str(request.form.get("price_list_id") or getattr(connection, "price_list_id", "")).strip(),
        "warehouse": str(request.form.get("warehouse") or getattr(connection, "warehouse", "")).strip(),
        "currency": str(request.form.get("currency") or getattr(connection, "currency", "")).strip(),
        "attribute_group_id": _int_form("attribute_group_id") or getattr(connection, "attribute_group_id", None),
        "package_id": _int_form("package_id") if "package_id" in request.form else getattr(connection, "package_id", None),
        "customer_id": str(request.form.get("customer_id") or getattr(connection, "default_customer_id", "") or "").strip()
        or None,
        "shipping_item_code": str(
            request.form.get("shipping_item_code") or getattr(connection, "shipping_item_code", "") or ""
        ).strip()
        or None,
        "visibility": str(request.form.get("visibility") or getattr(connection, "visibility", "1")).strip(),
        "webhook_secret": str(request.form.get("webhook_secret") or "").strip(),
        "import_orders": request.form.get("import_orders") == "1",
        "inventory_sync_enabled": request.form.get("inventory_sync_enabled") == "1",
        "is_active": request.form.get("is_active") == "1",
        "connection_id": getattr(connection, "id", None),
    }


@evershop.route("/")
@login_required
@verifica_permiso("admin", "configurar")
def index():
    """Lista las conexiones visibles de la compañía del usuario."""
    connections = list_connections(_company_codes())
    return render_template("evershop/index.html", connections=connections)


@evershop.route("/connections/new", methods=("GET", "POST"))
@login_required
@verifica_permiso("admin", "configurar")
def connection_new():
    """Crea una conexión con credenciales cifradas."""
    companies = _companies()
    selected_company = str(request.args.get("company") or (companies[0].code if companies else "")).strip()
    if request.method == "POST":
        try:
            values = _connection_form_values()
            _require_company(values["company"])
            connection = save_connection(**values)
            flash(_("Conexión EverShop creada correctamente."), "success")
            return redirect(url_for("evershop.connection_edit", connection_id=connection.id))
        except (ConnectorError, EverShopError) as exc:
            flash(str(exc), "danger")
            selected_company = str(request.form.get("company") or selected_company)
    options = _catalog_options(selected_company) if selected_company else {}
    return render_template(
        "evershop/connection_form.html",
        connection=None,
        companies=companies,
        selected_company=selected_company,
        options=options,
        webhook_url=None,
    )


@evershop.route("/connections/<connection_id>", methods=("GET", "POST"))
@login_required
@verifica_permiso("admin", "configurar")
def connection_edit(connection_id: str):
    """Edita una conexión sin revelar credenciales almacenadas."""
    connection = _require_connection(connection_id)
    if request.method == "POST":
        try:
            values = _connection_form_values(connection)
            _require_company(values["company"])
            connection = save_connection(**values)
            flash(_("Conexión EverShop actualizada correctamente."), "success")
            return redirect(url_for("evershop.connection_edit", connection_id=connection.id))
        except (ConnectorError, EverShopError) as exc:
            flash(str(exc), "danger")
    options = _catalog_options(connection.company)
    webhook_url = url_for("evershop.webhook_receive", connection_id=connection.id, _external=True)
    return render_template(
        "evershop/connection_form.html",
        connection=connection,
        companies=_companies(),
        selected_company=connection.company,
        options=options,
        webhook_url=webhook_url,
    )


@evershop.route("/connections/<connection_id>/test", methods=("POST",))
@login_required
@verifica_permiso("admin", "configurar")
def connection_test(connection_id: str):
    """Prueba la autenticación y el acceso administrativo de la conexión."""
    connection = _require_connection(connection_id)
    try:
        test_connection(connection)
        flash(_("Conexión verificada correctamente."), "success")
    except (ConnectorError, EverShopError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("evershop.connection_edit", connection_id=connection.id))


@evershop.route("/connections/<connection_id>/catalog", methods=("GET", "POST"))
@login_required
@verifica_permiso("admin", "configurar")
def catalog(connection_id: str):
    """Selecciona y sincroniza artículos y grupos publicados."""
    connection = _require_connection(connection_id)
    if request.method == "POST":
        action = str(request.form.get("action") or "sync")
        try:
            if action == "select":
                select_items(connection, request.form.getlist("item_codes"))
                flash(_("Selección de artículos actualizada."), "success")
            else:
                select_items(connection, request.form.getlist("item_codes"))
                summary = sync_catalog(connection)
                flash(
                    _("Sincronización terminada: %(items)s artículos, %(groups)s grupos, %(errors)s errores.")
                    % {
                        "items": summary["items"],
                        "groups": len(summary["groups"]),
                        "errors": len(summary["errors"]),
                    },
                    "success" if not summary["errors"] else "warning",
                )
        except (ConnectorError, EverShopError, CatalogError) as exc:
            flash(str(exc), "danger")
        return redirect(url_for("evershop.catalog", connection_id=connection.id))
    page = max(1, int(request.args.get("page") or 1))
    search = str(request.args.get("search") or "").strip()
    try:
        items, total = list_catalog_items(connection.company, page=page, per_page=50, search=search or None)
        groups, _group_total = list_catalog_groups(connection.company, page=1, per_page=100)
    except CatalogError as exc:
        flash(str(exc), "danger")
        items, total, groups = [], 0, []
    return render_template(
        "evershop/catalog.html",
        connection=connection,
        items=items,
        groups=groups,
        total=total,
        page=page,
        search=search,
        selected=_selected_map(connection.id),
    )


@evershop.route("/connections/<connection_id>/catalog/items/<path:item_code>/properties", methods=("GET", "POST"))
@login_required
@verifica_permiso("admin", "configurar")
def item_properties(connection_id: str, item_code: str):
    """Edita propiedades comerciales usando el servicio público del core."""
    connection = _require_connection(connection_id)
    try:
        item = get_catalog_item(connection.company, item_code)
        if request.method == "POST":
            properties = []
            for code, value, label in zip(
                request.form.getlist("property_code"),
                request.form.getlist("value_code"),
                request.form.getlist("display_value"),
                strict=False,
            ):
                if code.strip() or value.strip() or label.strip():
                    properties.append({"property_code": code, "value_code": value, "display_value": label})
            member_groups = list(
                database.session.execute(
                    select(EcommerceProductGroupItem.group_id).filter_by(company=connection.company, item_code=item_code)
                ).scalars()
            )
            if member_groups:
                axes = set(
                    database.session.execute(
                        select(EcommerceProductGroupAxis.property_code).where(
                            EcommerceProductGroupAxis.group_id.in_(member_groups)
                        )
                    ).scalars()
                )
                existing_values = {prop.property_code.casefold(): prop.value_code.casefold() for prop in item.properties}
                submitted_values = {
                    str(prop["property_code"]).strip().casefold(): str(prop["value_code"]).strip().casefold()
                    for prop in properties
                }
                if any(
                    submitted_values.get(str(axis).casefold()) != existing_values.get(str(axis).casefold()) for axis in axes
                ):
                    raise ConnectorError(
                        _("Retire el artículo de sus grupos antes de cambiar una propiedad que define variantes."),
                        code="group_property_locked",
                    )
            before = {
                "id": item_code,
                "document_type": "item_properties",
                "company": connection.company,
                "properties": [
                    {
                        "property_code": prop.property_code,
                        "value_code": prop.value_code,
                        "display_value": prop.display_value,
                    }
                    for prop in item.properties
                ],
            }
            save_item_properties(item_code, properties)
            after_item = get_catalog_item(connection.company, item_code)
            after = {
                **before,
                "properties": [
                    {
                        "property_code": prop.property_code,
                        "value_code": prop.value_code,
                        "display_value": prop.display_value,
                    }
                    for prop in after_item.properties
                ],
            }
            if before["properties"] != after["properties"]:
                log_update(after, before, after, _("Propiedades comerciales actualizadas desde EverShop."))
            database.session.commit()
            flash(_("Propiedades del artículo actualizadas."), "success")
            return redirect(url_for("evershop.item_properties", connection_id=connection.id, item_code=item_code))
    except (CatalogError, ConnectorError) as exc:
        database.session.rollback()
        flash(str(exc), "danger")
        item = None
    return render_template("evershop/item_properties.html", connection=connection, item=item)


@evershop.route("/connections/<connection_id>/catalog/groups", methods=("GET", "POST"))
@login_required
@verifica_permiso("admin", "configurar")
def catalog_groups(connection_id: str):
    """Crea, edita o elimina grupos mediante servicios públicos del core."""
    connection = _require_connection(connection_id)
    company = connection.company
    try:
        if request.method == "POST":
            action = str(request.form.get("action") or "save")
            code = str(request.form.get("code") or "").strip()
            if action == "delete":
                linked_group = get_catalog_group(company, code)
                mapped = database.session.execute(
                    select(EcommerceGroupMap.id).filter_by(connection_id=connection.id, group_id=linked_group.id)
                ).first()
                if mapped:
                    raise ConnectorError(
                        _("No se puede eliminar un grupo publicado en EverShop; desactívelo y conserve su historial."),
                        code="group_published",
                    )
                delete_catalog_group(company, code)
                database.session.commit()
                flash(_("Grupo de productos eliminado."), "success")
                return redirect(url_for("evershop.catalog_groups", connection_id=connection.id))
            axes = [value.strip() for value in request.form.get("axes", "").split(",") if value.strip()]
            members = [{"item_code": value} for value in request.form.getlist("item_codes") if value.strip()]
            save_catalog_group(
                company,
                code,
                str(request.form.get("name") or ""),
                axes,
                members,
                is_active=request.form.get("is_active") == "1",
            )
            database.session.commit()
            flash(_("Grupo de variantes guardado."), "success")
            return redirect(url_for("evershop.catalog_groups", connection_id=connection.id, code=code))
        groups, _total = list_catalog_groups(company, page=1, per_page=100)
        code = str(request.args.get("code") or "").strip()
        selected_group = get_catalog_group(company, code) if code else None
        items, _total_items = list_catalog_items(company, page=1, per_page=200)
    except (CatalogError, ConnectorError) as exc:
        database.session.rollback()
        flash(str(exc), "danger")
        groups, items, selected_group = [], [], None
    return render_template(
        "evershop/catalog_groups.html",
        connection=connection,
        groups=groups,
        items=items,
        selected_group=selected_group,
    )


@evershop.route("/connections/<connection_id>/orders", methods=("GET", "POST"))
@login_required
@verifica_permiso("admin", "configurar")
def orders(connection_id: str):
    """Importa pedidos y procesa eventos pendientes de una conexión."""
    connection = _require_connection(connection_id)
    if request.method == "POST":
        action = str(request.form.get("action") or "import")
        try:
            if action == "import":
                order_id = str(request.form.get("external_order_id") or "").strip()
                mapping = import_order(connection, order_id)
                if mapping.sales_order_id:
                    flash(
                        _("Pedido importado en la orden de venta %(order)s.") % {"order": mapping.sales_order_id},
                        "success",
                    )
                else:
                    flash(_("Pedido rechazado por falta de existencias; su compensación quedó registrada."), "warning")
            elif action == "process":
                result = process_pending_events(connection)
                process_pending_jobs(connection)
                compensations = process_pending_compensations(connection)
                flash(
                    _(
                        "Webhooks: %(processed)s procesados, %(failed)s fallidos y %(skipped)s omitidos. "
                        "Compensaciones: %(completed)s completadas, %(retry)s por reintentar y "
                        "%(manual_review)s requieren revisión manual."
                    )
                    % {**result, **compensations},
                    "success" if not result["failed"] and not compensations["manual_review"] else "warning",
                )
        except (ConnectorError, EverShopError, CatalogError, ValueError) as exc:
            flash(str(exc), "danger")
        return redirect(url_for("evershop.orders", connection_id=connection.id))
    mappings = list(
        database.session.execute(
            select(EcommerceOrderMap)
            .filter_by(connection_id=connection.id)
            .order_by(EcommerceOrderMap.created.desc())
            .limit(200)
        ).scalars()
    )
    compensations = list(
        database.session.execute(
            select(EcommerceOrderCompensation)
            .filter_by(connection_id=connection.id)
            .order_by(EcommerceOrderCompensation.created.desc())
            .limit(200)
        ).scalars()
    )
    return render_template("evershop/orders.html", connection=connection, mappings=mappings, compensations=compensations)


@evershop.route("/connections/<connection_id>/webhook", methods=("POST",))
def webhook_receive(connection_id: str):
    """Recibe un webhook firmado y responde rápido tras persistirlo."""
    from .services import receive_webhook

    connection = get_connection(connection_id)
    if not connection.is_active:
        abort(404)
    raw_body = request.get_data(cache=False, as_text=False)
    try:
        event, created = receive_webhook(
            connection,
            raw_body,
            signature=request.headers.get("X-EverShop-Signature"),
            delivery_id=request.headers.get("X-EverShop-Delivery"),
            topic=request.headers.get("X-EverShop-Topic"),
        )
        database.session.commit()
    except (ConnectorError, EverShopError) as exc:
        database.session.rollback()
        status = exc.status_code if isinstance(exc, ConnectorError) else 400
        return {"error": {"code": getattr(exc, "code", "webhook_error"), "message": str(exc)}}, status
    return {"received": True, "duplicate": not created, "event_id": event.id}, 200
