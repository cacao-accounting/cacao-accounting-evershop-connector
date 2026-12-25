# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Pruebas de las rutas administrativas y del bloqueo Desktop."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import cacao_accounting
import cacao_accounting_modulo_evershop
from cacao_accounting.database import Party, PriceList, StockBin, database
from flask import Blueprint, Flask, render_template_string
from flask_babel import Babel
from markupsafe import Markup
from sqlalchemy import select

from cacao_accounting_modulo_evershop import icon as evershop_icon
from cacao_accounting_modulo_evershop.services import save_connection


def test_index_requiere_sesion(app) -> None:
    """La administración del conector no es pública."""
    response = app.test_client().get("/integrations/evershop/")
    assert response.status_code in {302, 401, 403}


def test_desktop_oculta_todas_las_rutas(app, admin_client) -> None:
    """En Desktop las rutas responden 404 aunque exista sesión."""
    app.config["MODO_ESCRITORIO"] = True
    try:
        assert admin_client.get("/integrations/evershop/").status_code == 404
        assert admin_client.get("/integrations/evershop/connections/new").status_code == 404
    finally:
        app.config["MODO_ESCRITORIO"] = False


def test_pantalla_de_conexion_lista_opciones(app, admin_client) -> None:
    """El formulario carga listas y bodegas dentro de la compañía autorizada."""
    response = admin_client.get("/integrations/evershop/connections/new?company=cacao")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Lista venta" in body
    assert "BOD01" in body


def _render_evershop_sidebar(*, allowed: bool) -> str:
    """Renderiza el macro real del core con los metadatos del plugin EverShop."""
    core_templates = Path(cacao_accounting.__file__).parent / "templates"
    app = Flask("evershop-sidebar-test", template_folder=str(core_templates))
    Babel(app)
    evershop = Blueprint("evershop", __name__)
    evershop.add_url_rule("/", endpoint="index", view_func=lambda: "EverShop")
    login = Blueprint("login", __name__)
    login.add_url_rule(
        "/logout", endpoint="cerrar_sesion", view_func=lambda: "", methods=["POST"]
    )
    app.register_blueprint(evershop, url_prefix="/integrations/evershop")
    app.register_blueprint(login)
    app.jinja_env.globals.update(
        {
            "modulos_extra": [cacao_accounting_modulo_evershop],
            "validar_modulo_activo": lambda module_name: module_name == "evershop",
            "tiene_acceso_bi_empresa": lambda _module_name, _user_id: allowed,
            "usuario": SimpleNamespace(id="test-user"),
            "_": lambda message, **_kwargs: message,
            "csrf_token": lambda: "test-csrf-token",
        }
    )
    with app.test_request_context("/integrations/evershop/"):
        return render_template_string(
            '{% from "macros.html" import barralateral %}{{ barralateral() }}'
        )


def test_menu_cloud_renderiza_el_icono_evershop_como_markup() -> None:
    """La barra lateral renderiza el icono fijo sin escapar el HTML ni ocultar el nombre."""
    assert isinstance(evershop_icon, Markup)
    body = _render_evershop_sidebar(allowed=True)
    assert (
        '<a href="/integrations/evershop/" aria-label="EverShop" class="nav-link">'
        in body
    )
    assert '<i class="bi bi-shop-window"></i>' in body
    assert '&lt;i class="bi bi-shop-window"' not in body


def test_menu_cloud_oculta_evershop_sin_permiso_bi() -> None:
    """El icono no elude la autorización BI existente de la barra lateral."""
    body = _render_evershop_sidebar(allowed=False)
    assert "bi-shop-window" not in body
    assert 'aria-label="EverShop"' not in body


