# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Pruebas del almacenamiento cifrado de credenciales."""

from __future__ import annotations

import pytest

from cacao_accounting_modulo_evershop.crypto import (
    CredentialError,
    decrypt_secret,
    encrypt_secret,
    generate_webhook_secret,
)


def test_cifra_y_descifra_secretos(app) -> None:
    """Un secreto se recupera intacto y el texto cifrado no lo expone."""
    with app.app_context():
        encrypted = encrypt_secret("clave-super-secreta")
        assert "clave-super-secreta" not in encrypted
        assert decrypt_secret(encrypted) == "clave-super-secreta"


def test_rechaza_texto_cifrado_alterado(app) -> None:
    """Un texto cifrado alterado falla de forma controlada."""
    with app.app_context():
        encrypted = encrypt_secret("clave")
        with pytest.raises(CredentialError, match="descifrar"):
            decrypt_secret(encrypted[:-3] + "abc")


def test_genera_secreto_de_webhook_distinto(app) -> None:
    """Cada conexión recibe un secreto de webhook independiente."""
    with app.app_context():
        assert generate_webhook_secret() != generate_webhook_secret()


def test_rechaza_clave_fernet_invalida(app) -> None:
    """Una clave configurada con formato inválido no se usa silenciosamente."""
    with app.app_context():
        app.config["EVERSHOP_SECRET_KEY"] = "no-es-fernet"
        with pytest.raises(CredentialError, match="Fernet"):
            encrypt_secret("x")


def test_rechaza_app_sin_secret_key(app) -> None:
    """Sin secreto de aplicación ni clave externa no se puede cifrar."""
    with app.app_context():
        app.config["EVERSHOP_SECRET_KEY"] = ""
        app.config["SECRET_KEY"] = ""
        with pytest.raises(CredentialError, match="SECRET_KEY"):
            encrypt_secret("x")
