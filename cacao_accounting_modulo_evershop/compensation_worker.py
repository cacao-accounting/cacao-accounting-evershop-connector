# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Ejecución oneshot de compensaciones EverShop pendientes."""

from __future__ import annotations

import sys
from typing import Any

from sqlalchemy import select

from cacao_accounting import create_app
from cacao_accounting.config import configuracion
from cacao_accounting.database import database

from .models import EcommerceConnection
from .services import process_pending_compensations


def _application() -> Any:
    """Abre el mismo contexto Cloud y directorio de archivos que el servicio."""
    settings = dict(configuracion)
    settings["UPLOAD_FOLDER"] = "/var/lib/cacao-app/uploads"
    return create_app(ajustes=settings)


def run(app: Any) -> int:
    """Procesa lotes recuperables para cada conexión activa."""
    failures = 0
    with app.app_context():
        connections = list(
            database.session.execute(
                select(EcommerceConnection)
                .where(EcommerceConnection.is_active.is_(True))
                .order_by(EcommerceConnection.company, EcommerceConnection.store_url)
            ).scalars()
        )
        if not connections:
            print("EverShop compensations: no hay conexiones activas.")
            return 0

        for connection in connections:
            try:
                summary = process_pending_compensations(connection)
                print(
                    f"EverShop compensations: company={connection.company} store={connection.store_url} "
                    f"completed={summary['completed']} retry={summary['retry']} "
                    f"manual_review={summary['manual_review']}"
                )
            except Exception as exc:  # noqa: BLE001 - systemd registra fallos operativos
                failures += 1
                app.logger.exception(
                    "Falló el procesamiento de compensaciones EverShop para la compañía %s",
                    connection.company,
                )
                print(f"EverShop compensations: company={connection.company} failed={exc}", file=sys.stderr)
                database.session.rollback()
    return failures


def main() -> None:
    """Punto de entrada para systemd."""
    if run(_application()):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
