# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Fixtures mínimas para probar el conector contra una app Cacao aislada."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.pool import StaticPool

from cacao_accounting import create_app
from cacao_accounting.database import (
    AccountingPeriod,
    CompanyParty,
    Currency,
    Entity,
    FiscalYear,
    Item,
    ItemPrice,
    Modules,
    Party,
    PriceList,
    StockBin,
    UOM,
    User,
    UserCompanyAccess,
    Warehouse,
    database,
)
from cacao_accounting.document_identifiers import ensure_default_naming_series_for_company
import cacao_accounting_modulo_evershop  # noqa: F401  (registra el plugin y sus tablas)


@pytest.fixture(autouse=True)
def _resolver_publico(monkeypatch: pytest.MonkeyPatch) -> None:
    """Evita DNS real en pruebas de URL y validaciones de conexión."""
    monkeypatch.setattr(
        "cacao_accounting_modulo_evershop.client._default_resolver",
        lambda host: ["93.184.216.34"],
    )


@pytest.fixture()
def app() -> Any:
    """App SQLite en memoria con datos mínimos de ventas y administración."""
    application = create_app(
        {
            "SQLALCHEMY_DATABASE_URI": "sqlite://",
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "poolclass": StaticPool,
                "connect_args": {"check_same_thread": False},
            },
            "SQLALCHEMY_TRACK_MODIFICATIONS": False,
            "WTF_CSRF_ENABLED": False,
            "SESSION_COOKIE_SECURE": False,
            "TESTING": True,
            "SECRET_KEY": "test-evershop-secret-key",
        }
    )
    with application.app_context():
        database.create_all()
        _seed(application)
    yield application
    with application.app_context():
        database.session.remove()


def _seed(application: Any) -> None:
    """Crea compañía, usuario, artículos, precios y bodega del escenario."""
    suffix = uuid4().hex[:6]
    database.session.add_all(
        [
            Currency(code="NIO", name="Córdoba", decimals=2, active=True, default=True),
            Currency(code="USD", name="Dólar", decimals=2, active=True, default=False),
            Entity(
                code="cacao",
                name="Cacao Accounting",
                company_name="Cacao Accounting SA",
                tax_id="J0001",
                currency="NIO",
                enabled=True,
                status="default",
            ),
            UOM(code="UND", name="Unidad", is_active=True),
            Modules(module="admin", default=True, enabled=True),
            Modules(module="sales", default=False, enabled=True),
        ]
    )
    database.session.flush()
    fiscal_year = FiscalYear(
        id=f"FY{suffix}",
        entity="cacao",
        name=f"FY{suffix}",
        year_start_date=date(2026, 1, 1),
        year_end_date=date(2026, 12, 31),
        is_closed=False,
    )
    database.session.add(fiscal_year)
    database.session.flush()
    database.session.add(
        AccountingPeriod(
            id=f"PER{suffix}",
            entity="cacao",
            fiscal_year_id=fiscal_year.id,
            name=f"Periodo {suffix}",
            enabled=True,
            is_closed=False,
            start=date(2026, 1, 1),
            end=date(2026, 12, 31),
        )
    )
    database.session.add(Warehouse(code="BOD01", name="Bodega principal", company="cacao", is_active=True))
    for code, name, stock in (("ART01", "Artículo uno", True), ("ART02", "Artículo dos", True)):
        database.session.add(
            Item(
                code=code,
                name=name,
                item_type="goods",
                is_stock_item=stock,
                is_sale_item=True,
                is_purchase_item=True,
                is_active=True,
                default_uom="UND",
            )
        )
    database.session.add(
        Item(
            code="FLETE",
            name="Flete",
            item_type="service",
            is_stock_item=False,
            is_sale_item=True,
            is_purchase_item=False,
            is_active=True,
            default_uom="UND",
        )
    )
    customer = Party(code="CLI001", name="Cliente Principal SA", is_customer=True, is_active=True, tax_id="J0002")
    database.session.add(customer)
    database.session.flush()
    database.session.add(CompanyParty(company="cacao", party_id=customer.id, is_active=True))
    price_list = PriceList(
        name="Lista venta",
        company="cacao",
        currency="NIO",
        is_selling=True,
        is_buying=False,
        is_default=True,
        is_active=True,
    )
    database.session.add(price_list)
    database.session.flush()
    for code, price in (("ART01", "100"), ("ART02", "150"), ("FLETE", "50")):
        database.session.add(ItemPrice(item_code=code, price_list_id=price_list.id, uom="UND", price=Decimal(price)))
    database.session.add_all(
        [
            StockBin(
                company="cacao", item_code="ART01", warehouse="BOD01", actual_qty=Decimal("10"), reserved_qty=Decimal("0")
            ),
            StockBin(
                company="cacao", item_code="ART02", warehouse="BOD01", actual_qty=Decimal("10"), reserved_qty=Decimal("0")
            ),
        ]
    )
    admin = User(user="admin", name="Admin", password=b"test", classification="admin", active=True, company="cacao")
    database.session.add(admin)
    database.session.flush()
    database.session.add(UserCompanyAccess(user_id=admin.id, company_code="cacao"))
    database.session.commit()
    ensure_default_naming_series_for_company("cacao")
    database.session.commit()


@pytest.fixture()
def admin_client(app: Any) -> Any:
    """Cliente autenticado como administrador de la compañía cacao."""
    with app.app_context():
        admin = database.session.execute(select(User).filter_by(user="admin")).scalar_one()
        admin_id = str(admin.id)
    client = app.test_client()
    with client.session_transaction() as session:
        session["_user_id"] = admin_id
        session["_fresh"] = True
    return client
