"""Async authenticated REST client for MEXC Crypto Futures private endpoints."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from typing import Any, Optional
from urllib.parse import quote, urlencode

import httpx

from ..config import settings

log = logging.getLogger(__name__)

# In-memory cache for contract detail metadata: symbol -> (fetched_at_monotonic, detail_dict)
_CONTRACT_DETAIL_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CONTRACT_DETAIL_TTL_SECONDS = 300.0


class MexcPrivateError(RuntimeError):
    """Error raised when a MEXC private REST request fails or returns success=False."""

    def __init__(
        self,
        message: str,
        *,
        code: int | str | None = None,
        status_code: int | None = None,
        raw_payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.raw_payload = raw_payload


def mask_api_key(api_key: str) -> str:
    """Return a safely masked representation of an API key for display or logs."""
    cleaned = (api_key or "").strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}...{cleaned[-4:]}"


def encode_query_params(params: dict[str, Any] | None) -> str:
    """Sort and URL-encode query parameters for MEXC Futures GET/DELETE signing."""
    if not params:
        return ""
    filtered = [(k, v) for k, v in params.items() if v is not None]
    if not filtered:
        return ""
    filtered.sort(key=lambda item: item[0])
    return urlencode(filtered, quote_via=quote)


def encode_json_body(body: dict[str, Any] | list[Any] | None) -> str:
    """Serialize a POST payload into compact JSON matching the exact wire bytes signed."""
    if body is None:
        return ""
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False)


def build_signature(api_key: str, api_secret: str, request_time: str, param_str: str = "") -> str:
    """Compute lowercase HMAC-SHA256 hex signature for MEXC Futures private REST API."""
    to_sign = f"{api_key}{request_time}{param_str}"
    return hmac.new(
        api_secret.encode("utf-8"),
        to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class MexcPrivateClient:
    """Authenticated async REST client for MEXC Futures private endpoints.

    Safety rules:
    - Credentials are never logged or returned in error messages.
    - Retries with exponential backoff apply ONLY to idempotent GET requests.
    - POST requests (e.g. submit_order) are NEVER blind-retried to prevent duplicate orders.
    """

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        base_url: str | None = None,
        proxy_url: str | None = None,
        timeout_seconds: float | None = None,
        recv_window_ms: int | None = None,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.api_secret = (api_secret or "").strip()
        self.base_url = (base_url or settings.mexc_base_url).rstrip("/")
        raw_proxy = proxy_url if proxy_url is not None else settings.mexc_proxy_url
        self.proxy_url = raw_proxy.strip() or None
        self.timeout = timeout_seconds or settings.mexc_request_timeout_seconds
        self.recv_window_ms = recv_window_ms or settings.mexc_recv_window_ms
        self._client: Optional[httpx.AsyncClient] = None

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _build_client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {
            "base_url": self.base_url,
            "timeout": httpx.Timeout(self.timeout),
            "headers": {
                "Accept": "application/json",
                "User-Agent": "mexc-ai-setup-scanner/1.0",
            },
        }
        if self.proxy_url:
            kwargs["proxy"] = self.proxy_url
        return httpx.AsyncClient(**kwargs)

    async def __aenter__(self) -> "MexcPrivateClient":
        self._client = self._build_client()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _build_auth_headers(self, param_str: str, is_post: bool = False) -> dict[str, str]:
        if not self.is_configured:
            raise MexcPrivateError(
                "MEXC_API_KEY dan MEXC_API_SECRET belum dikonfigurasi di .env.",
                code="NOT_CONFIGURED",
            )
        request_time = str(int(time.time() * 1000))
        signature = build_signature(self.api_key, self.api_secret, request_time, param_str)
        headers = {
            "ApiKey": self.api_key,
            "Request-Time": request_time,
            "Signature": signature,
            "Recv-Window": str(self.recv_window_ms),
            "Accept": "application/json",
        }
        if is_post:
            headers["Content-Type"] = "application/json"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | list[Any] | None = None,
        authenticated: bool = True,
        retries: int = 3,
    ) -> Any:
        method_upper = method.upper()
        # NEVER blind-retry POST requests (risk of duplicate orders on timeout).
        effective_retries = max(1, retries) if method_upper == "GET" else 1

        own_client = False
        client = self._client
        if client is None:
            client = self._build_client()
            own_client = True

        try:
            last_exc: Exception | None = None
            for attempt in range(effective_retries):
                is_last = attempt >= effective_retries - 1
                query_str = encode_query_params(params) if method_upper in ("GET", "DELETE") else ""
                body_str = encode_json_body(body) if method_upper == "POST" else ""
                sign_payload = body_str if method_upper == "POST" else query_str

                headers = (
                    self._build_auth_headers(sign_payload, is_post=(method_upper == "POST"))
                    if authenticated
                    else {"Accept": "application/json"}
                )
                request_url = f"{path}?{query_str}" if query_str else path

                try:
                    if method_upper == "GET":
                        resp = await client.get(request_url, headers=headers)
                    elif method_upper == "POST":
                        resp = await client.post(
                            request_url,
                            headers=headers,
                            content=body_str.encode("utf-8") if body_str else b"",
                        )
                    elif method_upper == "DELETE":
                        resp = await client.delete(request_url, headers=headers)
                    else:
                        raise ValueError(f"Unsupported HTTP method: {method}")
                except httpx.RequestError as exc:
                    last_exc = exc
                    if is_last:
                        raise MexcPrivateError(
                            f"Gagal terhubung ke MEXC ({self.base_url}{path}): {exc}",
                            code="NETWORK_ERROR",
                        ) from exc
                    wait_s = (2**attempt) * 0.6
                    log.warning("MEXC private %s %s network error (attempt %s/%s): %s", method_upper, path, attempt + 1, effective_retries, exc)
                    await asyncio.sleep(wait_s)
                    continue

                if resp.status_code == 429 or resp.status_code >= 500:
                    err = MexcPrivateError(
                        f"MEXC HTTP {resp.status_code} on {path}",
                        status_code=resp.status_code,
                    )
                    last_exc = err
                    if is_last:
                        raise err
                    wait_s = (2**attempt) * 0.6
                    log.warning("MEXC private HTTP %s on %s (attempt %s/%s); retrying in %.1fs", resp.status_code, path, attempt + 1, effective_retries, wait_s)
                    await asyncio.sleep(wait_s)
                    continue

                try:
                    payload = resp.json()
                except ValueError as exc:
                    raise MexcPrivateError(
                        f"Respons MEXC bukan JSON valid (HTTP {resp.status_code}) pada {path}",
                        status_code=resp.status_code,
                    ) from exc

                if resp.status_code >= 400:
                    msg = payload.get("message") if isinstance(payload, dict) else str(payload)
                    code = payload.get("code") if isinstance(payload, dict) else None
                    raise MexcPrivateError(
                        f"MEXC HTTP {resp.status_code} (code={code}): {msg}",
                        code=code,
                        status_code=resp.status_code,
                        raw_payload=payload,
                    )

                if isinstance(payload, dict) and payload.get("success") is False:
                    code = payload.get("code")
                    msg = payload.get("message") or "MEXC returned success=False"
                    # Code 510 = rate limit; safe to retry only for GET
                    if code == 510 and not is_last:
                        wait_s = (2**attempt) * 0.8
                        log.warning("MEXC private rate limit (510) on %s (attempt %s/%s); retrying in %.1fs", path, attempt + 1, effective_retries, wait_s)
                        await asyncio.sleep(wait_s)
                        continue
                    raise MexcPrivateError(
                        f"MEXC API error (code={code}): {msg}",
                        code=code,
                        status_code=resp.status_code,
                        raw_payload=payload,
                    )

                if isinstance(payload, dict) and "data" in payload:
                    return payload["data"]
                return payload

            if last_exc is not None:
                raise last_exc
            raise MexcPrivateError(f"MEXC request failed unexpectedly on {path}")
        finally:
            if own_client:
                await client.aclose()

    # --- Account & Position Read Endpoints ---

    async def get_account_assets(self) -> list[dict[str, Any]]:
        """Fetch all futures wallet asset balances (`GET /api/v1/private/account/assets`)."""
        data = await self._request("GET", "/api/v1/private/account/assets")
        return data if isinstance(data, list) else []

    async def get_usdt_asset(self) -> dict[str, Any] | None:
        """Return the USDT futures asset entry (availableBalance, equity, positionMargin, etc.)."""
        assets = await self.get_account_assets()
        for item in assets:
            if isinstance(item, dict) and str(item.get("currency", "")).upper() == "USDT":
                return item
        return None

    async def get_open_positions(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Fetch active futures positions (`GET /api/v1/private/position/open_positions`)."""
        params = {"symbol": symbol} if symbol else None
        data = await self._request("GET", "/api/v1/private/position/open_positions", params=params)
        return data if isinstance(data, list) else []

    async def get_contract_detail(self, symbol: str, *, use_cache: bool = True) -> dict[str, Any]:
        """Fetch contract metadata (`contractSize`, `priceUnit`, `volUnit`, `minVol`, `maxLeverage`)."""
        sym = symbol.strip().upper()
        now = time.monotonic()
        if use_cache and sym in _CONTRACT_DETAIL_CACHE:
            cached_at, cached_detail = _CONTRACT_DETAIL_CACHE[sym]
            if now - cached_at < _CONTRACT_DETAIL_TTL_SECONDS:
                return cached_detail

        data = await self._request(
            "GET",
            "/api/v1/contract/detail",
            params={"symbol": sym},
            authenticated=False,
        )
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and str(item.get("symbol", "")).upper() == sym:
                    _CONTRACT_DETAIL_CACHE[sym] = (now, item)
                    return item
            raise MexcPrivateError(f"Kontrak {sym} tidak ditemukan di MEXC.", code="CONTRACT_NOT_FOUND")
        if isinstance(data, dict) and data.get("symbol"):
            _CONTRACT_DETAIL_CACHE[sym] = (now, data)
            return data
        raise MexcPrivateError(f"Metadata kontrak tidak valid untuk {sym}.", code="CONTRACT_INVALID")

    async def get_ticker(self, symbol: str) -> dict[str, Any]:
        """Fetch current ticker for a single futures contract (`GET /api/v1/contract/ticker`)."""
        sym = symbol.strip().upper()
        data = await self._request(
            "GET",
            "/api/v1/contract/ticker",
            params={"symbol": sym},
            authenticated=False,
        )
        if isinstance(data, dict):
            return data
        raise MexcPrivateError(f"Ticker tidak valid untuk {sym}.", code="TICKER_INVALID")

    # --- Order & Leverage Endpoints ---

    async def change_leverage(
        self,
        symbol: str,
        leverage: int,
        open_type: int,
        position_type: int | None = None,
    ) -> Any:
        """Update leverage for a futures contract (`POST /api/v1/private/position/change_leverage`)."""
        body: dict[str, Any] = {
            "symbol": symbol.strip().upper(),
            "leverage": int(leverage),
            "openType": int(open_type),
        }
        if position_type is not None:
            body["positionType"] = int(position_type)
        return await self._request("POST", "/api/v1/private/position/change_leverage", body=body)

    async def submit_order(
        self,
        *,
        symbol: str,
        price: float,
        vol: float,
        side: int,
        order_type: int,
        open_type: int,
        leverage: int | None = None,
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
        external_oid: str | None = None,
    ) -> Any:
        """Submit a futures order (`POST /api/v1/private/order/submit`).

        MEXC Futures enums:
        - side: 1=open long, 2=close short, 3=open short, 4=close long
        - order_type: 1=limit, 5=market
        - open_type: 1=isolated, 2=cross
        """
        body: dict[str, Any] = {
            "symbol": symbol.strip().upper(),
            "price": price,
            "vol": vol,
            "side": int(side),
            "type": int(order_type),
            "openType": int(open_type),
        }
        if leverage is not None:
            body["leverage"] = int(leverage)
        if stop_loss_price is not None:
            body["stopLossPrice"] = stop_loss_price
        if take_profit_price is not None:
            body["takeProfitPrice"] = take_profit_price
        if external_oid:
            body["externalOid"] = external_oid
        return await self._request("POST", "/api/v1/private/order/submit", body=body)

    async def cancel_order(self, order_ids: list[str] | str) -> Any:
        """Cancel one or more pending futures orders (`POST /api/v1/private/order/cancel`)."""
        ids = [order_ids] if isinstance(order_ids, str) else list(order_ids)
        return await self._request("POST", "/api/v1/private/order/cancel", body=ids)

    async def get_order(self, order_id: str) -> dict[str, Any]:
        """Fetch order detail by MEXC order ID (`GET /api/v1/private/order/get/{order_id}`)."""
        data = await self._request("GET", f"/api/v1/private/order/get/{order_id}")
        return data if isinstance(data, dict) else {}

    async def get_open_orders(self, symbol: str, page_size: int = 20) -> list[dict[str, Any]]:
        """Fetch active pending open orders for a symbol (`GET /api/v1/private/order/list/open_orders/{symbol}`)."""
        sym = symbol.strip().upper()
        data = await self._request(
            "GET",
            f"/api/v1/private/order/list/open_orders/{sym}",
            params={"page_num": 1, "page_size": int(page_size)},
        )
        return data if isinstance(data, list) else []

    async def get_stop_orders(self, symbol: str, is_finished: int = 0) -> list[dict[str, Any]]:
        """Fetch active TP/SL stop orders for a symbol (`GET /api/v1/private/stoporder/list/orders`)."""
        data = await self._request(
            "GET",
            "/api/v1/private/stoporder/list/orders",
            params={"symbol": symbol.strip().upper(), "is_finished": int(is_finished)},
        )
        return data if isinstance(data, list) else []

    async def change_stop_order_price(
        self,
        *,
        stop_order_id: str,
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
    ) -> Any:
        """Update TP/SL trigger prices of an active position's TP/SL plan order.

        MEXC Futures uses `POST /api/v1/private/stoporder/change_plan_price` with `stopPlanOrderId`
        for TP/SL orders attached to open positions (as returned by `stoporder/list/orders` field `id`).
        """
        raw_id = str(stop_order_id).strip()
        plan_id: int | str = int(raw_id) if raw_id.isdigit() else raw_id
        body: dict[str, Any] = {"stopPlanOrderId": plan_id}
        if stop_loss_price is not None:
            body["stopLossPrice"] = stop_loss_price
        if take_profit_price is not None:
            body["takeProfitPrice"] = take_profit_price
        return await self._request("POST", "/api/v1/private/stoporder/change_plan_price", body=body)

    async def get_history_positions(self, symbol: str, page_size: int = 20) -> list[dict[str, Any]]:
        """Fetch recent closed positions (`GET /api/v1/private/position/list/history_positions`)."""
        data = await self._request(
            "GET",
            "/api/v1/private/position/list/history_positions",
            params={"symbol": symbol.strip().upper(), "page_num": 1, "page_size": int(page_size)},
        )
        return data if isinstance(data, list) else []
