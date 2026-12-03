# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Comando de una sola ejecución para sincronizar inventario desde systemd."""

from __future__ import annotations

import sys
from typing import Any

from sqlalchemy import select

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import database

from .models import EcommerceConnection
from .services import sync_inventory


def _application() -> Any:
    """Crea el contexto Cloud con la misma carpeta de archivos del servicio web."""
    settings = dict(configuracion)
    settings["UPLOAD_FOLDER"] = "/var/lib/cacao-app/uploads"
    return create_app(ajustes=settings)


def main() -> None:
    """Sincroniza la disponibilidad de cada conexión activa que la habilitó."""
    app = _application()
    failures = 0
    with app.app_context():
        connections = list(
            database.session.execute(
                select(EcommerceConnection)
                .where(
                    EcommerceConnection.is_active.is_(True),
                    EcommerceConnection.inventory_sync_enabled.is_(True),
                )
                .order_by(EcommerceConnection.company, EcommerceConnection.store_url)
            ).scalars()
        )
        if not connections:
            print("EverShop inventory sync: no hay conexiones activas con publicación habilitada.")
            return

        for connection in connections:
            try:
                summary = sync_inventory(connection)
                error_count = len(summary["errors"])
                failures += error_count
                print(
                    f"EverShop inventory sync: company={connection.company} "
                    f"store={connection.store_url} updated={summary['items']} errors={error_count}"
                )
                for error in summary["errors"]:
                    print(f"  SKU {error['item']}: {error['error']}", file=sys.stderr)
            except Exception as exc:  # noqa: BLE001 - systemd debe recibir un estado de fallo controlado
                failures += 1
                app.logger.exception(
                    "Falló la sincronización de inventario EverShop para la compañía %s",
                    connection.company,
                )
                print(f"EverShop inventory sync: company={connection.company} failed={exc}", file=sys.stderr)
                database.session.rollback()

    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
