# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Conector Cloud-only entre Cacao Accounting y EverShop.

El paquete se descubre como ``cacao_accounting_modulo_evershop`` y expone un
blueprint administrativo. En modo Desktop todas sus rutas responden 404 y el
menú no aparece. La integración usa únicamente interfaces HTTP de EverShop y
los servicios públicos del core.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from flask import abort, current_app
from flask_babel import lazy_gettext as _l
from markupsafe import Markup

from .routes import evershop as blueprint

nombre = _l("EverShop")
icon = Markup('<i class="bi bi-shop-window"></i>')
url = "evershop.index"
__all__ = ["blueprint", "nombre", "icon", "url"]


def __getattr__(name: str) -> Any:
    """Oculta el módulo del menú en Desktop sin romper el arranque del core."""
    if name == "nombre_modulo":
        from cacao_accounting.runtime_mode import is_cloud_mode

        return "evershop" if is_cloud_mode() else None
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@blueprint.record_once
def _register_plugin_services(state: Any) -> None:
    """Integra exención CSRF y traducciones cuando Flask registra el blueprint.

    ``record_once`` se ejecuta también si el paquete fue importado antes de
    crear la aplicación, por lo que la exención del webhook no depende del orden
    de importación de los tests o del servidor.
    """
    app = state.app
    try:
        from cacao_accounting.plugin_support import eximir_csrf

        with app.app_context():
            eximir_csrf(blueprint)
    except Exception:  # pragma: no cover - apps de prueba sin CSRF inicializado
        current_app.logger.debug("El conector EverShop no pudo eximir CSRF.", exc_info=True)
    try:
        from flask_babel import get_babel

        translations = str(Path(__file__).parent / "translations")
        configuration = get_babel(app)
        if translations not in configuration.translation_directories:
            configuration.translation_directories.append(translations)
    except Exception:  # pragma: no cover - Babel ausente en apps mínimas
        current_app.logger.debug("El conector EverShop no pudo registrar traducciones.", exc_info=True)


@blueprint.before_request
def _cloud_only_guard() -> None:
    """Oculta todas las rutas del conector fuera de modo Cloud."""
    from cacao_accounting.runtime_mode import is_desktop_mode

    if is_desktop_mode():
        abort(404)
    if not current_app.config.get("EVERSHOP_SCHEMA_READY"):
        from .models import ensure_evershop_schema

        ensure_evershop_schema()
        current_app.config["EVERSHOP_SCHEMA_READY"] = True
