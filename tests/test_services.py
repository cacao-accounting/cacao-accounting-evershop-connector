# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Pruebas de publicación de catálogo, pedidos y webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from cacao_accounting.database import Party, PriceList, SalesOrder, database
from cacao_accounting.database import StockBin
from cacao_accounting.ecommerce_catalog import save_catalog_group, save_item_properties
from cacao_accounting.inventario.service import InsufficientStockError
from cacao_accounting.ventas.services import create_sales_order_from_lines
from cacao_accounting_modulo_evershop import services
from cacao_accounting_modulo_evershop.crypto import decrypt_secret
from cacao_accounting_modulo_evershop.models import (
    EcommerceAttributeMap,
    EcommerceGroupMap,
    EcommerceOrderCompensation,
    EcommerceProductMap,
    EcommerceWebhookEvent,
)
from cacao_accounting_modulo_evershop.services import (
    ConnectorError,
    get_connection,
    import_order,
    receive_webhook,
    save_connection,
    select_items,
    sync_catalog,
)


class FakeEverShop:
    """Doble remoto para productos, atributos y grupos de variantes."""

    def __init__(self) -> None:
        self.products: dict[str, dict] = {}
        self.attributes: dict[str, dict] = {}
        self.variant_groups: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self._sequence = 0

    def _new_id(self, prefix: str) -> str:
        self._sequence += 1
        return f"{prefix}-{self._sequence}"

    def find_product_by_sku(self, sku: str) -> dict | None:
        return self.products.get(sku)

    def find_attribute_by_code(self, code: str) -> dict | None:
        remote = self.attributes.get(code)
        return json.loads(json.dumps(remote)) if remote else None

    def request(self, method: str, path: str, payload: dict | None = None, **_kwargs) -> dict:
        payload = payload or {}
        self.calls.append((method, path))
        if method == "POST" and path == "/products":
            if payload["sku"] in self.products:
                raise AssertionError("Producto duplicado")
            external_id = self._new_id("product")
            self.products[payload["sku"]] = {
                "uuid": external_id,
                "sku": payload["sku"],
                **payload,
            }
            return {"data": {"uuid": external_id}}
        if method == "PATCH" and path.startswith("/products/"):
            external_id = path.rsplit("/", 1)[-1]
            for product in self.products.values():
                if product["uuid"] == external_id:
                    product.update(payload)
                    return {"data": product}
            raise AssertionError("Producto remoto inexistente")
        if method == "POST" and path == "/attributes":
            code = payload["attribute_code"]
            external_id = self._new_id("attr")
            options = [
                {
                    "attributeOptionId": str(100 + index),
                    "optionText": option["option_text"],
                }
                for index, option in enumerate(payload.get("options") or [])
            ]
            self.attributes[code] = {
                "uuid": external_id,
                "attributeId": str(10 + self._sequence),
                "attributeCode": code,
                "attributeName": payload["attribute_name"],
                "options": options,
            }
            return {"data": self.attributes[code]}
        if method == "POST" and path == "/variantGroups":
            external_id = self._new_id("group")
            self.variant_groups[external_id] = {"uuid": external_id, **payload}
            return {"data": {"uuid": external_id}}
        if method == "POST" and path.startswith("/variantGroups/") and path.endswith("/items"):
            return {"data": {"ok": True}}
        raise AssertionError(f"Llamada remota inesperada: {method} {path}")


class FakeOrderClient:
    """Doble de consultas GraphQL de pedidos."""

    def __init__(self, order: dict) -> None:
        self.order = order
        self.calls = 0

    def get_order(self, _uuid: str) -> dict:
        self.calls += 1
        return self.order

    def cancel_order(self, _uuid: str, _reason: str) -> dict:
        self.order["status"] = {"code": "canceled"}
        self.order["paymentStatus"] = {"code": "canceled"}
        return {"data": {}}

    def refund_order(self, _uuid: str, _amount: str) -> dict:
        return {"data": {"isFullRefund": True}}


def _connection(app, **overrides):
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        listing = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        values = {
            "company": "cacao",
            "store_url": "https://shop.example.test",
            "email": "admin@example.test",
            "password": "secret",
            "price_list_id": listing.id,
            "warehouse": "BOD01",
            "currency": "NIO",
            "attribute_group_id": 1,
            "package_id": 2,
            "customer_id": customer.id,
            "shipping_item_code": "FLETE",
            "webhook_secret": "test-webhook-secret",
            "is_active": True,
        }
        values.update(overrides)
        connection = save_connection(**values)
        return database.session.get(type(connection), connection.id)


def _map_item(app, connection, sku: str) -> None:
    """Registra el mapeo remoto que un pedido necesita para resolver el SKU."""
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        database.session.add(
            EcommerceProductMap(
                connection_id=connection.id,
                item_code=sku,
                external_product_id=f"remote-{sku}",
                is_published=True,
                sync_status="synced",
            )
        )
        database.session.commit()


