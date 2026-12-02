# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Cifrado reversible de credenciales del conector EverShop.

La clave se toma de ``CACAO_EVERSHOP_SECRET_KEY`` o de la configuración
``EVERSHOP_SECRET_KEY``. Si no existe, se deriva de ``SECRET_KEY`` con SHA-256
y separación de dominio. La base de datos solo almacena el texto cifrado; la
clave nunca se persiste ni se registra en logs.
"""

from __future__ import annotations

import base64
import hashlib
from os import environ

from cryptography.fernet import Fernet, InvalidToken
from flask import current_app
from flask_babel import gettext as _

SECRET_KEY_ENV = "CACAO_EVERSHOP_SECRET_KEY"
_DERIVATION_PREFIX = b"cacao-accounting-evershop-credentials-v1:"


class CredentialError(RuntimeError):
    """No se pudo cifrar, descifrar o configurar la clave de credenciales."""


def _fernet_key() -> bytes:
    """Resuelve la clave Fernet desde el entorno o desde el secreto de la app."""
    configured = str(current_app.config.get("EVERSHOP_SECRET_KEY") or environ.get(SECRET_KEY_ENV) or "").strip()
    if configured:
        try:
            raw = configured.encode("utf-8")
            Fernet(raw)
            return raw
        except (ValueError, TypeError) as exc:
            raise CredentialError(_("La clave de credenciales EverShop no es una clave Fernet válida.")) from exc
    app_secret = str(current_app.config.get("SECRET_KEY") or "").strip()
    if not app_secret:
        raise CredentialError(_("La aplicación no tiene SECRET_KEY para derivar credenciales EverShop."))
    digest = hashlib.sha256(_DERIVATION_PREFIX + app_secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def encrypt_secret(value: str) -> str:
    """Cifra un secreto de conexión para almacenarlo en la base de datos."""
    if value is None or not str(value):
        raise CredentialError(_("El secreto a cifrar es obligatorio."))
    return Fernet(_fernet_key()).encrypt(str(value).encode("utf-8")).decode("ascii")


def decrypt_secret(value: str | None) -> str:
    """Descifra un secreto almacenado; falla de forma controlada si fue alterado."""
    if not value:
        raise CredentialError(_("El secreto cifrado está vacío."))
    try:
        return Fernet(_fernet_key()).decrypt(str(value).encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError) as exc:
        raise CredentialError(_("No se pudo descifrar el secreto de la conexión EverShop.")) from exc


def generate_webhook_secret() -> str:
    """Genera un secreto aleatorio para firmar webhooks de una conexión."""
    return Fernet.generate_key().decode("ascii")
