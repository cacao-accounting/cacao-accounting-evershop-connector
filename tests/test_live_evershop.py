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
from cacao_accounting.database import Item, ItemPrice, PriceList, StockBin, database
from sqlalchemy import select

from cacao_accounting_modulo_evershop import services
from cacao_accounting_modulo_evershop.models import EcommerceOrderMap, EcommerceProductMap
from cacao_accounting_modulo_evershop.services import (
    import_order,
    save_connection,
    select_items,
    sync_catalog,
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