def _order_payload(**overrides) -> dict:
    order = {
        "orderId": "1",
        "uuid": "order-uuid-1",
        "orderNumber": "10001",
        "status": {"code": "processing", "name": "Processing"},
        "currency": "NIO",
        "customerEmail": "buyer@example.test",
        "placedAt": "2026-05-15T10:00:00Z",
        "createdAt": "2026-05-15T10:00:00Z",
        "updatedAt": "2026-05-15T10:00:00Z",
        "subTotal": {"value": 200},
        "subTotalWithDiscount": {"value": 200},
        "shippingFeeExclTax": {"value": 0},
        "shippingFeeInclTax": {"value": 0},
        "taxAmount": {"value": 0},
        "totalTaxAmount": {"value": 0},
        "discountAmount": {"value": 0},
        "grandTotal": {"value": 200},
        "paymentStatus": {"code": "pending"},
        "shipmentStatus": {"code": "pending"},
        "items": [
            {
                "productSku": "ART01",
                "productName": "Artículo uno",
                "qty": 2,
                "productPrice": {"value": 100},
                "finalPrice": {"value": 100},
                "taxAmount": {"value": 0},
                "discountAmount": {"value": 0},
                "lineTotal": {"value": 200},
                "lineTotalInclTax": {"value": 200},
            }
        ],
    }
    order.update(overrides)
    return order


def test_publica_producto_simple_de_forma_idempotente(app, monkeypatch) -> None:
    """La segunda sincronización actualiza el mismo producto sin duplicarlo."""
    connection = _connection(app)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        select_items(connection, ["ART01"])
        first = sync_catalog(connection)
        second = sync_catalog(connection)
        mapping = database.session.execute(select(EcommerceProductMap)).scalar_one()
        assert first["items"] == 1
        assert second["items"] == 1
        assert mapping.external_product_id.startswith("product-")
        assert mapping.is_published is True
        assert sum(1 for method, _ in fake.calls if method == "POST") == 1
        assert any(method == "PATCH" for method, _ in fake.calls)
        assert fake.products["ART01"]["price"] == "100.00"
        assert fake.products["ART01"]["qty"] == 0
        assert fake.products["ART01"]["manage_stock"] is False
        assert fake.products["ART01"]["stock_availability"] is True


def test_sync_inventory_publica_solo_disponibilidad_actual(app, monkeypatch) -> None:
    """La tarea de inventario modifica cantidad sin volver a publicar el catálogo."""
    connection = _connection(app, inventory_sync_enabled=True)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        select_items(connection, ["ART01"])
        assert services.sync_catalog(connection)["items"] == 1
        product = fake.products["ART01"]
        assert product["qty"] == 10
        assert product["manage_stock"] is True

        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        stock.reserved_qty = Decimal("3")
        database.session.commit()
        previous_payload = dict(product)

        result = services.sync_inventory(connection, client=fake)

        assert result == {"items": 1, "errors": []}
        assert product["qty"] == 7
        assert product["name"] == previous_payload["name"]
        assert product["price"] == previous_payload["price"]
        assert fake.calls[-1] == ("PATCH", f"/products/{product['uuid']}")


def test_publica_grupo_de_variantes_con_opciones_unicas(app, monkeypatch) -> None:
    """Un grupo crea atributos, opciones y variantes una sola vez."""
    connection = _connection(app)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        save_item_properties(
            "ART01",
            [{"property_code": "color", "value_code": "rojo", "display_value": "Rojo"}],
        )
        save_item_properties(
            "ART02",
            [{"property_code": "color", "value_code": "azul", "display_value": "Azul"}],
        )
        save_catalog_group(
            "cacao",
            "camisas",
            "Camisas",
            ["color"],
            [{"item_code": "ART01"}, {"item_code": "ART02"}],
        )
        database.session.commit()
        select_items(connection, ["ART01", "ART02"])
        first = sync_catalog(connection)
        calls_after_first = len(fake.calls)
        second = sync_catalog(connection)
        group_map = database.session.execute(select(EcommerceGroupMap)).scalar_one()
        attribute_map = database.session.execute(select(EcommerceAttributeMap)).scalar_one()
        assert first["groups"][0]["published"] == 2
        assert second["groups"][0]["published"] == 2
        assert group_map.external_variant_group_id.startswith("group-")
        assert attribute_map.external_attribute_id.startswith("attr-")
        assert len(fake.attributes["cacao_color"]["options"]) == 2
        assert sum(1 for method, path in fake.calls if method == "POST" and path == "/variantGroups") == 1
        assert len(fake.calls) > calls_after_first


def test_importa_pedido_una_sola_vez_y_reutiliza_el_mapeo(app) -> None:
    """El mismo pedido externo no crea una segunda orden de venta."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    fake = FakeOrderClient(_order_payload())
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        first = import_order(connection, "order-uuid-1", client=fake)
        second = import_order(connection, "order-uuid-1", client=fake)
        orders = list(database.session.execute(select(SalesOrder)).scalars())
        assert first.sales_order_id == second.sales_order_id
        assert len(orders) == 1
        assert orders[0].total == Decimal("200.0000")
        assert orders[0].stock_reservation_status == "reserved"
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert stock.reserved_qty == Decimal("2.000000000")
        assert fake.calls == 1


def test_rechaza_importacion_si_no_alcanza_el_stock_y_encola_compensacion(app) -> None:
    """La reserva fallida revierte la venta y registra compensación recuperable."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    fake = FakeOrderClient(_order_payload())
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        stock.actual_qty = Decimal("1")
        mapping = import_order(connection, "order-uuid-short-stock", client=fake)
        assert database.session.execute(select(SalesOrder)).first() is None
        assert mapping.sync_status == "rejected_stock"
        incident = database.session.execute(select(EcommerceOrderCompensation)).scalar_one()
        assert incident.status == "pending"
        assert stock.reserved_qty == Decimal("0")
        result = services.process_pending_compensations(connection, client=fake)
        assert result["completed"] == 1
        assert incident.status == "completed"


