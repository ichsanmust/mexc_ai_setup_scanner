"""API tests for MEXC Futures live order execution, cancel, anti-double-order, and SL->BEP sync."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from app.config import settings
from app.core.secrets_crypto import encrypt_secret
from app.models import AppSetting, OrderExecution, TradeSetup, utcnow
from app.scanner.mexc_private import MexcPrivateClient
from app.web import dashboard

BTC_CONTRACT = {
    "symbol": "BTC_USDT",
    "contractSize": 0.0001,
    "priceUnit": 0.1,
    "volUnit": 1,
    "minVol": 1,
    "maxVol": 100000,
    "maxLeverage": 125,
    "makerFeeRate": 0.0001,
    "takerFeeRate": 0.0004,
}


def _create_setup(db, status: str = "OPEN", entry: str = "60000", sl: str = "59000", tp: str = "62000") -> TradeSetup:
    now = utcnow()
    setup = TradeSetup(
        symbol="BTC_USDT",
        strategy_used="TREND_PULLBACK",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal(entry),
        stop_loss=Decimal(sl),
        take_profit=Decimal(tp),
        risk_reward_ratio=Decimal("2.0"),
        confidence=82,
        invalidation_reason="Close below swing low",
        rationale="Pullback to EMA21",
        status=status,
        expires_at=now + timedelta(hours=12),
        features_snapshot={"ltf_15m": {"atr14": 500.0}},
        ai_payload={},
    )
    db.add(setup)
    db.commit()
    db.refresh(setup)
    return setup


def _set_db_mexc_settings(
    db,
    *,
    api_key: str = "mx0vgl1234567890abcd",
    api_secret: str = "secret_abc",
    trading_enabled: bool = True,
):
    pairs = {
        "mexc_api_key": encrypt_secret(db, api_key) if api_key else "",
        "mexc_api_secret": encrypt_secret(db, api_secret) if api_secret else "",
        "mexc_trading_enabled": "true" if trading_enabled else "false",
    }
    for k, v in pairs.items():
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()


def _patch_common_mexc(monkeypatch, *, db=None, last_price: float = 60200.0, balance: float = 100.0):
    if db is not None:
        _set_db_mexc_settings(db, trading_enabled=True)

    async def fake_detail(self, symbol, use_cache=True):
        return BTC_CONTRACT

    async def fake_ticker(self, symbol):
        return {"symbol": symbol, "lastPrice": last_price}

    async def fake_usdt(self):
        return {"currency": "USDT", "availableBalance": balance}

    async def fake_positions(self, symbol=None):
        return []

    async def fake_change_lev(self, symbol, leverage, open_type, position_type=None):
        return {"ok": True}

    monkeypatch.setattr(MexcPrivateClient, "get_contract_detail", fake_detail)
    monkeypatch.setattr(MexcPrivateClient, "get_ticker", fake_ticker)
    monkeypatch.setattr(MexcPrivateClient, "get_usdt_asset", fake_usdt)
    monkeypatch.setattr(MexcPrivateClient, "get_open_positions", fake_positions)
    monkeypatch.setattr(MexcPrivateClient, "change_leverage", fake_change_lev)


def test_order_blocked_when_trading_disabled(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    setup = _create_setup(db)
    _set_db_mexc_settings(db, trading_enabled=False)

    resp = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "confirm_execute": True,
        },
    )
    assert resp.status_code == 403
    assert "nonaktif" in resp.json()["detail"].lower()

    cancel_resp = api_client.post(f"/api/setups/{setup.id}/order/cancel")
    assert cancel_resp.status_code == 403


def test_order_requires_explicit_confirmation(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    setup = _create_setup(db)
    _set_db_mexc_settings(db, trading_enabled=True)

    resp = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "confirm_execute": False,
        },
    )
    assert resp.status_code == 400
    assert "confirm_execute=true" in resp.json()["detail"]


def test_limit_order_lifecycle_anti_double_order_and_cancel(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    setup = _create_setup(db, status="OPEN")
    _patch_common_mexc(monkeypatch, db=db, last_price=60300.0)

    async def fake_submit(self, **kwargs):
        return "882581401781174784"

    async def fake_get_order(self, order_id):
        return {"orderId": order_id, "state": 2, "dealAvgPrice": 0.0}  # 2 = unfilled

    async def fake_cancel(self, order_ids):
        return [{"orderId": order_ids, "errorCode": 0, "errorMsg": "success"}]

    monkeypatch.setattr(MexcPrivateClient, "submit_order", fake_submit)
    monkeypatch.setattr(MexcPrivateClient, "get_order", fake_get_order)
    monkeypatch.setattr(MexcPrivateClient, "cancel_order", fake_cancel)

    # 1. Submit LIMIT order
    resp = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "order_type": "AUTO",
            "confirm_execute": True,
        },
    )
    assert resp.status_code == 200, resp.text
    order_data = resp.json()
    assert order_data["status"] == "LIMIT_PENDING"
    assert order_data["order_type"] == "LIMIT"
    assert order_data["mexc_order_id"] == "882581401781174784"
    assert order_data["vol"] == 100.0

    # Setup stays OPEN and exposes latest_order
    detail = api_client.get(f"/api/setups/{setup.id}").json()
    assert detail["status"] == "OPEN"
    assert detail["latest_order"]["status"] == "LIMIT_PENDING"

    # 2. Anti-double-order blocks duplicate submission
    dup = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "confirm_execute": True,
        },
    )
    assert dup.status_code == 409

    # 3. Cancel pending order
    cancel_resp = api_client.post(f"/api/setups/{setup.id}/order/cancel")
    assert cancel_resp.status_code == 200, cancel_resp.text
    assert cancel_resp.json()["status"] == "CANCELED"


def test_market_order_filled_syncs_actual_entry_and_sl_bep_syncs_mexc(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    setup = _create_setup(db, status="ENTRY_HIT")
    _patch_common_mexc(monkeypatch, db=db, last_price=60050.0)

    async def fake_submit(self, **kwargs):
        return "991122334455"

    async def fake_get_order(self, order_id):
        return {"orderId": order_id, "state": 3, "dealAvgPrice": 60048.5}  # 3 = completed/filled

    monkeypatch.setattr(MexcPrivateClient, "submit_order", fake_submit)
    monkeypatch.setattr(MexcPrivateClient, "get_order", fake_get_order)

    resp = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "order_type": "AUTO",
            "confirm_execute": True,
        },
    )
    assert resp.status_code == 200, resp.text
    order_data = resp.json()
    assert order_data["status"] == "FILLED"
    assert order_data["avg_fill_price"] == 60048.5

    detail = api_client.get(f"/api/setups/{setup.id}").json()
    assert detail["status"] == "ENTRY_HIT"
    assert detail["manual_entry_price"] == 60048.5

    # Now test SL -> BEP sync to MEXC stop order
    called_change: dict = {}

    async def fake_live_price(symbol, db=None):
        return 61100.0  # in profit

    async def fake_stop_orders(self, symbol, is_finished=0):
        return [{"id": "777888999", "symbol": symbol}]

    async def fake_change_stop(self, *, stop_order_id, stop_loss_price=None, take_profit_price=None):
        called_change["stop_order_id"] = stop_order_id
        called_change["stop_loss_price"] = stop_loss_price
        called_change["take_profit_price"] = take_profit_price
        return {"ok": True}

    monkeypatch.setattr(dashboard, "_fetch_symbol_live_price", fake_live_price)
    monkeypatch.setattr(MexcPrivateClient, "get_stop_orders", fake_stop_orders)
    monkeypatch.setattr(MexcPrivateClient, "change_stop_order_price", fake_change_stop)

    bep_resp = api_client.patch(
        f"/api/setups/{setup.id}/status",
        json={"status": "MOVE_SL_BEP", "sl_bep_price": 60050.0},
    )
    assert bep_resp.status_code == 200, bep_resp.text
    assert bep_resp.json()["sl_bep_price"] == 60050.0
    assert called_change["stop_order_id"] == "777888999"
    assert called_change["stop_loss_price"] == 60050.0


def test_market_order_with_auto_tp50_bep_places_limit_close_50pct_on_mexc(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    setup = _create_setup(db, status="ENTRY_HIT")
    _patch_common_mexc(monkeypatch, db=db, last_price=60050.0)

    submitted_calls: list[dict] = []

    async def fake_submit(self, **kwargs):
        submitted_calls.append(kwargs)
        return "main_order_1" if len(submitted_calls) == 1 else "tp50_limit_order_2"

    async def fake_get_order(self, order_id):
        return {"orderId": order_id, "state": 3, "dealAvgPrice": 60050.0}

    monkeypatch.setattr(MexcPrivateClient, "submit_order", fake_submit)
    monkeypatch.setattr(MexcPrivateClient, "get_order", fake_get_order)

    resp = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "order_type": "AUTO",
            "confirm_execute": True,
            "auto_tp50_bep": True,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["auto_tp50_bep"] is True
    assert data["tp50_order_id"] == "tp50_limit_order_2"
    assert data["tp50_target_price"] == pytest.approx(61025.0)
    assert len(submitted_calls) == 2
    # Second call is LIMIT Close Long (side=4, order_type=1) for half of vol (95 -> 47 or 100 -> 50)
    assert submitted_calls[1]["side"] == 4
    assert submitted_calls[1]["order_type"] == 1
    assert submitted_calls[1]["price"] == pytest.approx(61025.0)
    assert submitted_calls[1]["vol"] == float(int(data["vol"] // 2))


def test_tp50_limit_failure_disables_auto_bep_instead_of_moving_full_position(api_client, db_session, monkeypatch):
    """Tanpa Limit Partial TP, SL tidak boleh digeser ke BEP untuk 100% posisi (aksi yang ditolak replay)."""
    db, _, _ = db_session
    setup = _create_setup(db, status="ENTRY_HIT")
    _patch_common_mexc(monkeypatch, db=db, last_price=60050.0)

    submitted_calls: list[dict] = []

    async def fake_submit(self, **kwargs):
        submitted_calls.append(kwargs)
        if len(submitted_calls) == 1:
            return "main_order_1"
        raise RuntimeError("limit rejected")

    async def fake_get_order(self, order_id):
        return {"orderId": order_id, "state": 3, "dealAvgPrice": 60050.0}

    monkeypatch.setattr(MexcPrivateClient, "submit_order", fake_submit)
    monkeypatch.setattr(MexcPrivateClient, "get_order", fake_get_order)

    resp = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "order_type": "AUTO",
            "confirm_execute": True,
            "auto_tp50_mode": "TP50_AND_BEP",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["auto_tp50_mode"] == "NONE"
    assert data["auto_tp50_bep"] is False
    assert data["tp50_target_price"] is None
    assert len(submitted_calls) == 2


def test_sl_bep_only_mode_is_rejected_for_new_orders(api_client, db_session, monkeypatch):
    """Opsi "Auto SL→BEP saja" dihapus: replay menunjukkan SL→BEP tanpa partial menurunkan hasil."""
    db, _, _ = db_session
    setup = _create_setup(db, status="ENTRY_HIT")
    _patch_common_mexc(monkeypatch, db=db, last_price=60050.0)

    submitted_calls: list[dict] = []

    async def fake_submit(self, **kwargs):
        submitted_calls.append(kwargs)
        return "main_order_sl_bep_only"

    monkeypatch.setattr(MexcPrivateClient, "submit_order", fake_submit)

    resp = api_client.post(
        f"/api/setups/{setup.id}/order",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "order_type": "AUTO",
            "confirm_execute": True,
            "auto_tp50_mode": "SL_BEP_ONLY",
        },
    )
    assert resp.status_code == 422, resp.text
    assert submitted_calls == []
