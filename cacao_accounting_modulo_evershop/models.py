# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Modelos propiedad del conector EverShop.

Las tablas usan el prefijo ``evershop_`` y viven en el mismo metadata de
SQLAlchemy del core. ``ensure_evershop_schema()`` crea las tablas faltantes del
plugin al primer acceso Cloud. El plugin solo escribe en estas tablas; nunca
escribe directamente en tablas de negocio, ledgers o documentos del core.

Todas las credenciales se guardan cifradas. Los campos ``*_encrypted`` nunca
deben exponerse en respuestas, plantillas o logs.
"""

from __future__ import annotations

from sqlalchemy import UniqueConstraint, inspect

from cacao_accounting.database import BaseTabla, database


class EcommerceConnection(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Conexión de una compañía con una tienda EverShop."""

    __tablename__ = "evershop_connection"
    __table_args__ = (UniqueConstraint("company", "store_url", name="uq_evershop_connection_store"),)
    company = database.Column(
        database.String(10),
        database.ForeignKey("entity.code", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    store_url = database.Column(database.String(255), nullable=False)
    api_email_encrypted = database.Column(database.Text(), nullable=False)
    api_password_encrypted = database.Column(database.Text(), nullable=False)
    access_token_encrypted = database.Column(database.Text(), nullable=True)
    refresh_token_encrypted = database.Column(database.Text(), nullable=True)
    token_expires_at = database.Column(database.DateTime(timezone=True), nullable=True)
    webhook_secret_encrypted = database.Column(database.Text(), nullable=True)
    price_list_id = database.Column(
        database.String(26),
        database.ForeignKey("price_list.id", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    warehouse = database.Column(
        database.String(20),
        database.ForeignKey("warehouse.code", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    currency = database.Column(
        database.String(10),
        database.ForeignKey("currency.code", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
    )
    default_customer_id = database.Column(
        database.String(26),
        database.ForeignKey("party.id", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=True,
        index=True,
    )
    attribute_group_id = database.Column(database.Integer(), nullable=False)
    package_id = database.Column(database.Integer(), nullable=True)
    shipping_item_code = database.Column(
        database.String(50),
        database.ForeignKey("item.code", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=True,
        index=True,
    )
    visibility = database.Column(database.String(10), default="1", nullable=False)
    import_orders = database.Column(database.Boolean(), default=True, nullable=False)
    inventory_sync_enabled = database.Column(database.Boolean(), default=False, nullable=False)
    is_active = database.Column(database.Boolean(), default=False, nullable=False, index=True)
    last_sync_at = database.Column(database.DateTime(timezone=True), nullable=True)
    last_order_sync_at = database.Column(database.DateTime(timezone=True), nullable=True)


class EcommerceProductMap(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Mapeo idempotente entre un SKU de Cacao y un producto de EverShop."""

    __tablename__ = "evershop_product_map"
    __table_args__ = (
        UniqueConstraint("connection_id", "item_code", name="uq_evershop_product_item"),
        UniqueConstraint("connection_id", "external_product_id", name="uq_evershop_product_external"),
    )
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    item_code = database.Column(
        database.String(50),
        database.ForeignKey("item.code", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    external_product_id = database.Column(database.String(64), nullable=True, index=True)
    is_published = database.Column(database.Boolean(), default=False, nullable=False)
    sync_status = database.Column(database.String(20), default="pending", nullable=False, index=True)
    last_synced_at = database.Column(database.DateTime(timezone=True), nullable=True)
    last_error = database.Column(database.Text(), nullable=True)


class EcommerceGroupMap(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Mapeo entre un grupo de variantes de Cacao y su grupo remoto."""

    __tablename__ = "evershop_group_map"
    __table_args__ = (
        UniqueConstraint("connection_id", "group_id", name="uq_evershop_group_core"),
        UniqueConstraint("connection_id", "external_variant_group_id", name="uq_evershop_group_external"),
    )
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    group_id = database.Column(
        database.String(26),
        database.ForeignKey("ecommerce_product_group.id", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    external_variant_group_id = database.Column(database.String(64), nullable=False, index=True)
    external_attribute_group_id = database.Column(database.String(64), nullable=True)
    sync_status = database.Column(database.String(20), default="pending", nullable=False, index=True)
    last_synced_at = database.Column(database.DateTime(timezone=True), nullable=True)
    last_error = database.Column(database.Text(), nullable=True)


class EcommerceAttributeMap(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Mapeo de un código de propiedad de Cacao a un atributo de EverShop."""

    __tablename__ = "evershop_attribute_map"
    __table_args__ = (UniqueConstraint("connection_id", "property_code", name="uq_evershop_attribute_property"),)
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    property_code = database.Column(database.String(50), nullable=False)
    external_attribute_id = database.Column(database.String(64), nullable=False, index=True)
    external_attribute_name = database.Column(database.String(150), nullable=True)


class EcommerceOptionMap(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Mapeo de un valor de propiedad de Cacao a una opción de EverShop."""

    __tablename__ = "evershop_option_map"
    __table_args__ = (UniqueConstraint("connection_id", "attribute_map_id", "value_code", name="uq_evershop_option_value"),)
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    attribute_map_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_attribute_map.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    value_code = database.Column(database.String(50), nullable=False)
    external_option_id = database.Column(database.String(64), nullable=False, index=True)


class EcommerceOrderMap(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Mapeo idempotente entre un pedido externo y una orden de venta."""

    __tablename__ = "evershop_order_map"
    __table_args__ = (UniqueConstraint("connection_id", "external_order_id", name="uq_evershop_order_external"),)
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    external_order_id = database.Column(database.String(64), nullable=False, index=True)
    sales_order_id = database.Column(
        database.String(26),
        database.ForeignKey("sales_order.id", ondelete="RESTRICT", onupdate="CASCADE"),
        nullable=True,
        index=True,
    )
    external_status = database.Column(database.String(50), nullable=True)
    external_updated_at = database.Column(database.DateTime(timezone=True), nullable=True)
    sync_status = database.Column(database.String(20), default="pending", nullable=False, index=True)
    last_synced_at = database.Column(database.DateTime(timezone=True), nullable=True)
    last_error = database.Column(database.Text(), nullable=True)


class EcommerceOrderCompensation(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Seguimiento durable de cancelaciones/reembolsos por rechazo local."""

    __tablename__ = "evershop_order_compensation"
    __table_args__ = (UniqueConstraint("connection_id", "external_order_id", name="uq_evershop_compensation_order"),)
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    external_order_id = database.Column(database.String(64), nullable=False, index=True)
    status = database.Column(database.String(24), default="pending", nullable=False, index=True)
    attempts = database.Column(database.Integer(), default=0, nullable=False)
    available_at = database.Column(database.DateTime(timezone=True), nullable=True)
    payment_method = database.Column(database.String(100), nullable=True)
    payment_status = database.Column(database.String(100), nullable=True)
    last_error = database.Column(database.Text(), nullable=True)
    completed_at = database.Column(database.DateTime(timezone=True), nullable=True)


class EcommerceWebhookEvent(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Evento de webhook persistido antes de confirmar su recepción."""

    __tablename__ = "evershop_webhook_event"
    __table_args__ = (UniqueConstraint("connection_id", "delivery_id", name="uq_evershop_webhook_delivery"),)
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    delivery_id = database.Column(database.String(100), nullable=False, index=True)
    topic = database.Column(database.String(100), nullable=False, index=True)
    payload = database.Column(database.Text(), nullable=False)
    status = database.Column(database.String(20), default="received", nullable=False, index=True)
    attempts = database.Column(database.Integer(), default=0, nullable=False)
    last_error = database.Column(database.Text(), nullable=True)
    received_at = database.Column(database.DateTime(timezone=True), nullable=True)
    processed_at = database.Column(database.DateTime(timezone=True), nullable=True)


class EcommerceSyncJob(database.Model, BaseTabla):  # type: ignore[name-defined]
    """Trabajo persistente de sincronización, reintento o reconciliación."""

    __tablename__ = "evershop_sync_job"
    __table_args__ = (database.Index("ix_evershop_sync_job_status_due", "status", "available_at"),)
    connection_id = database.Column(
        database.String(26),
        database.ForeignKey("evershop_connection.id", ondelete="CASCADE", onupdate="CASCADE"),
        nullable=False,
        index=True,
    )
    operation = database.Column(database.String(50), nullable=False, index=True)
    payload = database.Column(database.Text(), nullable=True)
    status = database.Column(database.String(20), default="pending", nullable=False, index=True)
    attempts = database.Column(database.Integer(), default=0, nullable=False)
    available_at = database.Column(database.DateTime(timezone=True), nullable=True)
    last_error = database.Column(database.Text(), nullable=True)


EVERSHOP_SCHEMA_TABLES = (
    EcommerceConnection.__table__,
    EcommerceProductMap.__table__,
    EcommerceGroupMap.__table__,
    EcommerceAttributeMap.__table__,
    EcommerceOptionMap.__table__,
    EcommerceOrderMap.__table__,
    EcommerceOrderCompensation.__table__,
    EcommerceWebhookEvent.__table__,
    EcommerceSyncJob.__table__,
)


def ensure_evershop_schema() -> None:
    """Create missing EverShop-owned tables without changing existing tables."""
    engine = database.engine
    inspector = inspect(engine)
    missing = [table for table in EVERSHOP_SCHEMA_TABLES if not inspector.has_table(table.name)]
    if missing:
        database.metadata.create_all(bind=engine, tables=missing, checkfirst=True)
