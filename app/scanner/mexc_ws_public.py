"""MEXC Futures Public WebSocket relay for realtime candlestick (kline) streaming."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from contextlib import suppress
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import urlparse

import websockets

try:
    import certifi
except ImportError:  # pragma: no cover
    certifi = None

log = logging.getLogger(__name__)

DEFAULT_MEXC_PUBLIC_WS_URL = "wss://contract.mexc.com/edge"


def build_ws_ssl_context(ws_url: str) -> Optional[ssl.SSLContext]:
    """Build TLS context backed by certifi CA bundle for wss:// (fixes macOS Python SSL certs)."""
    if not str(ws_url or "").strip().lower().startswith("wss://"):
        return None
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return ssl.create_default_context()

ALLOWED_KLINE_INTERVALS = {
    "Min1",
    "Min5",
    "Min15",
    "Min30",
    "Min60",
    "Hour4",
    "Hour8",
    "Day1",
    "Week1",
    "Month1",
}

KlineCallback = Callable[[str, str, dict[str, Any]], Awaitable[None]]
TickerCallback = Callable[[str, float, dict[str, Any]], Awaitable[None]]
StatusCallback = Callable[[bool, Optional[str]], Awaitable[None]]
SettingsResolver = Callable[[], dict[str, Any]]


def derive_mexc_ws_url(base_url: Optional[str] = None) -> str:
    """Derive MEXC Futures WS endpoint from configured HTTP base URL, defaulting to official edge WS."""
    raw = (base_url or "").strip()
    if not raw:
        return DEFAULT_MEXC_PUBLIC_WS_URL
    if raw.startswith("ws://") or raw.startswith("wss://"):
        return raw
    try:
        parsed = urlparse(raw)
        host = (parsed.hostname or "").lower()
        if not host:
            return DEFAULT_MEXC_PUBLIC_WS_URL
        if host in ("contract.mexc.com", "futures.mexc.com", "api.mexc.com"):
            return DEFAULT_MEXC_PUBLIC_WS_URL
        scheme = "wss" if parsed.scheme == "https" else "ws"
        port_part = f":{parsed.port}" if parsed.port else ""
        return f"{scheme}://{parsed.hostname}{port_part}/edge"
    except Exception:
        return DEFAULT_MEXC_PUBLIC_WS_URL


def parse_mexc_ws_kline_message(payload: Any) -> Optional[tuple[str, str, dict[str, Any]]]:
    """Parse a MEXC Futures `push.kline` message into (symbol, interval, candle_dict)."""
    if not isinstance(payload, dict):
        return None
    if payload.get("channel") != "push.kline":
        return None

    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    symbol = str(data.get("symbol") or payload.get("symbol") or "").strip().upper()
    interval = str(data.get("interval") or "").strip()
    if not symbol or not interval:
        return None

    raw_t = data.get("t")
    if raw_t is None:
        return None
    try:
        ts_int = int(raw_t)
        if ts_int > 10**11:
            ts_int //= 1000
        open_px = float(data["o"])
        high_px = float(data["h"])
        low_px = float(data["l"])
        close_px = float(data["c"])
        # MEXC Futures WS uses `q` for base quantity (vol) and `a` for quote amount
        raw_vol = data.get("q")
        if raw_vol is None:
            raw_vol = data.get("vol", data.get("a", 0.0))
        volume = float(raw_vol or 0.0)
    except (KeyError, TypeError, ValueError):
        return None

    return (
        symbol,
        interval,
        {
            "time": ts_int,
            "open": open_px,
            "high": high_px,
            "low": low_px,
            "close": close_px,
            "volume": volume,
        },
    )


def parse_mexc_ws_ticker_message(payload: Any) -> Optional[tuple[str, float, dict[str, Any]]]:
    """Parse a MEXC Futures `push.ticker` message into (symbol, last_price, raw_data)."""
    if not isinstance(payload, dict):
        return None
    if payload.get("channel") != "push.ticker":
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    symbol = str(data.get("symbol") or payload.get("symbol") or "").strip().upper()
    if not symbol:
        return None
    raw_px = data.get("lastPrice")
    if raw_px is None:
        raw_px = data.get("fairPrice")
    if raw_px is None:
        return None
    try:
        last_price = float(raw_px)
    except (TypeError, ValueError):
        return None
    if last_price <= 0:
        return None
    return symbol, last_price, data