@pytest.mark.skipif(
    not os.environ.get("EVERSHOP_TEST_DATABASE_URL"),
    reason="Requiere una base PostgreSQL desechable indicada en EVERSHOP_TEST_DATABASE_URL",
)
def test_postgres_dos_pedidos_por_ultima_unidad_solo_reserva_uno(app, monkeypatch) -> None:
    """La reserva transaccional del Core serializa dos importaciones concurrentes."""
    connection = _connection(app)
    connection_id = connection.id
    _map_item(app, connection, "ART01")
    with app.app_context():
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        stock.actual_qty = Decimal("1")
        stock.reserved_qty = Decimal("0")
        database.session.commit()

    original_create = services.create_sales_order_from_lines
    release_together = threading.Barrier(2)

    def concurrent_create(**kwargs):
        release_together.wait(timeout=10)
        return original_create(**kwargs)

    monkeypatch.setattr(services, "create_sales_order_from_lines", concurrent_create)

    def import_one(index: int) -> str:
        order_id = f"postgres-concurrent-{index}"
        payload = _order_payload(uuid=order_id, orderId=str(index), orderNumber=f"PG-{index}")
        payload["subTotal"] = {"value": 100}
        payload["subTotalWithDiscount"] = {"value": 100}
        payload["grandTotal"] = {"value": 100}
        payload["items"][0]["qty"] = 1
        payload["items"][0]["lineTotal"] = {"value": 100}
        payload["items"][0]["lineTotalInclTax"] = {"value": 100}
        with app.app_context():
            try:
                scoped_connection = database.session.get(type(connection), connection_id)
                result = import_order(scoped_connection, order_id, client=FakeOrderClient(payload))
                return result.sync_status
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(import_one, (1, 2)))

    assert sorted(results) == ["imported", "rejected_stock"]
    with app.app_context():
        assert len(list(database.session.execute(select(SalesOrder)).scalars())) == 1
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert stock.actual_qty == Decimal("1")
        assert stock.reserved_qty == Decimal("1")
        assert len(list(database.session.execute(select(EcommerceOrderCompensation)).scalars())) == 1


@pytest.mark.skipif(
    not os.environ.get("EVERSHOP_TEST_DATABASE_URL"),
    reason="Requiere una base PostgreSQL desechable indicada en EVERSHOP_TEST_DATABASE_URL",
)
def test_postgres_venta_pos_y_evershop_compiten_por_ultima_unidad(app, monkeypatch) -> None:
    """POS y EverShop comparten la reserva atómica del Core en una carrera real."""
    connection = _connection(app)
    connection_id = connection.id
    _map_item(app, connection, "ART01")
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        customer_id = customer.id
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        stock.actual_qty = Decimal("1")
        stock.reserved_qty = Decimal("0")
        database.session.commit()

    release_together = threading.Barrier(2)
    connector_create = services.create_sales_order_from_lines

    def synchronize_connector_create(**kwargs):
        release_together.wait(timeout=10)
        return connector_create(**kwargs)

    monkeypatch.setattr(services, "create_sales_order_from_lines", synchronize_connector_create)

    def import_evershop() -> str:
        payload = _order_payload(uuid="postgres-pos-race-evershop", orderId="EVS-POS", orderNumber="RACE-EVS")
        payload["subTotal"] = {"value": 100}
        payload["subTotalWithDiscount"] = {"value": 100}
        payload["grandTotal"] = {"value": 100}
        payload["items"][0]["qty"] = 1
        payload["items"][0]["lineTotal"] = {"value": 100}
        payload["items"][0]["lineTotalInclTax"] = {"value": 100}
        with app.app_context():
            try:
                scoped_connection = database.session.get(type(connection), connection_id)
                result = import_order(
                    scoped_connection,
                    "postgres-pos-race-evershop",
                    client=FakeOrderClient(payload),
                )
                return f"evershop:{result.sync_status}"
            finally:
                database.session.remove()

    def sell_from_pos() -> str:
        with app.app_context():
            try:
                release_together.wait(timeout=10)
                create_sales_order_from_lines(
                    company="cacao",
                    customer_id=customer_id,
                    posting_date=date(2026, 5, 15),
                    transaction_currency="NIO",
                    lines=[
                        {
                            "item_code": "ART01",
                            "qty": 1,
                            "rate": "100",
                            "uom": "UND",
                            "warehouse": "BOD01",
                        }
                    ],
                    reserve_stock=True,
                )
                database.session.commit()
                return "pos:imported"
            except InsufficientStockError:
                database.session.rollback()
                return "pos:rejected_stock"
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda operation: operation(), (import_evershop, sell_from_pos)))

    assert sorted(results) == ["evershop:imported", "pos:rejected_stock"] or sorted(results) == [
        "evershop:rejected_stock",
        "pos:imported",
    ]
    with app.app_context():
        orders = list(database.session.execute(select(SalesOrder)).scalars())
        assert len(orders) == 1
        stock = database.session.execute(
            select(StockBin).filter_by(company="cacao", item_code="ART01", warehouse="BOD01")
        ).scalar_one()
        assert stock.actual_qty == Decimal("1")
        assert stock.reserved_qty == Decimal("1")


