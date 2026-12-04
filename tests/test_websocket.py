"""Tests for Phase 1 & Phase 2 WebSocket hub, MEXC public WS parser, and /ws/events endpoint."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from starlette.websockets import WebSocketDisconnect

from app.scanner.mexc_ws_public import (
    DEFAULT_MEXC_PUBLIC_WS_URL,
    derive_mexc_ws_url,
    mexc_public_ws_relay,
    parse_mexc_ws_kline_message,
)
from app.web.ws_manager import WebSocketConnectionManager, ws_manager
from tests.conftest import TEST_AUTH_PASSWORD, TEST_AUTH_USERNAME


def test_derive_mexc_ws_url():
    assert derive_mexc_ws_url(None) == DEFAULT_MEXC_PUBLIC_WS_URL
    assert derive_mexc_ws_url("https://contract.mexc.com") == DEFAULT_MEXC_PUBLIC_WS_URL
    assert derive_mexc_ws_url("https://futures.mexc.com") == DEFAULT_MEXC_PUBLIC_WS_URL
    assert derive_mexc_ws_url("wss://custom.example.com/ws") == "wss://custom.example.com/ws"
    assert derive_mexc_ws_url("https://proxy.example.com:8443") == "wss://proxy.example.com:8443/edge"


def test_parse_mexc_ws_kline_message_seconds_and_ms():
    msg_sec = {
        "channel": "push.kline",
        "symbol": "BTC_USDT",
        "data": {
            "symbol": "BTC_USDT",
            "interval": "Min15",
            "t": 1700000100,
            "o": 64000.5,
            "h": 64120.0,
            "l": 63950.0,
            "c": 64080.25,
            "q": 1234.5,
            "a": 79000000.0,
        },
    }
    parsed = parse_mexc_ws_kline_message(msg_sec)
    assert parsed is not None
    sym, iv, candle = parsed
    assert sym == "BTC_USDT"
    assert iv == "Min15"
    assert candle == {
        "time": 1700000100,
        "open": 64000.5,
        "high": 64120.0,
        "low": 63950.0,
        "close": 64080.25,
        "volume": 1234.5,
    }

    msg_ms = {
        "channel": "push.kline",
        "symbol": "eth_usdt",
        "data": {
            "interval": "Min5",
            "t": 1700000400000,
            "o": "3200",
            "h": "3210",
            "l": "3195",
            "c": "3205",
            "vol": "555.2",
        },
    }
    parsed_ms = parse_mexc_ws_kline_message(msg_ms)
    assert parsed_ms is not None
    assert parsed_ms[0] == "ETH_USDT"
    assert parsed_ms[1] == "Min5"
    assert parsed_ms[2]["time"] == 1700000400
    assert parsed_ms[2]["volume"] == 555.2

    assert parse_mexc_ws_kline_message({"channel": "pong", "data": 123}) is None
    assert parse_mexc_ws_kline_message({"channel": "push.kline", "data": {"symbol": "BTC_USDT"}}) is None


class _FakeWebSocket:
    def __init__(self) -> None:
        self.accepted = False
        self.closed = False
        self.sent: list[dict] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_json(self, payload: dict) -> None:
        self.sent.append(payload)

    async def close(self, code: int = 1000) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_ws_manager_reference_counted_chart_subscriptions():
    mgr = WebSocketConnectionManager()
    opened: list[tuple[str, str]] = []
    closed: list[tuple[str, str]] = []

    async def on_open(sym: str, iv: str) -> None:
        opened.append((sym, iv))

    async def on_close(sym: str, iv: str) -> None:
        closed.append((sym, iv))

    mgr.set_stream_hooks(on_open=on_open, on_close=on_close)

    ws1 = _FakeWebSocket()
    ws2 = _FakeWebSocket()
    await mgr.connect(ws1)  # type: ignore[arg-type]
    await mgr.connect(ws2)  # type: ignore[arg-type]

    # First subscriber opens the upstream stream
    await mgr.subscribe_chart(ws1, "btc_usdt", "Min15")  # type: ignore[arg-type]
    assert opened == [("BTC_USDT", "Min15")]

    # Second subscriber on same stream does NOT re-open
    await mgr.subscribe_chart(ws2, "BTC_USDT", "Min15")  # type: ignore[arg-type]
    assert opened == [("BTC_USDT", "Min15")]

    # Broadcast reaches both subscribers
    candle = {"time": 1700000100, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10.0}
    sent = await mgr.broadcast_chart_kline("BTC_USDT", "Min15", candle)
    assert sent == 2
    assert ws1.sent[-1]["type"] == "chart_kline"
    assert ws2.sent[-1]["data"]["candle"]["close"] == 1.5

    # First disconnect leaves ws2 subscribed -> stream stays open
    await mgr.disconnect(ws1)  # type: ignore[arg-type]
    assert closed == []

    # Second disconnect closes upstream stream
    await mgr.disconnect(ws2)  # type: ignore[arg-type]
    assert closed == [("BTC_USDT", "Min15")]


def test_ws_events_rejects_unauthenticated(unauthenticated_api_client):
    with pytest.raises(WebSocketDisconnect) as exc_info:
        with unauthenticated_api_client.websocket_connect("/ws/events"):
            pass
    assert exc_info.value.code == 4401

    with pytest.raises(WebSocketDisconnect) as exc_info2:
        with unauthenticated_api_client.websocket_connect("/ws/events?token=invalid.jwt.token"):
            pass
    assert exc_info2.value.code == 4401


def test_ws_events_authenticated_ping_and_chart_subscription(unauthenticated_api_client, monkeypatch):
    r_login = unauthenticated_api_client.post(
        "/api/auth/login",
        json={"username": TEST_AUTH_USERNAME, "password": TEST_AUTH_PASSWORD},
    )
    assert r_login.status_code == 200
    token = r_login.json()["access_token"]

    mock_sub = AsyncMock()
    mock_unsub = AsyncMock()
    monkeypatch.setattr(mexc_public_ws_relay, "subscribe", mock_sub)
    monkeypatch.setattr(mexc_public_ws_relay, "unsubscribe", mock_unsub)
    ws_manager.set_stream_hooks(on_open=mock_sub, on_close=mock_unsub)

    with unauthenticated_api_client.websocket_connect(f"/ws/events?token={token}") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "connected"
        assert hello["data"]["username"] == TEST_AUTH_USERNAME

        ws.send_json({"action": "ping"})
        pong = ws.receive_json()
        assert pong["type"] == "pong"

        ws.send_json({"action": "subscribe_chart", "symbol": "BTC_USDT", "interval": "Min15"})
        sub_ack = ws.receive_json()
        assert sub_ack["type"] == "chart_subscribed"
        assert sub_ack["data"]["symbol"] == "BTC_USDT"
        assert sub_ack["data"]["interval"] == "Min15"
        mock_sub.assert_awaited_once_with("BTC_USDT", "Min15")

        # Invalid interval returns an error frame without dropping connection
        ws.send_json({"action": "subscribe_chart", "symbol": "BTC_USDT", "interval": "BadInterval"})
        err = ws.receive_json()
        assert err["type"] == "error"

        ws.send_json({"action": "unsubscribe_chart", "symbol": "BTC_USDT", "interval": "Min15"})

    mock_unsub.assert_awaited_with("BTC_USDT", "Min15")


def test_parse_mexc_ws_ticker_and_private_messages():
    from app.scanner.mexc_ws_private import build_mexc_ws_login_payload, parse_mexc_private_ws_message
    from app.scanner.mexc_ws_public import parse_mexc_ws_ticker_message

    parsed_ticker = parse_mexc_ws_ticker_message(
        {
            "channel": "push.ticker",
            "symbol": "BTC_USDT",
            "data": {"symbol": "BTC_USDT", "lastPrice": 64250.5},
        }
    )
    assert parsed_ticker is not None
    assert parsed_ticker[0] == "BTC_USDT"
    assert parsed_ticker[1] == 64250.5

    login_msg = build_mexc_ws_login_payload("my_api_key", "my_secret", req_time_ms=1700000000000)
    assert login_msg["method"] == "login"
    assert login_msg["param"]["apiKey"] == "my_api_key"
    assert login_msg["param"]["reqTime"] == "1700000000000"
    assert len(login_msg["param"]["signature"]) == 64

    asset_ev = parse_mexc_private_ws_message(
        {
            "channel": "push.personal.asset",
            "data": {
                "currency": "USDT",
                "availableBalance": 120.5,
                "equity": 150.0,
                "positionMargin": 29.5,
            },
        }
    )
    assert asset_ev is not None
    assert asset_ev[0] == "asset"
    assert asset_ev[1]["available_balance"] == 120.5

    order_ev = parse_mexc_private_ws_message(
        {"channel": "push.personal.order", "data": {"orderId": "12345", "state": 3}}
    )
    assert order_ev is not None
    assert order_ev[0] == "order_or_position"
    assert order_ev[1]["channel"] == "push.personal.order"


def test_mexc_settings_are_encrypted_in_db_with_no_env_fallback(api_client, db_session, monkeypatch):
    from app.config import settings
    from app.core.runtime_settings import resolve_runtime_settings
    from app.core.secrets_crypto import is_encrypted_value
    from app.models import AppSetting

    db, _, _ = db_session
    # Even if .env / settings has values, DB-only resolver must ignore them
    monkeypatch.setattr(settings, "mexc_api_key", "env_key_must_be_ignored")
    monkeypatch.setattr(settings, "mexc_api_secret", "env_secret_must_be_ignored")
    monkeypatch.setattr(settings, "mexc_trading_enabled", True)
    monkeypatch.setattr(settings, "mexc_max_risk_usdt", 999.0)
    monkeypatch.setattr(settings, "mexc_max_margin_usdt", 8888.0)
    monkeypatch.setattr(settings, "mexc_max_leverage", 99)

    rt_empty = resolve_runtime_settings(db)
    assert rt_empty["mexc_api_key"] == ""
    assert rt_empty["mexc_api_secret"] == ""
    assert rt_empty["mexc_trading_enabled"] is False
    assert rt_empty["mexc_max_risk_usdt"] == 25.0
    assert rt_empty["mexc_max_margin_usdt"] == 100.0
    assert rt_empty["mexc_max_leverage"] == 20
    assert rt_empty["tracker_mode"] == "LIVE"

    # Save via API -> encrypted in DB, masked in response, never plaintext
    r_save = api_client.post(
        "/api/scanner/settings",
        json={
            "mexc_api_key": "mx0vgl_db_key_9876",
            "mexc_api_secret": "super_secret_db_value_xyz",
            "mexc_trading_enabled": True,
            "mexc_max_risk_usdt": 35.0,
            "mexc_max_margin_usdt": 150.0,
            "mexc_max_leverage": 30,
            "tracker_mode": "INTERVAL",
            "tracker_interval_seconds": 45,
        },
    )
    assert r_save.status_code == 200
    body = r_save.json()
    assert body["has_mexc_api_key"] is True
    assert body["has_mexc_api_secret"] is True
    assert body["mexc_api_key_masked"] == "mx0v...9876"
    assert "super_secret_db_value_xyz" not in r_save.text
    assert "mx0vgl_db_key_9876" not in r_save.text
    assert body["mexc_trading_enabled"] is True
    assert body["mexc_max_risk_usdt"] == 35.0
    assert body["mexc_max_margin_usdt"] == 150.0
    assert body["mexc_max_leverage"] == 30
    assert body["tracker_mode"] == "INTERVAL"
    assert body["tracker_interval_seconds"] == 45

    # Verify DB rows are encrypted (enc:v1:...)
    db.expire_all()
    key_row = db.query(AppSetting).filter(AppSetting.key == "mexc_api_key").first()
    sec_row = db.query(AppSetting).filter(AppSetting.key == "mexc_api_secret").first()
    assert key_row is not None and is_encrypted_value(key_row.value)
    assert sec_row is not None and is_encrypted_value(sec_row.value)
    assert "super_secret_db_value_xyz" not in sec_row.value

    # Verify runtime resolver decrypts cleanly
    rt_loaded = resolve_runtime_settings(db)
    assert rt_loaded["mexc_api_key"] == "mx0vgl_db_key_9876"
    assert rt_loaded["mexc_api_secret"] == "super_secret_db_value_xyz"
    assert rt_loaded["tracker_mode"] == "INTERVAL"

    # Clear secret via API
    r_clear = api_client.post(
        "/api/scanner/settings",
        json={"clear_mexc_api_secret": True, "tracker_mode": "LIVE"},
    )
    assert r_clear.status_code == 200
    assert r_clear.json()["has_mexc_api_secret"] is False
    assert r_clear.json()["has_mexc_api_key"] is True
    assert r_clear.json()["tracker_mode"] == "LIVE"