def test_crea_y_muestra_conexion(app, admin_client) -> None:
    """La conexión creada desde la ruta aparece en el listado sin secretos."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        price_list = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        connection = save_connection(
            company="cacao",
            store_url="https://shop.example.test",
            email="admin@example.test",
            password="secret",
            price_list_id=price_list.id,
            warehouse="BOD01",
            currency="NIO",
            attribute_group_id=1,
            package_id=2,
            customer_id=customer.id,
            shipping_item_code="FLETE",
            is_active=True,
        )
        connection_id = connection.id
    response = admin_client.get("/integrations/evershop/")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "shop.example.test" in body
    assert "secret" not in body
    detail = admin_client.get(f"/integrations/evershop/connections/{connection_id}")
    assert detail.status_code == 200
    assert "admin@example.test" not in detail.get_data(as_text=True)


class RouteFakeClient:
    """Cliente remoto mínimo para ejercitar las rutas administrativas."""

    def __init__(self) -> None:
        self.products: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []

    def test_connection(self) -> dict:
        return {"data": {"product": None}}

    def find_product_by_sku(self, sku: str):
        return self.products.get(sku)

    def request(self, method: str, path: str, payload: dict | None = None, **_kwargs):
        self.calls.append((method, path))
        payload = payload or {}
        if method == "POST" and path == "/products":
            external_id = f"product-{len(self.products) + 1}"
            self.products[payload["sku"]] = {"uuid": external_id, **payload}
            return {"data": {"uuid": external_id}}
        if method == "PATCH" and path.startswith("/products/"):
            for product in self.products.values():
                if product["uuid"] == path.rsplit("/", 1)[-1]:
                    product.update(payload)
                    return {"data": product}
        return {"data": {}}

    def get_order(self, _uuid: str):
        return {
            "uuid": "order-route-1",
            "orderNumber": "10001",
            "status": {"code": "processing"},
            "currency": "NIO",
            "placedAt": "2026-05-15T10:00:00Z",
            "createdAt": "2026-05-15T10:00:00Z",
            "updatedAt": "2026-05-15T10:00:00Z",
            "subTotalWithDiscount": {"value": 200},
            "shippingFeeExclTax": {"value": 0},
            "grandTotal": {"value": 200},
            "totalTaxAmount": {"value": 0},
            "paymentStatus": {"code": "pending"},
            "shipmentStatus": {"code": "pending"},
            "items": [
                {
                    "productSku": "ART01",
                    "productName": "Artículo uno",
                    "qty": 2,
                    "productPrice": {"value": 100},
                    "discountAmount": {"value": 0},
                }
            ],
        }


def _form_data(app) -> dict:
    """Datos de formulario válidos para una conexión."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        price_list = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
    return {
        "company": "cacao",
        "store_url": "https://shop.example.test",
        "email": "admin@example.test",
        "password": "secret",
        "price_list_id": price_list.id,
        "warehouse": "BOD01",
        "currency": "NIO",
        "attribute_group_id": "1",
        "package_id": "2",
        "customer_id": customer.id,
        "shipping_item_code": "FLETE",
        "webhook_secret": "test-webhook-secret",
        "visibility": "1",
        "import_orders": "1",
        "is_active": "1",
    }


def test_crea_conexion_desde_formulario(app, admin_client) -> None:
    """El POST crea la conexión y redirige a su edición."""
    response = admin_client.post("/integrations/evershop/connections/new", data=_form_data(app))
    assert response.status_code == 302
    from cacao_accounting_modulo_evershop.models import EcommerceConnection

    with app.app_context():
        connection = database.session.execute(select(EcommerceConnection)).scalar_one()
        assert connection.store_url == "https://shop.example.test"
        assert connection.api_password_encrypted != "secret"


def test_edita_conexion_sin_cambiar_password(app, admin_client) -> None:
    """Editar sin contraseña conserva la credencial cifrada anterior."""
    from cacao_accounting_modulo_evershop.services import save_connection

    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        before = connection.api_password_encrypted
        connection_id = connection.id
    data.pop("password")
    data["store_url"] = "https://shop2.example.test"
    response = admin_client.post(f"/integrations/evershop/connections/{connection_id}", data=data)
    assert response.status_code == 302
    with app.app_context():
        from cacao_accounting_modulo_evershop.models import EcommerceConnection

        updated = database.session.get(EcommerceConnection, connection_id)
        assert updated.store_url == "https://shop2.example.test"
        assert updated.api_password_encrypted == before


def test_catalogo_selecciona_y_sincroniza(app, admin_client, monkeypatch) -> None:
    """La pantalla de catálogo guarda selección y ejecuta sincronización."""
    from cacao_accounting_modulo_evershop import services

    fake = RouteFakeClient()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    data = _form_data(app)
    with app.app_context():
        from cacao_accounting_modulo_evershop.services import save_connection

        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2, "inventory_sync_enabled": True})
        connection_id = connection.id
    selected = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog",
        data={"action": "select", "item_codes": ["ART01"]},
    )
    assert selected.status_code == 302
    with app.app_context():
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        stock.reserved_qty = 3
        database.session.commit()
    synced = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog",
        data={"action": "sync", "item_codes": ["ART01"]},
    )
    assert synced.status_code == 302
    assert fake.products["ART01"]["sku"] == "ART01"
    assert fake.products["ART01"]["qty"] == 7
    assert fake.products["ART01"]["manage_stock"] is True
    page = admin_client.get(f"/integrations/evershop/connections/{connection_id}/catalog?search=ART")
    assert page.status_code == 200
    assert "ART01" in page.get_data(as_text=True)
    assert "Sincronizar" in page.get_data(as_text=True)


