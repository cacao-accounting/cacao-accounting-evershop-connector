# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025 - 2026 William José Moreno Reyes

"""Cliente HTTP mínimo para la API nativa de EverShop.

El conector usa únicamente HTTPS, REST para escrituras, GraphQL para consultas y
HMAC-SHA256 para webhooks. El cliente no conoce el modelo de Cacao: recibe y
devuelve estructuras JSON y concentra la autenticación, la renovación de tokens
y la validación de destinos para prevenir SSRF.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import socket
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from flask_babel import gettext as _

MAX_RESPONSE_BYTES = 5 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 10
TOKEN_REFRESH_MARGIN_SECONDS = 30
WEBHOOK_TOLERANCE_SECONDS = 300
_PRIVATE_HOSTNAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".home", ".lan")
_SIGNATURE_PATTERN = re.compile(r"^t=(\d+),v1=([0-9a-fA-F]{64})$")


def normalize_evershop_uuid(value: str) -> str:
    """Return UUIDs in canonical form while preserving non-UUID identifiers.

    Some EverShop responses expose UUID columns without hyphens, while routes
    validate their path parameter as a canonical UUID. PostgreSQL itself
    accepts both representations; normalizing at the API boundary makes reads
    and writes consistent without changing opaque numeric/string IDs.
    """
    raw = str(value or "").strip()
    try:
        return str(uuid.UUID(raw))
    except (AttributeError, TypeError, ValueError):
        return raw


class EverShopError(RuntimeError):
    """Fallo controlado al comunicarse con EverShop.

    ``retryable`` distingue errores temporales (red, timeout, 5xx, 429) de
    errores permanentes de contrato o configuración para que el sincronizador
    decida entre reintentar o registrar una incidencia.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str = "evershop_error",
        status_code: int = 502,
        retryable: bool = True,
    ) -> None:
        """Conserva el mensaje, el código estable y la política de reintento."""
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.retryable = retryable


def _reject_host(host: str) -> None:
    """Rechaza nombres e IP literales que apunten a redes internas."""
    normalized = host.strip().strip("[]").lower().rstrip(".")
    if not normalized or normalized in _PRIVATE_HOSTNAMES or normalized.endswith(_PRIVATE_SUFFIXES):
        raise EverShopError(_("El destino EverShop no es una dirección pública."), code="url_not_allowed", retryable=False)
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return
    if not address.is_global or address.is_multicast or address.is_reserved:
        raise EverShopError(_("El destino EverShop no es una dirección pública."), code="url_not_allowed", retryable=False)


def _default_resolver(host: str) -> list[str]:
    """Resuelve un host y devuelve todas sus direcciones IP."""
    try:
        records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise EverShopError(_("No se pudo resolver el dominio de la tienda."), code="url_unresolved") from exc
    return sorted({str(record[4][0]) for record in records})


def validate_store_url(
    store_url: str,
    *,
    resolver: Callable[[str], list[str]] | None = None,
) -> str:
    """Valida y normaliza la URL base de una tienda EverShop.

    Solo se acepta HTTPS, sin credenciales embebidas, sin query ni fragmento y
    con un host que resuelva exclusivamente a direcciones públicas. La misma
    validación se aplica a cada redirección HTTP.
    """
    raw = str(store_url or "").strip()
    if not raw:
        raise EverShopError(_("La URL de la tienda es obligatoria."), code="url_required", retryable=False)
    parts = urlsplit(raw)
    if parts.scheme.lower() != "https":
        raise EverShopError(_("La tienda EverShop debe usar HTTPS."), code="url_requires_https", retryable=False)
    if parts.username or parts.password:
        raise EverShopError(
            _("La URL de la tienda no puede incluir credenciales."), code="url_has_credentials", retryable=False
        )
    if parts.query or parts.fragment:
        raise EverShopError(_("La URL de la tienda no admite query ni fragmento."), code="url_invalid", retryable=False)
    host = parts.hostname or ""
    _reject_host(host)
    resolve = resolver or _default_resolver
    for address in resolve(host):
        _reject_host(address)
    normalized_path = (parts.path or "").rstrip("/")
    return urlunsplit(("https", parts.netloc.lower(), normalized_path, "", ""))


