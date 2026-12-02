# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Rutas administrativas del conector EverShop."""

from __future__ import annotations

from typing import Any

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_babel import gettext as _
from flask_login import current_user, login_required
from sqlalchemy import select

from cacao_accounting.auth.permisos import Permisos
from cacao_accounting.database import CompanyParty, Currency, Entity, Item, Party, PriceList, Warehouse, database
from cacao_accounting.decorators import exige_acceso_compania, verifica_permiso
from cacao_accounting.ecommerce_catalog import CatalogError, list_catalog_groups, list_catalog_items
from cacao_accounting.database.helpers import obtener_id_modulo_por_nombre

from .client import EverShopError
from .models import EcommerceOrderMap, EcommerceProductMap
from .services import (
    ConnectorError,
    get_connection,
    import_order,
    list_connections,
    process_pending_events,
    process_pending_jobs,
    save_connection,
    select_items,
    sync_catalog,
    test_connection,
)

evershop = Blueprint("evershop", __name__, url_prefix="/integrations/evershop", template_folder="templates")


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
                flash(
                    _("Pedido importado en la orden de venta %(order)s.") % {"order": mapping.sales_order_id},
                    "success",
                )
            elif action == "process":
                result = process_pending_events(connection)
                process_pending_jobs(connection)
                flash(
                    _("Eventos procesados: %(processed)s; fallidos: %(failed)s; omitidos: %(skipped)s.") % result,
                    "success" if not result["failed"] else "warning",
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
    return render_template("evershop/orders.html", connection=connection, mappings=mappings)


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