def test_edita_propiedades_desde_la_interfaz(app, admin_client) -> None:
    """La pantalla actualiza propiedades mediante el servicio de catálogo."""
    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        connection_id = connection.id
    response = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog/items/ART01/properties",
        data={
            "property_code": ["color", "size"],
            "value_code": ["black", "m"],
            "display_value": ["Negro", "Mediana"],
        },
    )
    assert response.status_code == 302
    page = admin_client.get(f"/integrations/evershop/connections/{connection_id}/catalog/items/ART01/properties")
    body = page.get_data(as_text=True)
    assert "color" in body
    assert "Mediana" in body
    with app.app_context():
        from cacao_accounting.database import AuditTrail

        audit = database.session.execute(select(AuditTrail).filter_by(document_type="item_properties")).scalar_one()
        assert audit.company == "cacao"
        assert "Mediana" in audit.after_json


def test_crea_edita_y_elimina_grupo_desde_la_interfaz(app, admin_client) -> None:
    """La interfaz administra grupos con las validaciones del core."""
    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        connection_id = connection.id
    property_response = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog/items/ART01/properties",
        data={"property_code": ["color"], "value_code": ["black"], "display_value": ["Negro"]},
    )
    assert property_response.status_code == 302
    group_response = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog/groups",
        data={"code": "CAMISETA", "name": "Camiseta", "axes": "color", "item_codes": ["ART01"], "is_active": "1"},
    )
    assert group_response.status_code == 302
    detail = admin_client.get(f"/integrations/evershop/connections/{connection_id}/catalog/groups?code=CAMISETA")
    assert detail.status_code == 200
    assert "camiseta" in detail.get_data(as_text=True)
    locked_property = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog/items/ART01/properties",
        data={"property_code": ["color"], "value_code": ["white"], "display_value": ["Blanco"]},
    )
    assert locked_property.status_code == 200
    assert "Retire el artículo de sus grupos" in locked_property.get_data(as_text=True)
    with app.app_context():
        from cacao_accounting.ecommerce_catalog import get_catalog_item

        assert get_catalog_item("cacao", "ART01").properties[0].value_code == "black"
    update = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog/groups",
        data={"code": "CAMISETA", "name": "Camiseta Básica", "axes": "color", "item_codes": ["ART01"], "is_active": "1"},
    )
    assert update.status_code == 302
    updated = admin_client.get(f"/integrations/evershop/connections/{connection_id}/catalog/groups?code=CAMISETA")
    assert "Camiseta Básica" in updated.get_data(as_text=True)
    deleted = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog/groups",
        data={"action": "delete", "code": "CAMISETA"},
    )
    assert deleted.status_code == 302
    page = admin_client.get(f"/integrations/evershop/connections/{connection_id}/catalog/groups")
    assert "camiseta" not in page.get_data(as_text=True)


def test_pedidos_importa_y_procesa(app, admin_client, monkeypatch) -> None:
    """La pantalla de pedidos importa por UUID y procesa la cola."""
    from cacao_accounting_modulo_evershop import services
    from cacao_accounting_modulo_evershop.models import EcommerceProductMap

    fake = RouteFakeClient()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    data = _form_data(app)
    with app.app_context():
        from cacao_accounting_modulo_evershop.services import save_connection

        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        database.session.add(
            EcommerceProductMap(
                connection_id=connection.id,
                item_code="ART01",
                external_product_id="product-1",
                is_published=True,
                sync_status="synced",
            )
        )
        database.session.commit()
        connection_id = connection.id
    response = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/orders",
        data={"action": "import", "external_order_id": "order-route-1"},
    )
    assert response.status_code == 302
    with app.app_context():
        from cacao_accounting.database import SalesOrder

        assert database.session.execute(select(SalesOrder)).first() is not None
    page = admin_client.get(f"/integrations/evershop/connections/{connection_id}/orders")
    assert page.status_code == 200
    processed = admin_client.post(f"/integrations/evershop/connections/{connection_id}/orders", data={"action": "process"})
    assert processed.status_code == 302