def test_compensacion_no_reintenta_pedido_ya_entregado(app) -> None:
    """Una orden que EverShop marca entregada requiere revisión manual."""
    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        incident = EcommerceOrderCompensation(
            connection_id=connection.id,
            external_order_id="delivered-order",
            payment_method="cod",
            payment_status="cod_pending",
            status="pending",
            available_at=datetime.now(tz=UTC),
        )
        database.session.add(incident)
        database.session.commit()

        class DeliveredOrder:
            def get_order(self, _order_id):
                return {
                    "status": {"code": "processing"},
                    "shipmentStatus": {"code": "delivered"},
                    "paymentStatus": {"code": "cod_pending"},
                    "paymentMethod": "cod",
                }

            def cancel_order(self, *_args):
                raise AssertionError("EverShop no permite cancelar una orden entregada")

        result = services.process_pending_compensations(connection, client=DeliveredOrder())
        assert result["manual_review"] == 1
        assert incident.status == "manual_review"


@pytest.mark.skipif(
    not os.environ.get("EVERSHOP_TEST_DATABASE_URL"),
    reason="Requiere PostgreSQL real para verificar el bloqueo de compensaciones concurrentes",
)
def test_postgres_dos_workers_no_procesan_la_misma_compensacion(app) -> None:
    """El segundo worker omite una compensación que el primero mantiene bloqueada."""
    from cacao_accounting_modulo_evershop.models import EcommerceOrderCompensation

    connection = _connection(app)
    connection_id = connection.id
    with app.app_context():
        connection = database.session.get(type(connection), connection_id)
        incident = EcommerceOrderCompensation(
            connection_id=connection.id,
            external_order_id="concurrent-compensation-order",
            payment_method="cod",
            payment_status="cod_pending",
            status="pending",
            available_at=datetime.now(tz=UTC),
        )
        database.session.add(incident)
        database.session.commit()
        incident_id = incident.id

    remote_read_started = threading.Event()
    allow_first_worker_to_finish = threading.Event()

    class BlockingCanceledOrder:
        calls = 0

        def get_order(self, _order_id):
            self.calls += 1
            remote_read_started.set()
            assert allow_first_worker_to_finish.wait(timeout=10)
            return {"status": {"code": "canceled"}, "paymentStatus": {"code": "canceled"}}

    class UnexpectedRemoteCall:
        def get_order(self, _order_id):
            raise AssertionError("El segundo worker no debe procesar una fila bloqueada")

    first_client = BlockingCanceledOrder()

    def run_first_worker():
        with app.app_context():
            database.session.remove()
            current = database.session.get(type(connection), connection_id)
            try:
                return services.process_pending_compensations(current, client=first_client)
            finally:
                database.session.remove()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run_first_worker)
        if not remote_read_started.wait(timeout=10):
            allow_first_worker_to_finish.set()
            first.result(timeout=10)
            pytest.fail("El primer worker no alcanzó la consulta remota")
        with app.app_context():
            database.session.remove()
            current = database.session.get(type(connection), connection_id)
            second = services.process_pending_compensations(current, client=UnexpectedRemoteCall())
        allow_first_worker_to_finish.set()
        first_result = first.result(timeout=10)

    assert second == {"completed": 0, "retry": 0, "manual_review": 0}
    assert first_result["completed"] == 1
    assert first_client.calls == 1
    with app.app_context():
        persisted = database.session.get(EcommerceOrderCompensation, incident_id)
        assert persisted.status == "completed"


def test_compensacion_no_reintenta_reembolso_ambiguo(app) -> None:
    """Un timeout en el gateway deja revisión manual para evitar doble reembolso."""
    from cacao_accounting_modulo_evershop.client import EverShopError
    from cacao_accounting_modulo_evershop.models import EcommerceOrderCompensation

    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        database.session.add(
            EcommerceOrderCompensation(
                connection_id=connection.id,
                external_order_id="paid-order",
                payment_method="stripe",
                payment_status="paid",
                status="pending",
                available_at=datetime.now(tz=UTC),
            )
        )
        database.session.commit()

        class TimedOutRefund:
            reads = 0

            def get_order(self, _order_id):
                self.reads += 1
                return {
                    "status": {"code": "processing"},
                    "paymentStatus": {"code": "paid"},
                    "paymentMethod": "stripe",
                    "canRefund": True,
                    "grandTotal": {"value": 12.5},
                }

            def refund_order(self, _order_id, _amount):
                raise EverShopError("timeout", code="http_timeout", retryable=True)

        result = services.process_pending_compensations(connection, client=TimedOutRefund())
        incident = database.session.execute(select(EcommerceOrderCompensation)).scalar_one()
        assert result["manual_review"] == 1
        assert incident.status == "manual_review"
        assert incident.attempts == 1
        assert incident.last_error


def test_timeout_de_reembolso_reconcilia_estado_remoto_antes_de_revision(app) -> None:
    """Un reembolso confirmado remoto se completa sin repetir la petición."""
    from cacao_accounting_modulo_evershop.client import EverShopError
    from cacao_accounting_modulo_evershop.models import EcommerceOrderCompensation

    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        incident = EcommerceOrderCompensation(
            connection_id=connection.id,
            external_order_id="paid-order-timeout-refunded",
            payment_method="stripe",
            payment_status="paid",
            status="pending",
            available_at=datetime.now(tz=UTC),
        )
        database.session.add(incident)
        database.session.commit()

        class RefundedAfterTimeout:
            def __init__(self):
                self.refund_calls = 0
                self.reads = 0
                self.order = {
                    "status": {"code": "processing"},
                    "paymentStatus": {"code": "paid"},
                    "paymentMethod": "stripe",
                    "canRefund": True,
                    "grandTotal": {"value": 12.5},
                }

            def get_order(self, _order_id):
                self.reads += 1
                return self.order

            def refund_order(self, _order_id, _amount):
                self.refund_calls += 1
                self.order = {
                    **self.order,
                    "paymentStatus": {"code": "stripe_refunded"},
                    "canRefund": False,
                }
                raise EverShopError("timeout after provider accepted refund", code="http_timeout")

        fake = RefundedAfterTimeout()
        result = services.process_pending_compensations(connection, client=fake)

        assert result["completed"] == 1
        assert result["manual_review"] == 0
        assert fake.refund_calls == 1
        assert fake.reads == 2
        assert incident.status == "completed"
        assert incident.completed_at is not None
        assert incident.last_error is None