class MexcPublicWsRelay:
    """Lazy-connecting MEXC Futures Public WebSocket client with auto-reconnect and dynamic kline subscriptions."""

    def __init__(
        self,
        *,
        on_kline: Optional[KlineCallback] = None,
        on_ticker: Optional[TickerCallback] = None,
        on_status: Optional[StatusCallback] = None,
        settings_resolver: Optional[SettingsResolver] = None,
        ping_interval_seconds: float = 15.0,
        idle_disconnect_seconds: float = 45.0,
    ) -> None:
        self._on_kline = on_kline
        self._on_ticker = on_ticker
        self._on_status = on_status
        self._settings_resolver = settings_resolver
        self._ping_interval = max(5.0, float(ping_interval_seconds))
        self._idle_disconnect_seconds = max(5.0, float(idle_disconnect_seconds))

        self._desired_streams: set[tuple[str, str]] = set()
        self._desired_tickers: set[str] = set()
        self._ws: Any = None
        self._runner_task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._connected: bool = False
        self._last_error: Optional[str] = None
        self._lock = asyncio.Lock()

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    @property
    def desired_streams(self) -> set[tuple[str, str]]:
        return set(self._desired_streams)

    @property
    def desired_tickers(self) -> set[str]:
        return set(self._desired_tickers)

    def _has_any_subscriptions(self) -> bool:
        return bool(self._desired_streams or self._desired_tickers)

    def configure(
        self,
        *,
        on_kline: Optional[KlineCallback] = None,
        on_ticker: Optional[TickerCallback] = None,
        on_status: Optional[StatusCallback] = None,
        settings_resolver: Optional[SettingsResolver] = None,
    ) -> None:
        if on_kline is not None:
            self._on_kline = on_kline
        if on_ticker is not None:
            self._on_ticker = on_ticker
        if on_status is not None:
            self._on_status = on_status
        if settings_resolver is not None:
            self._settings_resolver = settings_resolver

    async def sync_tickers(self, symbols: set[str] | list[str]) -> None:
        """Synchronize subscribed ticker symbols (used for realtime PnL & setup tracking)."""
        target = {str(s or "").strip().upper() for s in symbols if str(s or "").strip()}
        async with self._lock:
            to_add = target - self._desired_tickers
            to_remove = self._desired_tickers - target
            self._desired_tickers = target
            if self._desired_tickers:
                self._ensure_runner_started_locked()

        ws = self._ws
        if ws is not None and self._connected:
            for sym in sorted(to_add):
                await self._send_json(ws, {"method": "sub.ticker", "param": {"symbol": sym}})
            for sym in sorted(to_remove):
                await self._send_json(ws, {"method": "unsub.ticker", "param": {"symbol": sym}})

    async def subscribe(self, symbol: str, interval: str) -> None:
        """Subscribe to a MEXC Futures kline stream; lazily starts the WS worker if needed."""
        clean_sym = (symbol or "").strip().upper()
        clean_iv = (interval or "").strip()
        if not clean_sym or clean_iv not in ALLOWED_KLINE_INTERVALS:
            return

        key = (clean_sym, clean_iv)
        async with self._lock:
            is_new = key not in self._desired_streams
            self._desired_streams.add(key)
            self._ensure_runner_started_locked()

        if is_new and self._ws is not None and self._connected:
            await self._send_json(
                self._ws,
                {"method": "sub.kline", "param": {"symbol": clean_sym, "interval": clean_iv}},
            )

    async def unsubscribe(self, symbol: str, interval: str) -> None:
        """Unsubscribe from a MEXC Futures kline stream."""
        clean_sym = (symbol or "").strip().upper()
        clean_iv = (interval or "").strip()
        key = (clean_sym, clean_iv)

        async with self._lock:
            was_present = key in self._desired_streams
            self._desired_streams.discard(key)

        if was_present and self._ws is not None and self._connected:
            await self._send_json(
                self._ws,
                {"method": "unsub.kline", "param": {"symbol": clean_sym, "interval": clean_iv}},
            )

    async def stop(self) -> None:
        """Stop the background WebSocket loop and close any active connection."""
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

        await self._set_connected(False, None)
        self._desired_streams.clear()
        self._desired_tickers.clear()

    def _ensure_runner_started_locked(self) -> None:
        self._stop_event.clear()
        if self._runner_task is None or self._runner_task.done():
            self._runner_task = asyncio.create_task(self._run_loop(), name="mexc-public-ws-relay")

    def _resolve_connection_params(self) -> tuple[str, Optional[str]]:
        if self._settings_resolver is None:
            return DEFAULT_MEXC_PUBLIC_WS_URL, None
        try:
            cfg = self._settings_resolver() or {}
            ws_url = derive_mexc_ws_url(cfg.get("mexc_ws_url") or cfg.get("mexc_base_url"))
            proxy_url = (cfg.get("mexc_proxy_url") or "").strip() or None
            return ws_url, proxy_url
        except Exception as exc:
            log.warning("Failed to resolve MEXC WS settings, using defaults: %s", exc)
            return DEFAULT_MEXC_PUBLIC_WS_URL, None

    async def _set_connected(self, connected: bool, error: Optional[str]) -> None:
        changed = (self._connected != connected) or (error != self._last_error and not connected)
        self._connected = connected
        self._last_error = error
        if changed and self._on_status is not None:
            try:
                await self._on_status(connected, error)
            except Exception as exc:
                log.warning("MEXC WS status callback failed: %s", exc)

    async def _send_json(self, ws: Any, payload: dict[str, Any]) -> None:
        try:
            await ws.send(json.dumps(payload))
        except Exception as exc:
            log.debug("MEXC WS send failed: %s", exc)

    async def _heartbeat_loop(self, ws: Any) -> None:
        idle_elapsed = 0.0
        while not self._stop_event.is_set():
            await asyncio.sleep(self._ping_interval)
            if self._stop_event.is_set():
                return
            if not self._has_any_subscriptions():
                idle_elapsed += self._ping_interval
                if idle_elapsed >= self._idle_disconnect_seconds:
                    log.info("MEXC Public WS idle with 0 subscribers; closing upstream socket.")
                    with suppress(Exception):
                        await ws.close()
                    return
            else:
                idle_elapsed = 0.0
            await self._send_json(ws, {"method": "ping"})

    async def _run_loop(self) -> None:
        backoff = 1.5
        while not self._stop_event.is_set():
            if not self._has_any_subscriptions():
                await self._set_connected(False, None)
                return

            ws_url, proxy_url = self._resolve_connection_params()
            connect_kwargs: dict[str, Any] = {
                "ping_interval": None,  # MEXC expects JSON {"method": "ping"} heartbeats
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
                log.info("Connecting to MEXC Public WS (%s)%s...", ws_url, " via proxy" if proxy_url else "")
                async with websockets.connect(ws_url, **connect_kwargs) as ws:
                    self._ws = ws
                    backoff = 1.5
                    await self._set_connected(True, None)
                    log.info("Connected to MEXC Public WS (%s).", ws_url)

                    # Subscribe to all desired streams upon (re)connect
                    for sym, iv in list(self._desired_streams):
                        await self._send_json(
                            ws,
                            {"method": "sub.kline", "param": {"symbol": sym, "interval": iv}},
                        )
                    for sym in list(self._desired_tickers):
                        await self._send_json(
                            ws,
                            {"method": "sub.ticker", "param": {"symbol": sym}},
                        )

                    ping_task = asyncio.create_task(self._heartbeat_loop(ws))

                    async for raw_msg in ws:
                        if self._stop_event.is_set():
                            break
                        try:
                            msg = json.loads(raw_msg)
                        except Exception:
                            continue

                        parsed = parse_mexc_ws_kline_message(msg)
                        if parsed is not None and self._on_kline is not None:
                            sym, iv, candle = parsed
                            try:
                                await self._on_kline(sym, iv, candle)
                            except Exception as cb_exc:
                                log.debug("Kline callback error for %s %s: %s", sym, iv, cb_exc)
                            continue

                        parsed_ticker = parse_mexc_ws_ticker_message(msg)
                        if parsed_ticker is not None and self._on_ticker is not None:
                            sym, last_px, raw_data = parsed_ticker
                            try:
                                await self._on_ticker(sym, last_px, raw_data)
                            except Exception as cb_exc:
                                log.debug("Ticker callback error for %s: %s", sym, cb_exc)

            except asyncio.CancelledError:
                raise
            except Exception as exc:
                err_msg = str(exc) or exc.__class__.__name__
                log.warning("MEXC Public WS disconnected (%s); retrying in %.1fs", err_msg, backoff)
                await self._set_connected(False, err_msg)
            finally:
                self._ws = None
                if ping_task is not None and not ping_task.done():
                    ping_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await ping_task

            if self._stop_event.is_set() or not self._has_any_subscriptions():
                await self._set_connected(False, None)
                return

            await asyncio.sleep(backoff)
            backoff = min(30.0, backoff * 2.0)


# Singleton relay shared by dashboard lifespan & ws_manager
mexc_public_ws_relay = MexcPublicWsRelay()