def test_webhook_firma_deduplica_y_rechaza_invalido(app) -> None:
    """El endpoint público acepta firma válida, deduplica y rechaza firmas malas."""
    import hashlib
    import hmac
    import json
    from datetime import UTC, datetime

    from cacao_accounting_modulo_evershop.crypto import decrypt_secret
    from cacao_accounting_modulo_evershop.services import save_connection

    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        connection_id = connection.id
        secret = decrypt_secret(connection.webhook_secret_encrypted)
    body = json.dumps({"id": "delivery-route-1", "topic": "order_created", "data": {}}).encode()
    timestamp = int(datetime.now(tz=UTC).timestamp())
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    headers = {
        "X-EverShop-Signature": f"t={timestamp},v1={digest}",
        "X-EverShop-Delivery": "delivery-route-1",
        "X-EverShop-Topic": "order_created",
        "Content-Type": "application/json",
    }
    client = app.test_client()
    accepted = client.post(f"/integrations/evershop/connections/{connection_id}/webhook", data=body, headers=headers)
    duplicate = client.post(f"/integrations/evershop/connections/{connection_id}/webhook", data=body, headers=headers)
    bad = client.post(
        f"/integrations/evershop/connections/{connection_id}/webhook",
        data=body,
        headers={**headers, "X-EverShop-Signature": f"t={timestamp},v1={'0' * 64}"},
    )
    assert accepted.status_code == 200
    assert accepted.get_json()["duplicate"] is False
    assert duplicate.get_json()["duplicate"] is True
    assert bad.status_code == 400


def test_formulario_muestra_errores_de_conexion(app, admin_client) -> None:
    """Una URL inválida o un paquete no numérico se informan sin crear la conexión."""
    invalid_url = {**_form_data(app), "store_url": "http://inseguro.test"}
    response = admin_client.post("/integrations/evershop/connections/new", data=invalid_url)
    assert response.status_code == 200
    assert "HTTPS" in response.get_data(as_text=True)
    invalid_package = {**_form_data(app), "package_id": "no-numero"}
    response = admin_client.post("/integrations/evershop/connections/new", data=invalid_package)
    assert response.status_code == 200
    assert "inválido" in response.get_data(as_text=True)


def test_edicion_muestra_error_sin_perder_conexion(app, admin_client) -> None:
    """Un error al editar conserva la pantalla y no altera la conexión."""
    from cacao_accounting_modulo_evershop.services import save_connection

    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        connection_id = connection.id
    response = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}",
        data={**data, "store_url": "http://inseguro.test"},
    )
    assert response.status_code == 200
    assert "HTTPS" in response.get_data(as_text=True)


def test_probar_conexion_informa_exito_y_error(app, admin_client, monkeypatch) -> None:
    """La prueba de conexión muestra el resultado del cliente remoto."""
    from cacao_accounting_modulo_evershop import routes
    from cacao_accounting_modulo_evershop.services import save_connection

    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        connection_id = connection.id
    monkeypatch.setattr(routes, "test_connection", lambda _connection: {"ok": True})
    success = admin_client.post(f"/integrations/evershop/connections/{connection_id}/test")
    assert success.status_code == 302

    def _fail(_connection):
        raise routes.ConnectorError("sin acceso")

    monkeypatch.setattr(routes, "test_connection", _fail)
    failure = admin_client.post(f"/integrations/evershop/connections/{connection_id}/test")
    assert failure.status_code == 302


def test_catalogo_y_pedidos_informan_errores(app, admin_client, monkeypatch) -> None:
    """Las acciones manuales con datos inválidos no rompen la pantalla."""
    from cacao_accounting_modulo_evershop import routes
    from cacao_accounting_modulo_evershop.services import save_connection

    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2})
        connection_id = connection.id
    catalog_error = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/catalog",
        data={"action": "select", "item_codes": ["NO-EXISTE"]},
    )
    assert catalog_error.status_code == 302

    def _fail(*_args, **_kwargs):
        raise routes.ConnectorError("pedido inválido")

    monkeypatch.setattr(routes, "import_order", _fail)
    order_error = admin_client.post(
        f"/integrations/evershop/connections/{connection_id}/orders",
        data={"action": "import", "external_order_id": "x"},
    )
    assert order_error.status_code == 302


def test_webhook_inactivo_no_existe(app) -> None:
    """Una conexión inactiva no expone el endpoint de webhooks."""
    from cacao_accounting_modulo_evershop.services import save_connection

    data = _form_data(app)
    with app.app_context():
        connection = save_connection(**{**data, "attribute_group_id": 1, "package_id": 2, "is_active": False})
        connection_id = connection.id
    response = app.test_client().post(f"/integrations/evershop/connections/{connection_id}/webhook", data=b"{}")
    assert response.status_code == 404
