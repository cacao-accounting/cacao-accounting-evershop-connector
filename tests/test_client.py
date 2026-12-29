# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Pruebas del cliente HTTP y de la validación de webhooks."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta

import pytest

from cacao_accounting_modulo_evershop.client import (
    EverShopClient,
    EverShopError,
    normalize_evershop_uuid,
    validate_store_url,
    verify_webhook_signature,
)


class FakeResponse:
    """Respuesta HTTP mínima para el opener de pruebas."""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self, _limit: int = -1) -> bytes:
        return self.payload

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class FakeOpener:
    """Opener que registra peticiones y responde JSON secuencialmente."""

    def __init__(self, responses: list[bytes]) -> None:
        self.responses = list(responses)
        self.requests: list[object] = []

    def open(self, request: object, timeout: int) -> FakeResponse:
        self.requests.append(request)
        return FakeResponse(self.responses.pop(0))


def test_valida_url_https_publica_y_rechaza_destinos_internos() -> None:
    """La URL de tienda exige HTTPS y excluye destinos internos."""
    assert (
        validate_store_url("https://shop.example.test/", resolver=lambda _: ["93.184.216.34"]) == "https://shop.example.test"
    )
    with pytest.raises(EverShopError, match="HTTPS"):
        validate_store_url("http://shop.example.test", resolver=lambda _: ["93.184.216.34"])
    with pytest.raises(EverShopError, match="credenciales"):
        validate_store_url("https://user:pass@shop.example.test", resolver=lambda _: ["93.184.216.34"])
    with pytest.raises(EverShopError, match="pública"):
        validate_store_url("https://shop.example.test", resolver=lambda _: ["127.0.0.1"])


def test_login_guarda_tokens_y_consulta_graphql() -> None:
    """El login persiste tokens mediante el sink y autoriza GraphQL."""
    opener = FakeOpener(
        [
            b'{"data":{"accessToken":"access-1","refreshToken":"refresh-1"}}',
            b'{"data":{"products":{"total":0,"items":[]}}}',
        ]
    )
    saved: list[tuple[str, str | None]] = []
    client = EverShopClient(
        "https://shop.example.test",
        "admin@example.test",
        "secret",
        opener=opener,
        resolver=lambda _: ["93.184.216.34"],
        token_sink=lambda access, refresh, _expires: saved.append((access, refresh)),
    )
    data = client.graphql("{ products { total } }")
    assert data["products"]["total"] == 0
    assert saved == [("access-1", "refresh-1")]
    assert opener.requests[1].get_header("Authorization") == "Bearer access-1"


def test_firma_webhook_valida_y_rechaza_replay() -> None:
    """La firma HMAC y la ventana temporal se validan con el cuerpo original."""
    secret = "webhook-secret"
    body = b'{"id":"delivery-1","topic":"order_placed"}'
    now = datetime.now(tz=UTC)
    timestamp = int(now.timestamp())
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    verify_webhook_signature(secret, body, f"t={timestamp},v1={digest}", now=now)
    with pytest.raises(EverShopError, match="no coincide"):
        verify_webhook_signature(secret, body, f"t={timestamp},v1={'0' * 64}", now=now)
    stale = int((now - timedelta(minutes=10)).timestamp())
    stale_digest = hmac.new(secret.encode(), f"{stale}.".encode() + body, hashlib.sha256).hexdigest()
    with pytest.raises(EverShopError, match="tolerancia"):
        verify_webhook_signature(secret, body, f"t={stale},v1={stale_digest}", now=now)


class RaisingOpener:
    """Opener que simula un error HTTP con cuerpo JSON."""

    def __init__(self, code: int, body: bytes) -> None:
        self.code = code
        self.body = body

    def open(self, request: object, timeout: int):
        import io
        from urllib.error import HTTPError

        raise HTTPError(request.full_url, self.code, "error", {}, io.BytesIO(self.body))