def test_reembolso_confirmado_completa_compensacion_pagada(app) -> None:
    """La respuesta explícita de EverShop completa un reembolso total."""
    from cacao_accounting_modulo_evershop.models import EcommerceOrderCompensation

    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        incident = EcommerceOrderCompensation(
            connection_id=connection.id,
            external_order_id="paid-order-successful-refund",
            payment_method="stripe",
            payment_status="paid",
            status="pending",
            available_at=datetime.now(tz=UTC),
        )
        database.session.add(incident)
        database.session.commit()

        class ConfirmedRefund:
            def get_order(self, _order_id):
                return {
                    "status": {"code": "processing"},
                    "paymentStatus": {"code": "paid"},
                    "paymentMethod": "stripe",
                    "canRefund": True,
                    "grandTotal": {"value": 12.5},
                }

            def refund_order(self, _order_id, amount):
                assert amount == "12.5"
                return {"data": {"isFullRefund": True}}

        result = services.process_pending_compensations(connection, client=ConfirmedRefund())

        assert result["completed"] == 1
        assert incident.status == "completed"
        assert incident.completed_at is not None


def test_rechaza_pedido_con_precio_fuera_de_catalogo(app) -> None:
    """Un precio distinto al catálogo no crea documento ni mapeo."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    payload = _order_payload()
    payload["items"][0]["productPrice"] = {"value": 99}
    fake = FakeOrderClient(payload)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        with pytest.raises(ConnectorError, match="no coincide"):
            import_order(connection, "order-uuid-bad", client=fake)
        assert database.session.execute(select(SalesOrder)).first() is None


def test_webhook_valido_se_persiste_y_deduplica(app) -> None:
    """El identificador de entrega evita procesar dos veces el mismo evento."""
    connection = _connection(app)
    body = json.dumps(
        {
            "id": "delivery-1",
            "topic": "order_placed",
            "data": {"uuid": "order-uuid-1", "customerEmail": "buyer@example.test"},
        }
    ).encode()
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        secret = decrypt_secret(connection.webhook_secret_encrypted)
        timestamp = int(datetime.now(tz=UTC).timestamp())
        digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
        event, created = receive_webhook(
            connection,
            body,
            signature=f"t={timestamp},v1={digest}",
            delivery_id="delivery-1",
            topic="order_placed",
        )
        duplicate, duplicate_created = receive_webhook(
            connection,
            body,
            signature=f"t={timestamp},v1={digest}",
            delivery_id="delivery-1",
            topic="order_placed",
        )
        events = list(database.session.execute(select(EcommerceWebhookEvent)).scalars())
        assert created is True
        assert duplicate_created is False
        assert event.id == duplicate.id
        assert len(events) == 1
        assert "customerEmail" not in event.payload
        assert "buyer@example.test" not in event.payload


def test_webhook_rechaza_json_valido_no_objeto(app) -> None:
    """Un JSON escalar/lista firmado no produce error interno sin controlar."""
    connection = _connection(app)
    body = b"[]"
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        secret = decrypt_secret(connection.webhook_secret_encrypted)
        timestamp = int(datetime.now(tz=UTC).timestamp())
        digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
        with pytest.raises(ConnectorError) as error:
            receive_webhook(
                connection,
                body,
                signature=f"t={timestamp},v1={digest}",
                delivery_id=None,
                topic=None,
            )
        assert error.value.code == "webhook_invalid_payload"


def test_aislamiento_por_compania(app) -> None:
    """Una conexión no se puede cargar desde otra compañía."""
    connection = _connection(app)
    with app.app_context():
        with pytest.raises(ConnectorError, match="compañía"):
            get_connection(connection.id, company="otra")


def test_publica_disponibilidad_solo_si_esta_habilitada(app, monkeypatch) -> None:
    """Con inventario habilitado se publica la cantidad disponible de la bodega."""
    connection = _connection(app, inventory_sync_enabled=True)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        select_items(connection, ["ART01"])
        sync_catalog(connection)
        assert fake.products["ART01"]["qty"] == 10
        assert fake.products["ART01"]["manage_stock"] is True


def test_despublica_sin_eliminar_el_mapeo(app, monkeypatch) -> None:
    """Despublicar desactiva el producto remoto y conserva el historial."""
    connection = _connection(app)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        select_items(connection, ["ART01"])
        sync_catalog(connection)
        services.unpublish_item(connection, "ART01")
        mapping = database.session.execute(select(EcommerceProductMap)).scalar_one()
        assert mapping.is_published is False
        assert mapping.sync_status == "unpublished"
        assert fake.products["ART01"]["status"] == "0"


def test_seleccion_rechaza_articulos_no_vendibles(app) -> None:
    """No se puede publicar un SKU inexistente o deshabilitado."""
    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        with pytest.raises(ConnectorError, match="no están habilitados"):
            select_items(connection, ["NO-EXISTE"])


def test_importa_pedido_con_flete_y_descuento(app) -> None:
    """El flete y el descuento por línea se conservan en la orden de venta."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    payload = _order_payload()
    payload["items"][0]["discountAmount"] = {"value": 10}
    payload["subTotalWithDiscount"] = {"value": 190}
    payload["shippingFeeExclTax"] = {"value": 50}
    payload["shippingFeeInclTax"] = {"value": 50}
    payload["grandTotal"] = {"value": 240}
    fake = FakeOrderClient(payload)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        mapping = import_order(connection, "order-uuid-flete", client=fake)
        order = database.session.get(SalesOrder, mapping.sales_order_id)
        assert order.total == Decimal("240.0000")
        assert order.remarks and "Pedido EverShop" in order.remarks


