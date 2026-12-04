"""Unit and API tests for MEXC Futures Private API client and /api/mexc/account."""

from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest

from app.config import settings
from app.scanner.mexc_private import (
    MexcPrivateClient,
    MexcPrivateError,
    build_signature,
    encode_json_body,
    encode_query_params,
    mask_api_key,
)


def test_mask_api_key():
    assert mask_api_key("") == ""
    assert mask_api_key("short") == "*****"
    assert mask_api_key("mx0vgl1234567890abcd") == "mx0v...abcd"


def test_encode_query_params_sorted_and_skips_none():
    qs = encode_query_params({"symbol": "BTC_USDT", "limit": 10, "empty": None, "a": "x y"})
    assert qs == "a=x%20y&limit=10&symbol=BTC_USDT"
    assert encode_query_params(None) == ""
    assert encode_query_params({"only_none": None}) == ""


def test_encode_json_body_compact():
    body = {"symbol": "DOGE_USDT", "price": 0.1, "vol": 1}
    encoded = encode_json_body(body)
    assert encoded == '{"symbol":"DOGE_USDT","price":0.1,"vol":1}'
    assert encode_json_body(None) == ""


def test_build_signature_matches_hmac_sha256():
    api_key = "test_key_123"
    api_secret = "super_secret_456"
    req_time = "1700000000000"
    param_str = '{"symbol":"BTC_USDT","vol":1}'

    expected = hmac.new(
        api_secret.encode("utf-8"),
        f"{api_key}{req_time}{param_str}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert build_signature(api_key, api_secret, req_time, param_str) == expected


@pytest.mark.asyncio
async def test_private_client_get_retries_on_510_and_signs_headers():
    attempts = 0
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts, seen_headers
        attempts += 1
        seen_headers = dict(request.headers)
        if attempts == 1:
            return httpx.Response(200, json={"success": False, "code": 510, "message": "Request frequency too fast"})
        return httpx.Response(
            200,
            json={
                "success": True,
                "code": 0,
                "data": [{"currency": "USDT", "availableBalance": 12.5, "equity": 15.0}],
            },
        )

    transport = httpx.MockTransport(handler)
    client = MexcPrivateClient(api_key="mx_test_key_1234", api_secret="mx_test_secret_9999")
    async with httpx.AsyncClient(base_url=client.base_url, transport=transport) as http_client:
        client._client = http_client
        usdt = await client.get_usdt_asset()
        client._client = None

    assert attempts == 2
    assert usdt is not None
    assert usdt["availableBalance"] == 12.5
    assert seen_headers.get("apikey") == "mx_test_key_1234"
    assert seen_headers.get("request-time")
    assert seen_headers.get("signature")


@pytest.mark.asyncio
async def test_private_client_post_never_blind_retries_and_signs_exact_body():
    attempts = 0
    captured_body = ""
    captured_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts, captured_body, captured_headers
        attempts += 1
        captured_body = request.content.decode("utf-8")
        captured_headers = dict(request.headers)
        return httpx.Response(200, json={"success": False, "code": 510, "message": "Rate limited"})

    transport = httpx.MockTransport(handler)
    client = MexcPrivateClient(api_key="mx_key_abc", api_secret="mx_secret_xyz")
    async with httpx.AsyncClient(base_url=client.base_url, transport=transport) as http_client:
        client._client = http_client
        with pytest.raises(MexcPrivateError) as exc_info:
            await client.submit_order(
                symbol="DOGE_USDT",
                price=0.05,
                vol=1,
                side=1,
                order_type=1,
                open_type=1,
                leverage=1,
                external_oid="oid_test_1",
            )
        client._client = None

    # POST must NEVER auto-retry to avoid duplicate orders
    assert attempts == 1
    assert exc_info.value.code == 510
    expected_sig = build_signature("mx_key_abc", "mx_secret_xyz", captured_headers["request-time"], captured_body)
    assert captured_headers["signature"] == expected_sig
    assert json.loads(captured_body)["externalOid"] == "oid_test_1"


def test_api_mexc_account_not_configured(api_client, monkeypatch):
    monkeypatch.setattr(settings, "mexc_api_key", "")
    monkeypatch.setattr(settings, "mexc_api_secret", "")
    monkeypatch.setattr(settings, "mexc_trading_enabled", False)

    resp = api_client.get("/api/mexc/account")
    assert resp.status_code == 200
    data = resp.json()
    assert data["configured"] is False
    assert data["connected"] is False
    assert data["trading_enabled"] is False
    assert data["api_key_masked"] == ""
    assert data["error"]


def test_api_mexc_account_connected_and_masks_key(api_client, monkeypatch):
    r_save = api_client.post(
        "/api/scanner/settings",
        json={
            "mexc_api_key": "mx0vgl1234567890abcd",
            "mexc_api_secret": "top_secret_never_leak",
            "mexc_trading_enabled": False,
        },
    )
    assert r_save.status_code == 200

    async def fake_get_usdt_asset(self):
        return {
            "currency": "USDT",
            "availableBalance": 42.75,
            "equity": 50.0,
            "positionMargin": 7.25,
            "frozenBalance": 0.0,
        }

    async def fake_get_open_positions(self, symbol=None):
        return [{"symbol": "BTC_USDT", "holdVol": 1}]

    monkeypatch.setattr(MexcPrivateClient, "get_usdt_asset", fake_get_usdt_asset)
    monkeypatch.setattr(MexcPrivateClient, "get_open_positions", fake_get_open_positions)

    resp = api_client.get("/api/mexc/account")
    assert resp.status_code == 200
    data = resp.json()
    assert data["configured"] is True
    assert data["connected"] is True
    assert data["trading_enabled"] is False
    assert data["api_key_masked"] == "mx0v...abcd"
    assert data["usdt_available"] == 42.75
    assert data["usdt_equity"] == 50.0
    assert data["usdt_position_margin"] == 7.25
    assert data["open_positions_count"] == 1
    assert "top_secret_never_leak" not in resp.text