def _client(responses: list[bytes] | None = None, *, opener=None, access: str | None = None):
    """Crea un cliente con un opener controlado."""
    saved: list[tuple[str, str | None]] = []
    client = EverShopClient(
        "https://shop.example.test",
        "admin@example.test",
        "secret",
        access_token=access,
        opener=opener or FakeOpener(responses or []),
        resolver=lambda _: ["93.184.216.34"],
        token_sink=lambda access_token, refresh, _expires: saved.append((access_token, refresh)),
    )
    return client, saved


def test_refresh_conserva_refresh_no_rotativo() -> None:
    """El refresh solo reemplaza el access token."""
    client, saved = _client([b'{"data":{"accessToken":"access-2"}}'])
    client.refresh_token = "refresh-1"
    client.refresh_session()
    assert client.access_token == "access-2"
    assert client.refresh_token == "refresh-1"
    assert saved == [("access-2", "refresh-1")]


def test_error_http_5xx_es_reintentable() -> None:
    """Un 5xx de EverShop se marca como temporal."""
    client, _ = _client(opener=RaisingOpener(503, b'{"error":{"message":"down"}}'), access="token")
    with pytest.raises(EverShopError) as exc:
        client.request("GET", "/products")
    assert exc.value.code == "http_503"
    assert exc.value.retryable is True


def test_error_graphql_se_propaga() -> None:
    """Un error GraphQL no se confunde con una respuesta vacía."""
    client, _ = _client([b'{"errors":[{"message":"bad query"}]}'], access="token")
    with pytest.raises(EverShopError, match="bad query"):
        client.graphql("{ bad }")


def test_consultas_de_producto_atributo_y_pedidos() -> None:
    """Las consultas usan los filtros y campos reales de EverShop."""
    product = b'{"data":{"products":{"items":[{"uuid":"p-1","sku":"ART01"}]}}}'
    attribute = b'{"data":{"attributes":{"items":[{"uuid":"a-1","attributeCode":"color"}]}}}'
    orders = b'{"data":{"orders":{"items":[{"uuid":"o-1"}]}}}'
    client, _ = _client([product, attribute, orders], access="token")
    assert client.find_product_by_sku("ART01")["uuid"] == "p-1"
    assert client.find_attribute_by_code("color")["uuid"] == "a-1"
    assert client.list_orders()[0]["uuid"] == "o-1"


def test_normaliza_uuid_compacto_en_rutas_de_pedidos() -> None:
    """Las rutas de EverShop reciben UUID canónico aunque el webhook sea compacto."""
    opener = FakeOpener([b'{"data":{}}'])
    client = EverShopClient(
        "https://shop.example.test",
        "admin@example.test",
        "secret",
        access_token="token",
        opener=opener,
        resolver=lambda _: ["93.184.216.34"],
    )
    compact = "0123456789abcdef0123456789abcdef"
    canonical = "01234567-89ab-cdef-0123-456789abcdef"

    assert normalize_evershop_uuid(compact) == canonical
    assert normalize_evershop_uuid("order-1") == "order-1"
    client.cancel_order(compact, "test")
    assert opener.requests[0].full_url.endswith(f"/api/orders/{canonical}/cancel")


@pytest.mark.parametrize("target", ["https://other.example/catalog", "https://shop.example:8443/catalog"])
def test_redirect_preserves_store_origin(target: str) -> None:
    """Las peticiones autenticadas permanecen en el origen configurado."""
    from urllib.request import Request

    from cacao_accounting_modulo_evershop.client import _SafeRedirectHandler

    handler = _SafeRedirectHandler(lambda _host: ["93.184.216.34"])
    req = Request("https://shop.example/api/products", headers={"Authorization": "Bearer test"})
    with pytest.raises(EverShopError) as exc:
        handler.redirect_request(req, None, 302, "Found", {}, target)
    assert exc.value.code == "redirect_not_allowed"
    assert not exc.value.retryable
    follow = handler.redirect_request(req, None, 302, "Found", {}, "https://shop.example/catalog")
    assert follow.full_url == "https://shop.example/catalog"