def test_rechaza_totales_inconsistentes_sin_crear_documento(app) -> None:
    """Un total externo distinto al calculado detiene la importación."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    payload = _order_payload()
    payload["subTotalWithDiscount"] = {"value": 999}
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        with pytest.raises(ConnectorError, match="totales"):
            import_order(connection, "order-uuid-total", client=FakeOrderClient(payload))
        assert database.session.execute(select(SalesOrder)).first() is None


def test_procesa_webhook_order_placed_y_reserva_compromiso(app, monkeypatch) -> None:
    """Un pedido recibido por webhook se importa con reserva atómica en Cacao."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    fake = FakeOrderClient(_order_payload())
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    body = json.dumps({"id": "delivery-2", "topic": "order_placed", "data": {"uuid": "order-uuid-1"}}).encode()
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        secret = decrypt_secret(connection.webhook_secret_encrypted)
        timestamp = int(datetime.now(tz=UTC).timestamp())
        digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
        receive_webhook(
            connection,
            body,
            signature=f"t={timestamp},v1={digest}",
            delivery_id="delivery-2",
            topic="order_placed",
        )
        result = services.process_pending_events(connection)
        event = database.session.execute(select(EcommerceWebhookEvent)).scalar_one()
        assert result["processed"] == 1
        assert event.status == "processed"
        assert services.pending_external_commitments(connection, "ART01") == Decimal("0")
        order = database.session.execute(select(SalesOrder)).scalar_one()
        assert order.stock_reservation_status == "reserved"
        order.docstatus = 1
        database.session.commit()
        assert services.pending_external_commitments(connection, "ART01") == Decimal("0")


def test_procesa_trabajo_de_catalogo_encolado(app, monkeypatch) -> None:
    """Un trabajo pendiente de catálogo se reintenta y completa."""
    connection = _connection(app)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        select_items(connection, ["ART01"])
        services.enqueue_sync_job(connection, "catalog_sync")
        result = services.process_pending_jobs(connection)
        assert result["completed"] == 1
        assert fake.products["ART01"]["sku"] == "ART01"


def test_valida_datos_de_conexion_y_conserva_credenciales(app) -> None:
    """Las validaciones de alcance y credenciales fallan antes de persistir."""
    data = _connection(app)
    with app.app_context():
        connection = database.session.get(type(data), data.id)
        before_email = connection.api_email_encrypted
        before_password = connection.api_password_encrypted
        with pytest.raises(ConnectorError, match="moneda"):
            save_connection(**{**_conn_kwargs(app), "currency": "XXX"})
        with pytest.raises(ConnectorError, match="cliente"):
            save_connection(**{**_conn_kwargs(app), "customer_id": "NO-EXISTE"})
        with pytest.raises(ConnectorError, match="flete"):
            save_connection(**{**_conn_kwargs(app), "shipping_item_code": "NO-EXISTE"})
        with pytest.raises(ConnectorError, match="lista"):
            save_connection(**{**_conn_kwargs(app), "price_list_id": "NO-EXISTE"})
        with pytest.raises(ConnectorError, match="bodega"):
            save_connection(**{**_conn_kwargs(app), "warehouse": "NO-EXISTE"})
        with pytest.raises(ConnectorError, match="atributos"):
            save_connection(**{**_conn_kwargs(app), "attribute_group_id": 0})
        with pytest.raises(ConnectorError, match="contraseña"):
            save_connection(**{**_conn_kwargs(app), "email": "", "password": ""})
        updated = save_connection(
            **{
                **_conn_kwargs(app),
                "connection_id": connection.id,
                "email": "nuevo@example.test",
                "password": "nueva",
            }
        )
        assert updated.api_email_encrypted != before_email
        assert updated.api_password_encrypted != before_password


def _conn_kwargs(app) -> dict:
    """Argumentos válidos reutilizables para save_connection."""
    with app.app_context():
        customer = database.session.execute(select(Party).filter_by(code="CLI001")).scalar_one()
        listing = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        return {
            "company": "cacao",
            "store_url": "https://shop.example.test",
            "email": "admin@example.test",
            "password": "secret",
            "price_list_id": listing.id,
            "warehouse": "BOD01",
            "currency": "NIO",
            "attribute_group_id": 1,
            "package_id": 2,
            "customer_id": customer.id,
            "shipping_item_code": "FLETE",
            "webhook_secret": "test-webhook-secret",
            "is_active": True,
        }


def test_desktop_bloquea_servicios(app) -> None:
    """Los servicios también rechazan operaciones fuera de Cloud."""
    with app.app_context():
        app.config["MODO_ESCRITORIO"] = True
        try:
            with pytest.raises(ConnectorError, match="Cloud"):
                save_connection(**_conn_kwargs(app))
        finally:
            app.config["MODO_ESCRITORIO"] = False


