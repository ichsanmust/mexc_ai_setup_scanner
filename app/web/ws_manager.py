"""WebSocket connection hub for realtime dashboard events and chart kline relay."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional

from fastapi import WebSocket

log = logging.getLogger(__name__)

ChartKey = tuple[str, str]  # (symbol, interval)
StreamCallback = Callable[[str, str], Awaitable[None]]


class WebSocketConnectionManager:
    """Manages authenticated browser WebSocket connections and chart stream subscriptions."""

    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()
        self._client_streams: dict[WebSocket, set[ChartKey]] = {}
        self._stream_subscribers: dict[ChartKey, set[WebSocket]] = {}
        self._on_stream_open: Optional[StreamCallback] = None
        self._on_stream_close: Optional[StreamCallback] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def set_stream_hooks(
        self,
        *,
        on_open: Optional[StreamCallback] = None,
        on_close: Optional[StreamCallback] = None,
    ) -> None:
        """Register async callbacks triggered when a chart stream gains its first or loses its last subscriber."""
        self._on_stream_open = on_open
        self._on_stream_close = on_close

    def bind_loop(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        """Remember the server event loop for fire-and-forget broadcasts from sync helpers."""
        if loop is not None:
            self._loop = loop
            return
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    @property
    def active_connections_count(self) -> int:
        return len(self._connections)

    @property
    def active_chart_streams(self) -> list[dict[str, Any]]:
        return [
            {"symbol": sym, "interval": iv, "subscribers": len(subs)}
            for (sym, iv), subs in sorted(self._stream_subscribers.items())
            if subs
        ]

    async def connect(self, websocket: WebSocket) -> None:
        """Accept and register a browser WebSocket connection."""
        await websocket.accept()
        self.bind_loop()
        self._connections.add(websocket)
        self._client_streams.setdefault(websocket, set())

    async def disconnect(self, websocket: WebSocket) -> None:
        """Remove a browser WebSocket connection and release all its chart subscriptions."""
        self._connections.discard(websocket)
        keys = list(self._client_streams.pop(websocket, set()))
        for symbol, interval in keys:
            await self._remove_subscription(websocket, (symbol, interval))

    async def subscribe_chart(
        self,
        websocket: WebSocket,
        symbol: str,
        interval: str,
        *,
        replace: bool = True,
    ) -> Optional[ChartKey]:
        """Subscribe a client to a (symbol, interval) kline stream."""
        clean_sym = (symbol or "").strip().upper()
        clean_iv = (interval or "").strip()
        if not clean_sym or not clean_iv:
            return None
        key: ChartKey = (clean_sym, clean_iv)

        if websocket not in self._connections:
            return None

        existing = self._client_streams.setdefault(websocket, set())
        if replace:
            stale_keys = [k for k in existing if k != key]
            for stale in stale_keys:
                await self._remove_subscription(websocket, stale)

        if key in existing:
            return key

        existing.add(key)
        subs = self._stream_subscribers.setdefault(key, set())
        was_empty = len(subs) == 0
        subs.add(websocket)

        if was_empty and self._on_stream_open is not None:
            try:
                await self._on_stream_open(clean_sym, clean_iv)
            except Exception as exc:
                log.warning("Chart stream open hook failed for %s %s: %s", clean_sym, clean_iv, exc)

        return key

    async def unsubscribe_chart(
        self,
        websocket: WebSocket,
        symbol: Optional[str] = None,
        interval: Optional[str] = None,
    ) -> None:
        """Unsubscribe a client from a specific (symbol, interval) or all its chart streams."""
        existing = self._client_streams.get(websocket)
        if not existing:
            return

        if symbol and interval:
            key: ChartKey = (symbol.strip().upper(), interval.strip())
            await self._remove_subscription(websocket, key)
            return

        for key in list(existing):
            await self._remove_subscription(websocket, key)

    async def _remove_subscription(self, websocket: WebSocket, key: ChartKey) -> None:
        existing = self._client_streams.get(websocket)
        if existing is not None:
            existing.discard(key)

        subs = self._stream_subscribers.get(key)
        if not subs:
            return

        subs.discard(websocket)
        if len(subs) == 0:
            self._stream_subscribers.pop(key, None)
            if self._on_stream_close is not None:
                try:
                    await self._on_stream_close(key[0], key[1])
                except Exception as exc:
                    log.warning("Chart stream close hook failed for %s %s: %s", key[0], key[1], exc)

    async def send_personal(self, websocket: WebSocket, event_type: str, data: dict[str, Any]) -> bool:
        """Send a JSON event message to a single WebSocket client."""
        payload = {
            "type": event_type,
            "ts": int(time.time() * 1000),
            "data": data,
        }
        try:
            await websocket.send_json(payload)
            return True
        except Exception:
            await self.disconnect(websocket)
            return False

    async def _fan_out(self, targets: list[WebSocket], event_type: str, data: dict[str, Any]) -> int:
        if not targets:
            return 0
        payload = {
            "type": event_type,
            "ts": int(time.time() * 1000),
            "data": data,
        }
        sent = 0
        dead: list[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.disconnect(ws)
        return sent

    async def broadcast(self, event_type: str, data: dict[str, Any]) -> int:
        """Broadcast an application event to all connected browser clients."""
        return await self._fan_out(list(self._connections), event_type, data)

    async def broadcast_chart_kline(self, symbol: str, interval: str, candle: dict[str, Any]) -> int:
        """Broadcast a realtime kline update only to clients subscribed to (symbol, interval)."""
        key: ChartKey = (symbol.strip().upper(), interval.strip())
        subs = self._stream_subscribers.get(key)
        if not subs:
            return 0
        return await self._fan_out(
            list(subs),
            "chart_kline",
            {
                "symbol": key[0],
                "interval": key[1],
                "candle": candle,
            },
        )

    def broadcast_from_sync(self, event_type: str, data: dict[str, Any]) -> None:
        """Schedule a broadcast safely from sync code; no-op if no clients or no running loop."""
        if not self._connections:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.broadcast(event_type, data))
            return
        except RuntimeError:
            pass

        if self._loop and self._loop.is_running():
            asyncio.run_coroutine_threadsafe(self.broadcast(event_type, data), self._loop)

    async def close_all(self) -> None:
        """Close all connected browser sockets cleanly during server shutdown."""
        for ws in list(self._connections):
            try:
                await ws.close(code=1001)
            except Exception:
                pass
            await self.disconnect(ws)


# Singleton hub shared across backend modules
ws_manager = WebSocketConnectionManager()
