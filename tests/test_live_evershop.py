# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Prueba de integración real contra una instancia EverShop HTTPS.

Se ejecuta solo cuando `EVERSHOP_LIVE_URL` está definido. No forma parte de la
suite unitaria por defecto.
"""

from __future__ import annotations

import os
import uuid
from decimal import Decimal

import pytest
from cacao_accounting.database import Item, ItemPrice, PriceList, SalesOrder, StockBin, database
from sqlalchemy import select

from cacao_accounting_modulo_evershop import services
from cacao_accounting_modulo_evershop.client import normalize_evershop_uuid
from cacao_accounting_modulo_evershop.models import (
    EcommerceOrderCompensation,
    EcommerceOrderMap,
    EcommerceProductMap,
)
from cacao_accounting_modulo_evershop.services import (
    import_order,
    save_connection,
    select_items,
    sync_catalog,
    unpublish_item,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("EVERSHOP_LIVE_URL"),
    reason="Requiere EVERSHOP_LIVE_URL y una instancia EverShop accesible",
)


def _seed_live_item(app, sku: str) -> None:
    """Agrega al escenario el SKU del pedido real creado en EverShop."""
    with app.app_context():
        listing = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        if database.session.execute(select(Item).filter_by(code=sku)).scalar_one_or_none() is None:
            database.session.add(
                Item(
                    code=sku,
                    name="Producto POC",
                    item_type="goods",
                    is_stock_item=True,
                    is_sale_item=True,
                    is_purchase_item=True,
                    is_active=True,
                    default_uom="UND",
                )
            )
            database.session.add(ItemPrice(item_code=sku, price_list_id=listing.id, uom="UND", price=Decimal(100)))
            database.session.add(
                StockBin(
                    company="cacao",
                    item_code=sku,
                    warehouse="BOD01",
                    actual_qty=Decimal(10),
                    reserved_qty=Decimal(0),
                )
            )
            database.session.commit()


def _seed_live_service_item(app, sku: str) -> None:
    """Crea un artículo sin envío para recorrer checkout guest por COD."""
    with app.app_context():
        listing = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        database.session.add(
            Item(
                code=sku,
                name="Producto POC sin envío",
                item_type="service",
                is_stock_item=False,
                is_sale_item=True,
                is_purchase_item=False,
                is_active=True,
                default_uom="UND",
            )
        )
        database.session.add(ItemPrice(item_code=sku, price_list_id=listing.id, uom="UND", price=Decimal(100)))
        database.session.commit()


def test_publica_catalogo_y_importa_pedido_si_se_indica(app) -> None:
    """Publica un SKU y, si se indica, importa un pedido real por HTTPS."""
    os.environ["SSL_CERT_FILE"] = os.environ.get("EVERSHOP_LIVE_CA", "/tmp/cacao-evershop-poc/tls/tls.crt")
    sku = f"POC-LIVE-{uuid.uuid4().hex[:12].upper()}"
    _seed_live_item(app, sku)
    order_id = os.environ.get("EVERSHOP_LIVE_ORDER_ID")
    with app.app_context():
        customer = database.session.execute(select(services.Party).filter_by(code="CLI001")).scalar_one()
        listing = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        connection = save_connection(
            company="cacao",
            store_url=os.environ["EVERSHOP_LIVE_URL"],
            email=os.environ["EVERSHOP_LIVE_EMAIL"],
            password=os.environ["EVERSHOP_LIVE_PASSWORD"],
            price_list_id=listing.id,
            warehouse="BOD01",
            currency="NIO",
            attribute_group_id=int(os.environ.get("EVERSHOP_ATTRIBUTE_GROUP_ID", "1")),
            package_id=int(os.environ.get("EVERSHOP_PACKAGE_ID", "1")),
            customer_id=customer.id,
            shipping_item_code="FLETE",
            inventory_sync_enabled=False,
            webhook_secret="live-webhook-secret",
            is_active=True,
        )
        assert services.test_connection(connection)["ok"] is True
        select_items(connection, [sku])
        summary = sync_catalog(connection)
        assert summary["items"] == 1, summary
        mapping = database.session.execute(select(EcommerceProductMap)).scalar_one()
        assert mapping.external_product_id
        remote = services.connection_client(connection).find_product_by_sku(sku)
        assert remote and remote["uuid"] == mapping.external_product_id
        if order_id:
            order_map = import_order(connection, order_id)
            assert order_map.sales_order_id
            assert database.session.execute(select(EcommerceOrderMap)).scalar_one().sync_status == "imported"


@pytest.mark.skipif(
    os.environ.get("EVERSHOP_LIVE_COMPENSATION") != "1",
    reason="Crea un pedido COD real; requiere COD habilitado en la tienda",
)
def test_checkout_real_y_compensa_pedido_cod_rechazado(app, monkeypatch) -> None:
    """Valida checkout, rechazo por stock y cancelación mediante EverShop real."""
    from cacao_accounting.inventario.service import InsufficientStockError

    os.environ["SSL_CERT_FILE"] = os.environ.get("EVERSHOP_LIVE_CA", "/tmp/cacao-evershop-poc/tls/tls.crt")
    sku = f"POC-COMP-{uuid.uuid4().hex[:12].upper()}"
    _seed_live_item(app, sku)
    with app.app_context():
        customer = database.session.execute(select(services.Party).filter_by(code="CLI001")).scalar_one()
        listing = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        connection = save_connection(
            company="cacao",
            store_url=os.environ["EVERSHOP_LIVE_URL"],
            email=os.environ["EVERSHOP_LIVE_EMAIL"],
            password=os.environ["EVERSHOP_LIVE_PASSWORD"],
            price_list_id=listing.id,
            warehouse="BOD01",
            currency="NIO",
            attribute_group_id=int(os.environ.get("EVERSHOP_ATTRIBUTE_GROUP_ID", "1")),
            package_id=int(os.environ.get("EVERSHOP_PACKAGE_ID", "1")),
            customer_id=customer.id,
            shipping_item_code="FLETE",
            inventory_sync_enabled=False,
            webhook_secret="live-compensation-webhook-secret",
            is_active=True,
        )
        api = services.connection_client(connection)
        assert services.test_connection(connection)["ok"] is True
        select_items(connection, [sku])
        sync_result = sync_catalog(connection)
        assert sync_result["items"] == 1 and not sync_result["errors"], sync_result
        product_map = database.session.execute(
            select(EcommerceProductMap).filter_by(connection_id=connection.id, item_code=sku)
        ).scalar_one()
        assert product_map.external_product_id
        remote_product = api.find_product_by_sku(sku)
        assert remote_product and remote_product["uuid"] == product_map.external_product_id
        assert remote_product["status"] == 1
        cart_response = api.request(
            "POST",
            "/carts",
            {
                "items": [{"sku": sku, "qty": 1}],
                "customer_full_name": "Cacao POC",
                "customer_email": "evershop-poc@example.test",
            },
            authenticated=False,
        )
        # EverShop returns compact UUIDs here, while routes validate canonical UUIDs.
        cart_id = normalize_evershop_uuid(str(cart_response["data"]["cartId"]))
        shipping_address = {
            "recipient": "Cacao POC",
            "given_name": "Cacao",
            "family_name": "POC",
            "address_line_1": "Prueba automatizada",
            "locality": "Managua",
            "country": "NI",
            "telephone": "+505 0000 0000",
        }
        api.request(
            "POST",
            f"/carts/{cart_id}/addresses",
            {"type": "shipping", "address": shipping_address},
            authenticated=False,
        )
        cart = api.request(
            "POST",
            "/graphql",
            {
                "query": "query($id:String!){cart(id:$id){uuid availablePaymentMethods{code name} "
                "availableShippingMethods{providerCode code name cost{value}}}}",
                "variables": {"id": cart_id},
            },
            authenticated=False,
        )
        assert cart.get("data", {}).get("cart"), cart
        cart_data = cart["data"]["cart"]
        payment_methods = cart_data.get("availablePaymentMethods") or []
        assert any(method.get("code") == "cod" for method in payment_methods), "Habilite COD en EverShop para esta prueba"
        shipping_methods = cart_data.get("availableShippingMethods") or []
        assert shipping_methods, "Configure un método de envío para esta prueba"
        shipping_method = shipping_methods[0]
        api.request(
            "POST",
            f"/carts/{cart_id}/shippingMethods",
            {"provider_code": shipping_method["providerCode"], "method_code": shipping_method["code"]},
            authenticated=False,
        )
        api.request(
            "POST",
            f"/carts/{cart_id}/paymentMethods",
            {"method_code": "cod", "method_name": "Cash on Delivery"},
            authenticated=False,
        )
        order_response = api.request(
            "POST",
            f"/carts/{cart_id}/checkout",
            {
                "cart_id": cart_id,
                "customer": {
                    "email": "evershop-poc@example.test",
                    "fullName": "Cacao POC",
                    "telephone": "+505 0000 0000",
                },
                "billingAddress": shipping_address,
            },
            authenticated=False,
        )
        order_id = normalize_evershop_uuid(str(order_response["data"]["uuid"]))

        def reject_for_stock(**_kwargs):
            raise InsufficientStockError(sku, "BOD01", Decimal("0"), Decimal("1"))

        monkeypatch.setattr(services, "create_sales_order_from_lines", reject_for_stock)
        mapping = import_order(connection, order_id, client=api)
        assert mapping.sync_status == "rejected_stock"
        assert database.session.execute(select(SalesOrder)).first() is None

        result = services.process_pending_compensations(connection, client=api)
        incident = database.session.execute(select(EcommerceOrderCompensation)).scalar_one()
        remote_order = api.get_order(order_id)
        remote_status = remote_order.get("status") or {}
        remote_payment = remote_order.get("paymentStatus") or {}

        assert result["completed"] == 1, result
        assert incident.status == "completed"
        assert remote_status.get("code") == "canceled"
        assert remote_payment.get("code") == "canceled"


@pytest.mark.skipif(
    os.environ.get("EVERSHOP_LIVE_INVENTORY") != "1",
    reason="Actualiza inventario de un producto real; requiere EVERSHOP_LIVE_INVENTORY=1",
)
def test_sincroniza_inventario_real_en_evershop(app) -> None:
    """Publica la disponibilidad actual de Cacao y confirma el cambio remoto."""
    os.environ["SSL_CERT_FILE"] = os.environ.get("EVERSHOP_LIVE_CA", "/tmp/cacao-evershop-poc/tls/tls.crt")
    sku = f"POC-STOCK-{uuid.uuid4().hex[:12].upper()}"
    _seed_live_item(app, sku)
    with app.app_context():
        customer = database.session.execute(select(services.Party).filter_by(code="CLI001")).scalar_one()
        listing = database.session.execute(select(PriceList).filter_by(is_default=True)).scalar_one()
        connection = save_connection(
            company="cacao",
            store_url=os.environ["EVERSHOP_LIVE_URL"],
            email=os.environ["EVERSHOP_LIVE_EMAIL"],
            password=os.environ["EVERSHOP_LIVE_PASSWORD"],
            price_list_id=listing.id,
            warehouse="BOD01",
            currency="NIO",
            attribute_group_id=int(os.environ.get("EVERSHOP_ATTRIBUTE_GROUP_ID", "1")),
            package_id=int(os.environ.get("EVERSHOP_PACKAGE_ID", "1")),
            customer_id=customer.id,
            inventory_sync_enabled=True,
            webhook_secret="live-inventory-webhook-secret",
            is_active=True,
        )
        api = services.connection_client(connection)
        try:
            select_items(connection, [sku])
            first = sync_catalog(connection)
            assert first["items"] == 1 and not first["errors"], first
            remote = api.find_product_by_sku(sku)
            assert remote and remote["inventory"]["qty"] == 10, remote

            stock = database.session.execute(
                select(StockBin).filter_by(company="cacao", item_code=sku, warehouse="BOD01")
            ).scalar_one()
            stock.reserved_qty = Decimal("3")
            database.session.commit()

            second = services.sync_inventory(connection, client=api)
            assert second["items"] == 1 and not second["errors"], second
            updated = api.find_product_by_sku(sku)
            assert updated and updated["inventory"]["qty"] == 7, updated
            assert updated["inventory"]["manageStock"] == 1
            assert updated["inventory"]["isInStock"] is True
        finally:
            unpublish_item(connection, sku)