class _SafeRedirectHandler(HTTPRedirectHandler):  # type: ignore[misc]
    """Valida cada redirección antes de seguirla."""

    def __init__(self, resolver: Callable[[str], list[str]]) -> None:
        """Conserva el resolutor inyectable de la conexión."""
        super().__init__()
        self.resolver = resolver

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, D102
        """Conserva el origen HTTPS de la tienda en cada redirección."""
        source = urlsplit(req.full_url)
        target = urlsplit(newurl)
        if (source.scheme, source.netloc.lower()) != (target.scheme, target.netloc.lower()):
            raise EverShopError(_("Redirección HTTP no permitida."), code="redirect_not_allowed", retryable=False)
        validate_store_url(newurl, resolver=self.resolver)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _decode_jwt_expiry(token: str | None) -> datetime | None:
    """Lee ``exp`` de un JWT sin validar la firma, solo para renovar a tiempo."""
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    payload = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        expires = int(data["exp"])
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None
    return datetime.fromtimestamp(expires, tz=UTC)


def verify_webhook_signature(
    secret: str,
    raw_body: bytes,
    signature_header: str | None,
    *,
    now: datetime | None = None,
    tolerance_seconds: int = WEBHOOK_TOLERANCE_SECONDS,
) -> None:
    """Verifica la firma y la vigencia temporal de un webhook EverShop.

    El contrato comprobado usa ``X-EverShop-Signature: t=<unix>,v1=<hex>`` y
    firma ``HMAC_SHA256(secret, "<t>.<raw_body>")``. Se rechaza un timestamp
    fuera de tolerancia para limitar replays, además de deduplicar por entrega.
    """
    header = str(signature_header or "").strip()
    match = _SIGNATURE_PATTERN.match(header)
    if not match:
        raise EverShopError(_("Firma de webhook ausente o inválida."), code="webhook_signature_malformed", retryable=False)
    timestamp = int(match.group(1))
    current = now or datetime.now(tz=UTC)
    if abs(int(current.timestamp()) - timestamp) > tolerance_seconds:
        raise EverShopError(
            _("El webhook está fuera de la ventana de tolerancia."), code="webhook_timestamp_expired", retryable=False
        )
    expected = hmac.new(
        str(secret).encode("utf-8"),
        str(timestamp).encode("ascii") + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, match.group(2).lower()):
        raise EverShopError(_("La firma del webhook no coincide."), code="webhook_signature_invalid", retryable=False)


