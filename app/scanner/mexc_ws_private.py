"""MEXC Futures Private WebSocket client for realtime order, position, TP/SL, and balance events."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import suppress
from typing import Any, Awaitable, Callable, Optional

import websockets

from .mexc_private import build_signature
from .mexc_ws_public import DEFAULT_MEXC_PUBLIC_WS_URL, build_ws_ssl_context, derive_mexc_ws_url

log = logging.getLogger(__name__)

PRIVATE_ORDER_CHANNELS = {
    "push.personal.order",
    "push.personal.position",
    "push.personal.stop.order",
    "push.personal.plan.order",
    "push.personal.stop.planorder",
}
PRIVATE_ASSET_CHANNEL = "push.personal.asset"

PrivateEventCallback = Callable[[str, dict[str, Any]], Awaitable[None]]
PrivateStatusCallback = Callable[[bool, Optional[str]], Awaitable[None]]
SettingsResolver = Callable[[], dict[str, Any]]


def build_mexc_ws_login_payload(api_key: str, api_secret: str, req_time_ms: Optional[int] = None) -> dict[str, Any]:
    """Build MEXC Futures Private WebSocket HMAC-SHA256 login request payload."""
    ts_str = str(int(req_time_ms if req_time_ms is not None else time.time() * 1000))
    sig = build_signature(api_key, api_secret, ts_str, "")
    return {
        "method": "login",
        "param": {
            "apiKey": api_key,
            "reqTime": ts_str,
            "signature": sig,
        },
    }


def parse_mexc_private_ws_message(payload: Any) -> Optional[tuple[str, dict[str, Any]]]:
    """Parse MEXC Futures Private WS push frames into (event_kind, data_dict)."""
    if not isinstance(payload, dict):
        return None
    channel = str(payload.get("channel") or "").strip()
    if not channel:
        return None

    data = payload.get("data")
    if channel == PRIVATE_ASSET_CHANNEL and isinstance(data, dict):
        currency = str(data.get("currency") or "").strip().upper()
        if currency and currency != "USDT":
            return None
        return (
            "asset",
            {
                "currency": currency or "USDT",
                "available_balance": float(data.get("availableBalance") or 0.0),
                "equity": float(data.get("equity") or 0.0),
                "position_margin": float(data.get("positionMargin") or 0.0),
                "frozen_balance": float(data.get("frozenBalance") or 0.0),
                "unrealized_pnl": float(data.get("unrealized") or 0.0),
                "raw": data,
            },
        )

    if channel in PRIVATE_ORDER_CHANNELS:
        return (
            "order_or_position",
            {
                "channel": channel,
                "data": data if isinstance(data, dict) else {"value": data},
            },
        )

    return None


class MexcPrivateWsClient:
    """Manages an authenticated MEXC Futures Private WebSocket connection driven by DB runtime settings."""

    def __init__(
        self,
        *,
        on_event: Optional[PrivateEventCallback] = None,
        on_status: Optional[PrivateStatusCallback] = None,
        settings_resolver: Optional[SettingsResolver] = None,
        ping_interval_seconds: float = 15.0,
    ) -> None:
        self._on_event = on_event
        self._on_status = on_status
        self._settings_resolver = settings_resolver
        self._ping_interval = max(5.0, float(ping_interval_seconds))

        self._ws: Any = None
        self._runner_task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._connected: bool = False
        self._last_error: Optional[str] = None
        self._active_fingerprint: Optional[tuple[str, str, str, str]] = None
        self._lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    def configure(
        self,
        *,
        on_event: Optional[PrivateEventCallback] = None,
        on_status: Optional[PrivateStatusCallback] = None,
        settings_resolver: Optional[SettingsResolver] = None,
    ) -> None:
        if on_event is not None:
            self._on_event = on_event
        if on_status is not None:
            self._on_status = on_status
        if settings_resolver is not None:
            self._settings_resolver = settings_resolver

    def _resolve_params(self) -> tuple[bool, str, str, str, Optional[str]]:
        if self._settings_resolver is None:
            return False, "", "", DEFAULT_MEXC_PUBLIC_WS_URL, None
        try:
            cfg = self._settings_resolver() or {}
            tracker_mode = str(cfg.get("tracker_mode") or "LIVE").upper()
            private_enabled = bool(cfg.get("mexc_private_enabled", True))
            api_key = str(cfg.get("mexc_api_key") or "").strip()
            api_secret = str(cfg.get("mexc_api_secret") or "").strip()
            ws_url = derive_mexc_ws_url(cfg.get("mexc_ws_url") or cfg.get("mexc_base_url"))
            proxy_url = (cfg.get("mexc_proxy_url") or "").strip() or None
            should_run = private_enabled and tracker_mode == "LIVE" and bool(api_key and api_secret)
            return should_run, api_key, api_secret, ws_url, proxy_url
        except Exception as exc:
            log.warning("Failed to resolve MEXC Private WS settings: %s", exc)
            return False, "", "", DEFAULT_MEXC_PUBLIC_WS_URL, None

    async def reconcile_with_settings(self) -> None:
        """Start, stop, or restart the Private WS connection to match current DB runtime settings."""
        should_run, api_key, api_secret, ws_url, proxy_url = self._resolve_params()
        new_fp = (api_key, api_secret, ws_url, proxy_url or "")

        async with self._lock:
            if not should_run:
                await self._stop_locked()
                return

            if (
                self._runner_task is not None
                and not self._runner_task.done()
                and self._active_fingerprint == new_fp
            ):
                return

            await self._stop_locked()
            self._active_fingerprint = new_fp
            self._stop_event.clear()
            self._runner_task = asyncio.create_task(self._run_loop(), name="mexc-private-ws")

    async def stop(self) -> None:
        async with self._lock:
            await self._stop_locked()

    async def _stop_locked(self) -> None:
        self._stop_event.set()
        ws = self._ws
        self._ws = None
        if ws is not None:
            with suppress(Exception):
                await ws.close()

        task = self._runner_task
        self._runner_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        self._active_fingerprint = None
        await self._set_connected(False, None)

    async def _set_connected(self, connected: bool, error: Optional[str]) -> None:
        changed = (self._connected != connected) or (error != self._last_error and not connected)
        self._connected = connected
        self._last_error = error
        if changed and self._on_status is not None:
            try:
                await self._on_status(connected, error)
            except Exception as exc:
                log.warning("MEXC Private WS status callback failed: %s", exc)

    async def _send_json(self, ws: Any, payload: dict[str, Any]) -> None:
        try:
            await ws.send(json.dumps(payload))
        except Exception as exc:
            log.debug("MEXC Private WS send failed: %s", exc)

    async def _heartbeat_loop(self, ws: Any) -> None:
        while not self._stop_event.is_set():
            await asyncio.sleep(self._ping_interval)
            if self._stop_event.is_set():
                return
            await self._send_json(ws, {"method": "ping"})

    async def _run_loop(self) -> None:
        backoff = 2.0
        while not self._stop_event.is_set():
            should_run, api_key, api_secret, ws_url, proxy_url = self._resolve_params()
            if not should_run:
                await self._set_connected(False, None)
                return

            connect_kwargs: dict[str, Any] = {
                "ping_interval": None,
                "open_timeout": 12,
                "close_timeout": 5,
                "max_queue": 256,
            }
            if proxy_url:
                connect_kwargs["proxy"] = proxy_url
            ssl_ctx = build_ws_ssl_context(ws_url)
            if ssl_ctx is not None:
                connect_kwargs["ssl"] = ssl_ctx

            ping_task: Optional[asyncio.Task] = None
            try:
                log.info("Connecting to MEXC Private WS (%s)%s...", ws_url, " via proxy" if proxy_url else "")
                async with websockets.connect(ws_url, **connect_kwargs) as ws:
                    self._ws = ws
                    login_payload = build_mexc_ws_login_payload(api_key, api_secret)
                    await self._send_json(ws, login_payload)

                    # Wait briefly for login ack
                    login_ok = False
                    login_err: Optional[str] = None
                    try:
                        raw_ack = await asyncio.wait_for(ws.recv(), timeout=10.0)
                        ack = json.loads(raw_ack)
                        if isinstance(ack, dict) and ack.get("channel") == "rs.login":
                            data_val = ack.get("data")
                            if data_val == "success" or ack.get("code") == 0:
                                login_ok = True
                            else:
                                login_err = f"MEXC Private WS login ditolak: {data_val or ack}"
                        else:
                            # Some gateways send pong/other frames first; treat socket as open
                            login_ok = True
                    except asyncio.TimeoutError:
                        login_err = "Timeout menunggu respons login MEXC Private WS"

                    if not login_ok:
                        log.warning("%s", login_err)
                        await self._set_connected(False, login_err)
                        await ws.close()
                    else:
                        backoff = 2.0
                        await self._set_connected(True, None)
                        log.info("Authenticated on MEXC Private WS (%s).", ws_url)
                        ping_task = asyncio.create_task(self._heartbeat_loop(ws))

                        async for raw_msg in ws:
                            if self._stop_event.is_set():
                                break
                            try:
                                msg = json.loads(raw_msg)
                            except Exception:
                                continue

                            parsed = parse_mexc_private_ws_message(msg)
                            if parsed is not None and self._on_event is not None:
                                kind, ev_data = parsed
                                try:
                                    await self._on_event(kind, ev_data)
                                except Exception as cb_exc:
                                    log.debug("MEXC Private WS event callback error (%s): %s", kind, cb_exc)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err_msg = str(exc) or exc.__class__.__name__
                log.warning("MEXC Private WS disconnected (%s); retrying in %.1fs", err_msg, backoff)
                await self._set_connected(False, err_msg)
            finally:
                self._ws = None
                if ping_task is not None and not ping_task.done():
                    ping_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await ping_task

            if self._stop_event.is_set():
                await self._set_connected(False, None)
                return

            await asyncio.sleep(backoff)
            backoff = min(45.0, backoff * 2.0)


mexc_private_ws_client = MexcPrivateWsClient()