def test_precio_invalido_y_precision(app) -> None:
    """Los precios no representables se rechazan antes de llamar a EverShop."""
    with app.app_context():
        with pytest.raises(ConnectorError, match="válido"):
            services._price_for_evershop("no-es-numero")
        with pytest.raises(ConnectorError, match="precisión"):
            services._price_for_evershop(Decimal("1.234"))


def test_publica_servicio_sin_paquete_y_reutiliza_producto_remoto(app, monkeypatch) -> None:
    """Un servicio se publica sin paquete y un SKU remoto se adopta sin duplicar."""
    connection = _connection(app, package_id=None)
    fake = FakeEverShop()
    fake.products["ART01"] = {"uuid": "remote-art01", "sku": "ART01"}
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        select_items(connection, ["FLETE"])
        result = sync_catalog(connection)
        assert result["items"] == 1
        assert fake.products["FLETE"]["manage_stock"] is False
        assert fake.products["FLETE"]["no_shipping_required"] is True


def test_publica_articulo_sin_paquete_reporta_error(app, monkeypatch) -> None:
    """Un artículo con inventario y sin paquete produce incidencia controlada."""
    connection = _connection(app, package_id=None)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        select_items(connection, ["ART01"])
        result = sync_catalog(connection)
        assert result["items"] == 0
        assert "paquete" in result["errors"][0]["error"]


def test_grupo_inactivo_no_se_publica(app, monkeypatch) -> None:
    """Un grupo inactivo se omite sin crear recursos remotos."""
    connection = _connection(app)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        save_item_properties(
            "ART01",
            [{"property_code": "color", "value_code": "rojo", "display_value": "Rojo"}],
        )
        save_catalog_group(
            "cacao",
            "inactivo",
            "Inactivo",
            ["color"],
            [{"item_code": "ART01"}],
            is_active=False,
        )
        select_items(connection, ["ART01"])
        result = sync_catalog(connection)
        assert result["groups"][0]["skipped"] == "inactive"
        assert not fake.calls


def test_grupo_supera_limite_de_ejes(app) -> None:
    """El adaptador rechaza grupos con más de cinco ejes antes de publicar."""
    from cacao_accounting.ecommerce_catalog import CatalogGroup

    connection = _connection(app)
    group = CatalogGroup(
        id="g",
        company="cacao",
        code="g",
        name="G",
        is_active=True,
        axes=tuple(f"eje{i}" for i in range(6)),
        members=(),
    )
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        with pytest.raises(ConnectorError, match="cinco ejes"):
            services._group_attributes(connection, FakeEverShop(), group)


def test_unpublish_inexistente_y_deseleccion(app, monkeypatch) -> None:
    """Despublicar exige mapeo y deseleccionar conserva el historial."""
    connection = _connection(app)
    fake = FakeEverShop()
    monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        with pytest.raises(ConnectorError, match="mapeado"):
            services.unpublish_item(connection, "NO-EXISTE")
        select_items(connection, ["ART01"])
        select_items(connection, ["ART01"])
        select_items(connection, [])
        mapping = database.session.execute(select(EcommerceProductMap)).scalar_one()
        assert mapping.is_published is False
        assert mapping.sync_status == "unpublished"