class EverShopClient:
    """Cliente autenticado de una tienda EverShop concreta."""

    def __init__(
        self,
        store_url: str,
        email: str,
        password: str,
        *,
        access_token: str | None = None,
        refresh_token: str | None = None,
        token_sink: Callable[[str, str | None, datetime | None], None] | None = None,
        resolver: Callable[[str], list[str]] | None = None,
        opener: Any | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        """Configura un cliente acotado a una URL y un usuario técnico."""
        self.resolver = resolver or _default_resolver
        self.base_url = validate_store_url(store_url, resolver=self.resolver)
        self.email = email
        self._password = password
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.token_expires_at = _decode_jwt_expiry(access_token)
        self.token_sink = token_sink
        self.timeout = timeout
        self._opener = opener or build_opener(_SafeRedirectHandler(self.resolver), HTTPSHandler())

    def _api_url(self, path: str) -> str:
        """Compone una URL de API bajo el prefijo ``/api`` de EverShop."""
        clean = "/" + str(path or "").lstrip("/")
        return self.base_url + "/api" + clean

    def _read_json(self, response: Any) -> dict[str, Any]:
        """Lee una respuesta JSON con límite de tamaño y envelope de error."""
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise EverShopError(_("La respuesta de EverShop supera el tamaño permitido."), code="response_too_large")
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EverShopError(_("EverShop devolvió una respuesta JSON inválida."), code="response_invalid") from exc
        if not isinstance(payload, dict):
            raise EverShopError(_("EverShop devolvió una respuesta inesperada."), code="response_invalid")
        return payload

    def _http_call(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None,
        *,
        authenticated: bool,
        extra_headers: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Ejecuta una llamada HTTP y normaliza errores del proveedor."""
        headers = {"Accept": "application/json", "User-Agent": "Cacao-Accounting-EverShop/0.1"}
        body = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if authenticated and self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        headers.update(extra_headers or {})
        request = Request(self._api_url(path), data=body, headers=headers, method=method.upper())
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return self._read_json(response)
        except HTTPError as exc:
            raise self._http_error(exc) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise EverShopError(_("No se pudo conectar con EverShop."), code="connection_failed") from exc

    def _http_error(self, exc: HTTPError) -> EverShopError:
        """Traduce un error HTTP a un fallo con política de reintento."""
        try:
            payload = self._read_json(exc)
        except EverShopError:
            payload = {}
        error = payload.get("error") if isinstance(payload, dict) else None
        message = str(error.get("message") if isinstance(error, dict) else "") or f"EverShop respondió HTTP {exc.code}."
        retryable = exc.code in {408, 425, 429} or exc.code >= 500
        return EverShopError(message, code=f"http_{exc.code}", status_code=502, retryable=retryable)

    def _store_tokens(self, access: str, refresh: str | None) -> None:
        """Actualiza tokens en memoria y notifica al almacén persistente."""
        self.access_token = access
        if refresh:
            self.refresh_token = refresh
        self.token_expires_at = _decode_jwt_expiry(access)
        if self.token_sink:
            self.token_sink(access, self.refresh_token, self.token_expires_at)

    def login(self) -> None:
        """Autentica el usuario técnico y obtiene access y refresh token."""
        payload = self._http_call(
            "POST",
            "/user/tokens",
            {"email": self.email, "password": self._password},
            authenticated=False,
        )
        data = payload.get("data") or {}
        access = str(data.get("accessToken") or "")
        refresh = str(data.get("refreshToken") or "")
        if not access or not refresh:
            raise EverShopError(_("EverShop no devolvió los tokens de acceso."), code="token_missing", retryable=False)
        self._store_tokens(access, refresh)

    def refresh_session(self) -> None:
        """Renueva el access token conservando el refresh no rotativo."""
        if not self.refresh_token:
            self.login()
            return
        payload = self._http_call(
            "POST",
            "/user/token/refresh",
            {"refreshToken": self.refresh_token},
            authenticated=False,
        )
        data = payload.get("data") or {}
        access = str(data.get("accessToken") or "")
        if not access:
            raise EverShopError(_("EverShop no devolvió el token renovado."), code="token_missing", retryable=False)
        self._store_tokens(access, None)

    def _token_needs_refresh(self) -> bool:
        """Indica si el access token falta o está por vencer."""
        if not self.access_token:
            return True
        if self.token_expires_at is None:
            return False
        return self.token_expires_at <= datetime.now(tz=UTC) + timedelta(seconds=TOKEN_REFRESH_MARGIN_SECONDS)

    def _ensure_token(self) -> None:
        """Renueva o solicita un token antes de una llamada privada."""
        if not self._token_needs_refresh():
            return
        if self.refresh_token:
            self.refresh_session()
        else:
            self.login()

    def request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
        *,
        authenticated: bool = True,
    ) -> dict[str, Any]:
        """Ejecuta una petición REST autenticada y reintenta una vez tras 401."""
        if authenticated:
            self._ensure_token()
        try:
            return self._http_call(method, path, payload, authenticated=authenticated)
        except EverShopError as exc:
            if not authenticated or exc.code != "http_401":
                raise
            self.refresh_session()
            return self._http_call(method, path, payload, authenticated=authenticated)

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Ejecuta una consulta GraphQL administrativa y devuelve ``data``."""
        payload = self.request("POST", "/admin/graphql", {"query": query, "variables": dict(variables or {})})
        errors = payload.get("errors")
        if errors:
            message = str(errors[0].get("message") if isinstance(errors[0], dict) else errors[0])
            raise EverShopError(message, code="graphql_error", retryable=False)
        data = payload.get("data")
        if not isinstance(data, dict):
            raise EverShopError(_("GraphQL no devolvió datos."), code="graphql_empty")
        return data

    def test_connection(self) -> dict[str, Any]:
        """Comprueba autenticación y acceso administrativo con una consulta mínima."""
        return self.graphql("{ product(id: 1) { productId } }")

    def find_product_by_sku(self, sku: str) -> dict[str, Any] | None:
        """Busca un producto remoto por SKU exacto mediante GraphQL."""
        data = self.graphql(
            'query($sku:String!){products(filters:[{key:"sku",operation:in,value:$sku}])'
            "{items{productId uuid sku name urlKey status price{regular{value}} "
            "inventory{qty isInStock stockAvailability manageStock}}}}",
            {"sku": sku},
        )
        items = (data.get("products") or {}).get("items") or []
        return items[0] if items else None

    def find_attribute_by_code(self, code: str) -> dict[str, Any] | None:
        """Busca un atributo remoto por código e incluye sus opciones."""
        data = self.graphql(
            'query($code:ID!){attributes(filters:[{key:"code",operation:eq,value:$code}])'
            "{items{attributeId uuid attributeCode attributeName type options{attributeOptionId optionText}}}}",
            {"code": code},
        )
        items = (data.get("attributes") or {}).get("items") or []
        return items[0] if items else None

    _ORDER_FIELDS = (
        "orderId uuid orderNumber status{code name} currency customerEmail customerFullName "
        "placedAt{value} createdAt{value} updatedAt{value} subTotal{value} subTotalWithDiscount{value} "
        "shippingFeeExclTax{value} shippingFeeInclTax{value} taxAmount{value} "
        "totalTaxAmount{value} discountAmount{value} grandTotal{value} "
        "paymentStatus{code name} shipmentStatus{code name} paymentMethod paymentMethodName canRefund "
        "shippingMethodName items{productSku productName qty productPrice{value} "
        "finalPrice{value} taxAmount{value} discountAmount{value} lineTotal{value} "
        "lineTotalInclTax{value}}"
    )

    def get_order(self, order_uuid: str) -> dict[str, Any] | None:
        """Obtiene el estado vigente de un pedido por UUID.

        En EverShop v2.4.0 la consulta ``order(uuid)`` devuelve ``null`` cuando
        el contexto GraphQL administrativo no propaga la identidad del usuario.
        Por eso, si no hay resultado, se recorre la colección administrativa por
        páginas y se busca el UUID. La colección sí respeta el token de admin.
        """
        order_uuid = normalize_evershop_uuid(order_uuid)
        data = self.graphql(
            "query($uuid:String!){order(uuid:$uuid){" + self._ORDER_FIELDS + "}}",
            {"uuid": order_uuid},
        )
        order = data.get("order")
        if isinstance(order, dict):
            if order.get("uuid"):
                order["uuid"] = normalize_evershop_uuid(str(order["uuid"]))
            return order
        for page in range(1, 21):
            listing = self.graphql(
                'query($page:ID!){orders(filters:[{key:"ob",operation:eq,value:"created_at"},'
                '{key:"od",operation:eq,value:"DESC"},{key:"page",operation:eq,value:$page}])'
                "{items{" + self._ORDER_FIELDS + "}}}",
                {"page": page},
            )
            items = (listing.get("orders") or {}).get("items") or []
            for item in items:
                remote_uuid = normalize_evershop_uuid(str(item.get("uuid") or ""))
                if remote_uuid == order_uuid:
                    item["uuid"] = remote_uuid
                    return item
            if len(items) < 20:
                break
        return None

    def list_orders(self, *, page: int = 1, limit: int = 20) -> list[dict[str, Any]]:
        """Lista pedidos recientes para reconciliación manual o periódica."""
        data = self.graphql(
            'query($page:ID!){orders(filters:[{key:"ob",operation:eq,value:"created_at"},'
            '{key:"od",operation:eq,value:"DESC"},{key:"page",operation:eq,value:$page}])'
            "{items{uuid orderNumber status{code} createdAt updatedAt currency grandTotal{value}}}}",
            {"page": max(1, int(page))},
        )
        items = (data.get("orders") or {}).get("items") or []
        for item in items:
            if item.get("uuid"):
                item["uuid"] = normalize_evershop_uuid(str(item["uuid"]))
        return items[: max(1, int(limit))]

    def cancel_order(self, order_uuid: str, reason: str) -> dict[str, Any]:
        """Cancela un pedido mediante el endpoint administrativo de EverShop."""
        return self.request("POST", f"/orders/{normalize_evershop_uuid(order_uuid)}/cancel", {"reason": reason})

    def refund_order(self, order_uuid: str, amount: str) -> dict[str, Any]:
        """Solicita un reembolso administrativo por el importe indicado."""
        return self.request("POST", f"/orders/{normalize_evershop_uuid(order_uuid)}/refunds", {"amount": amount})