def test_errores_de_importacion_de_pedido(app) -> None:
    """Los pedidos incompletos o incompatibles se rechazan con códigos estables."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        with pytest.raises(ConnectorError, match="identificador"):
            import_order(connection, "", client=FakeOrderClient(_order_payload()))
        with pytest.raises(ConnectorError, match="no existe"):
            import_order(connection, "x", client=FakeOrderClient(None))
        with pytest.raises(ConnectorError, match="moneda"):
            import_order(connection, "x", client=FakeOrderClient(_order_payload(currency="USD")))
        with pytest.raises(ConnectorError, match="líneas"):
            import_order(connection, "x", client=FakeOrderClient(_order_payload(items=[])))
        with pytest.raises(ConnectorError, match="sin SKU"):
            import_order(
                connection,
                "x",
                client=FakeOrderClient(_order_payload(items=[{"productSku": ""}])),
            )
        with pytest.raises(ConnectorError, match="mayor a cero"):
            import_order(
                connection,
                "x",
                client=FakeOrderClient(
                    _order_payload(
                        items=[
                            {
                                "productSku": "ART01",
                                "qty": 0,
                                "productPrice": {"value": 100},
                            }
                        ]
                    )
                ),
            )
        with pytest.raises(ConnectorError, match="descuento"):
            import_order(
                connection,
                "x",
                client=FakeOrderClient(
                    _order_payload(
                        items=[
                            {
                                "productSku": "ART01",
                                "qty": 1,
                                "productPrice": {"value": 100},
                                "discountAmount": {"value": 999},
                            }
                        ]
                    )
                ),
            )
        connection.shipping_item_code = None
        database.session.commit()
        with pytest.raises(ConnectorError, match="flete"):
            import_order(
                connection,
                "x",
                client=FakeOrderClient(_order_payload(shippingFeeExclTax={"value": 50})),
            )
        connection.default_customer_id = None
        database.session.commit()
        with pytest.raises(ConnectorError, match="cliente"):
            import_order(connection, "x", client=FakeOrderClient(_order_payload()))
        with pytest.raises(ConnectorError, match="fecha"):
            import_order(
                connection,
                "x",
                client=FakeOrderClient(_order_payload(placedAt=None, createdAt=None)),
            )
        connection.import_orders = False
        database.session.commit()
        with pytest.raises(ConnectorError, match="deshabilitada"):
            import_order(connection, "x", client=FakeOrderClient(_order_payload()))


def test_errores_de_conversion_y_webhook(app) -> None:
    """Los conversores y validaciones de webhook fallan de forma controlada."""
    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        with pytest.raises(ConnectorError, match="importe"):
            services._decimal_from("no-numero")
        assert services._date_from("") is None
        assert services._date_from("no-fecha") is None
        assert services._to_datetime("") is None
        assert services._to_datetime("no-fecha") is None
        secret = decrypt_secret(connection.webhook_secret_encrypted)
        timestamp = int(datetime.now(tz=UTC).timestamp())
        with pytest.raises(ConnectorError, match="tamaño"):
            receive_webhook(
                connection,
                b"x" * (services.MAX_WEBHOOK_BYTES + 1),
                signature=None,
                delivery_id="d",
                topic="t",
            )
        invalid = b"{"
        invalid_signature = hmac.new(secret.encode(), f"{timestamp}.".encode() + invalid, hashlib.sha256).hexdigest()
        with pytest.raises(ConnectorError, match="JSON"):
            receive_webhook(
                connection,
                invalid,
                signature=f"t={timestamp},v1={invalid_signature}",
                delivery_id="d",
                topic="t",
            )
        empty = b"{}"
        empty_signature = hmac.new(secret.encode(), f"{timestamp}.".encode() + empty, hashlib.sha256).hexdigest()
        with pytest.raises(ConnectorError, match="entrega"):
            receive_webhook(
                connection,
                empty,
                signature=f"t={timestamp},v1={empty_signature}",
                delivery_id=None,
                topic="t",
            )


def test_procesa_eventos_omitidos_y_fallidos(app, monkeypatch) -> None:
    """Los eventos fuera de alcance se omiten y los inválidos quedan fallidos."""
    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        skipped = EcommerceWebhookEvent(
            connection_id=connection.id,
            delivery_id="skip-1",
            topic="customer_created",
            payload='{"id":"skip-1"}',
            status="received",
            received_at=datetime.now(tz=UTC),
        )
        failed = EcommerceWebhookEvent(
            connection_id=connection.id,
            delivery_id="fail-1",
            topic="order_placed",
            payload='{"id":"fail-1","data":{}}',
            status="received",
            received_at=datetime.now(tz=UTC),
        )
        database.session.add_all([skipped, failed])
        database.session.commit()
        result = services.process_pending_events(connection)
        assert result["skipped"] == 1
        assert result["failed"] == 1
        assert database.session.get(EcommerceWebhookEvent, failed.id).status == "failed"


def test_actualiza_estado_de_pedido_mapeado(app, monkeypatch) -> None:
    """El estado vigente remoto prevalece sobre eventos fuera de orden."""
    connection = _connection(app)
    _map_item(app, connection, "ART01")
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        from cacao_accounting_modulo_evershop.models import EcommerceOrderMap

        database.session.add(
            EcommerceOrderMap(
                connection_id=connection.id,
                external_order_id="order-uuid-1",
                sales_order_id=None,
                external_status="processing",
                sync_status="pending",
            )
        )
        database.session.commit()
        event = EcommerceWebhookEvent(
            connection_id=connection.id,
            delivery_id="status-1",
            topic="order_status_updated",
            payload=json.dumps(
                {
                    "id": "status-1",
                    "data": {
                        "uuid": "order-uuid-1",
                        "status": {"code": "completed"},
                        "updatedAt": "2026-05-16T10:00:00Z",
                    },
                }
            ),
            status="received",
            received_at=datetime.now(tz=UTC),
        )
        database.session.add(event)
        database.session.commit()

        class RemoteOrder:
            def get_order(self, _order_id):
                return {
                    "status": {"code": "processing"},
                    "updatedAt": "2026-05-17T10:00:00Z",
                }

        monkeypatch.setattr(services, "connection_client", lambda _connection: RemoteOrder())
        services.process_webhook_event(connection, event)
        mapping = database.session.execute(select(EcommerceOrderMap)).scalar_one()
        assert mapping.external_status == "processing"
        assert event.status == "processed"


def test_trabajos_desconocidos_y_fallidos(app, monkeypatch) -> None:
    """Un trabajo desconocido se marca fallido y reintentable."""
    connection = _connection(app)
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        services.enqueue_sync_job(connection, "desconocido")
        result = services.process_pending_jobs(connection)
        assert result["failed"] == 1
        job = database.session.execute(select(services.EcommerceSyncJob)).scalar_one()
        assert job.status == "failed"


def test_disponibilidad_usa_reserva_core_sin_descontarla_dos_veces(app, monkeypatch) -> None:
    """La disponibilidad remota refleja la reserva del pedido importado."""
    connection = _connection(app, inventory_sync_enabled=True)
    _map_item(app, connection, "ART01")
    fake_order = FakeOrderClient(_order_payload())
    with app.app_context():
        connection = database.session.get(type(connection), connection.id)
        mapping = import_order(connection, "order-uuid-stock", client=fake_order)
        fake = FakeEverShop()
        fake.products["ART01"] = {"uuid": "remote-ART01", "sku": "ART01"}
        monkeypatch.setattr(services, "connection_client", lambda _connection: fake)
        select_items(connection, ["ART01"])
        sync_catalog(connection)
        assert fake.products["ART01"]["qty"] == 8
        order = database.session.get(SalesOrder, mapping.sales_order_id)
        assert order.stock_reservation_status == "reserved"
        order.docstatus = 1
        database.session.commit()
        sync_catalog(connection)
        assert fake.products["ART01"]["qty"] == 8
