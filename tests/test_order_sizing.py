"""Unit and API tests for MEXC Futures order sizing calculator and /order/preview endpoint."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from app.config import settings
from app.core.order_sizing import (
    compute_order_preview,
    floor_vol_to_step,
    round_price_to_step,
)
from app.models import TradeSetup, utcnow
from app.scanner.mexc_private import MexcPrivateClient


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

MICRO_MEME_CONTRACT = {
    "symbol": "PEPE_USDT",
    "contractSize": 10000000,
    "priceUnit": 0.00000001,
    "volUnit": 1,
    "minVol": 1,
    "maxVol": 50000,
    "maxLeverage": 50,
    "makerFeeRate": 0.0001,
    "takerFeeRate": 0.0004,
}


def test_decimal_rounding_helpers_precision():
    assert round_price_to_step(65432.17, 0.1) == 65432.2
    assert round_price_to_step(0.000008437, 0.00000001) == 0.00000844
    assert floor_vol_to_step(19.99, 1) == 19.0
    assert floor_vol_to_step(0.99, 1) == 0.0


def test_risk_usdt_sizing_btc_long_limit():
    res = compute_order_preview(
        symbol="BTC_USDT",
        decision="LONG",
        setup_status="OPEN",
        setup_entry_price=60000.0,
        setup_stop_loss=59000.0,
        setup_take_profit=62000.0,
        last_price=60500.0,
        contract_detail=BTC_CONTRACT,
        sizing_mode="RISK_USDT",
        amount_usdt=10.0,
        leverage=10,
        open_type="ISOLATED",
        order_type="AUTO",
        available_balance_usdt=100.0,
    )
    assert res.can_execute is True
    assert res.order_type == "LIMIT"
    assert res.exec_entry_price == 60000.0
    # Risk $10 / SL dist $1000 = 0.01 BTC -> 0.01 / 0.0001 = 100 contracts
    assert res.vol == 100.0
    assert res.qty_coin == pytest.approx(0.01)
    assert res.notional_usdt == pytest.approx(600.0)
    assert res.estimated_margin_usdt == pytest.approx(60.0)
    assert res.effective_rr > 1.8
    assert res.errors == []


def test_margin_usdt_sizing_micro_coin_short():
    res = compute_order_preview(
        symbol="PEPE_USDT",
        decision="SHORT",
        setup_status="OPEN",
        setup_entry_price=0.00000850,
        setup_stop_loss=0.00000870,
        setup_take_profit=0.00000800,
        last_price=0.00000840,
        contract_detail=MICRO_MEME_CONTRACT,
        sizing_mode="MARGIN_USDT",
        amount_usdt=20.0,
        leverage=5,
        open_type="ISOLATED",
        order_type="LIMIT",
        available_balance_usdt=50.0,
    )
    assert res.can_execute is True
    assert res.exec_entry_price == pytest.approx(0.00000850)
    assert res.vol == 1.0  # 100 USDT / 0.0000085 / 10_000_000 = 1.176 -> floored to 1
    assert res.estimated_margin_usdt <= 20.0
    assert res.errors == []


def test_slippage_guard_blocks_market_order_when_far_from_entry():
    res = compute_order_preview(
        symbol="BTC_USDT",
        decision="LONG",
        setup_status="ENTRY_HIT",
        setup_entry_price=60000.0,
        setup_stop_loss=59000.0,
        setup_take_profit=62000.0,
        last_price=60600.0,  # +1.0% slippage > 0.5% max
        contract_detail=BTC_CONTRACT,
        sizing_mode="RISK_USDT",
        amount_usdt=10.0,
        leverage=10,
        order_type="AUTO",
        available_balance_usdt=100.0,
        max_slippage_pct=0.5,
    )
    assert res.order_type == "MARKET"
    assert res.can_execute is False
    assert any("Slippage Guard" in err for err in res.errors)


def test_hard_caps_and_insufficient_balance_block_execution():
    res = compute_order_preview(
        symbol="BTC_USDT",
        decision="LONG",
        setup_status="OPEN",
        setup_entry_price=60000.0,
        setup_stop_loss=59000.0,
        setup_take_profit=62000.0,
        last_price=60200.0,
        contract_detail=BTC_CONTRACT,
        sizing_mode="RISK_USDT",
        amount_usdt=30.0,  # exceeds max_risk_usdt=25
        leverage=25,       # exceeds max_leverage_cap=20
        available_balance_usdt=5.0,  # insufficient balance
        max_risk_usdt=25.0,
        max_margin_usdt=100.0,
        max_leverage_cap=20,
    )
    assert res.can_execute is False
    assert any("MEXC_MAX_LEVERAGE" in e for e in res.errors)
    assert any("MEXC_MAX_RISK_USDT" in e for e in res.errors)
    assert any("tidak cukup" in e for e in res.errors)


def test_api_order_preview_endpoint(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    now = utcnow()
    setup = TradeSetup(
        symbol="BTC_USDT",
        strategy_used="TREND_PULLBACK",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal("60000"),
        stop_loss=Decimal("59000"),
        take_profit=Decimal("62000"),
        risk_reward_ratio=Decimal("2.0"),
        confidence=82,
        invalidation_reason="Close below swing low",
        rationale="Pullback to EMA21",
        status="OPEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={"ltf_15m": {"atr14": 400.0}},
        ai_payload={},
    )
    db.add(setup)
    db.commit()
    db.refresh(setup)

    r_save = api_client.post(
        "/api/scanner/settings",
        json={
            "mexc_api_key": "mx0vgl1234567890abcd",
            "mexc_api_secret": "secret_abc",
            "mexc_trading_enabled": False,
        },
    )
    assert r_save.status_code == 200

    async def fake_detail(self, symbol, use_cache=True):
        return BTC_CONTRACT

    async def fake_ticker(self, symbol):
        return {"symbol": symbol, "lastPrice": 60300.0}

    async def fake_usdt(self):
        return {"currency": "USDT", "availableBalance": 80.0}

    async def fake_positions(self, symbol=None):
        return [{"symbol": "BTC_USDT", "holdVol": 1}]

    monkeypatch.setattr(MexcPrivateClient, "get_contract_detail", fake_detail)
    monkeypatch.setattr(MexcPrivateClient, "get_ticker", fake_ticker)
    monkeypatch.setattr(MexcPrivateClient, "get_usdt_asset", fake_usdt)
    monkeypatch.setattr(MexcPrivateClient, "get_open_positions", fake_positions)

    resp = api_client.post(
        f"/api/setups/{setup.id}/order/preview",
        json={
            "sizing_mode": "RISK_USDT",
            "amount_usdt": 10.0,
            "leverage": 10,
            "open_type": "ISOLATED",
            "order_type": "AUTO",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["setup_id"] == setup.id
    assert data["trading_enabled"] is False
    assert data["can_execute"] is True
    assert data["order_type"] == "LIMIT"
    assert data["vol"] == 100.0
    assert data["available_balance_usdt"] == 80.0
    assert data["existing_positions_count"] == 1
    assert data["estimated_liq_price"] is not None
    assert data["liq_before_sl"] is False
    assert any("posisi terbuka" in w for w in data["warnings"])


def test_liquidation_guard_blocks_high_leverage_when_liq_closer_than_sl():
    # Entry 60000, SL 58800 (-2.0%). At 50x Isolated (MMR 0.4%), liq ~ 60000 * (1 - 0.02 + 0.004) = 59040 > SL 58800!
    res = compute_order_preview(
        symbol="BTC_USDT",
        decision="LONG",
        setup_status="OPEN",
        setup_entry_price=60000.0,
        setup_stop_loss=58800.0,
        setup_take_profit=63000.0,
        last_price=60200.0,
        contract_detail={**BTC_CONTRACT, "maintenanceMarginRate": 0.004},
        sizing_mode="MARGIN_USDT",
        amount_usdt=2.0,
        leverage=50,
        open_type="ISOLATED",
        order_type="LIMIT",
        available_balance_usdt=10.0,
        max_leverage_cap=50,
    )
    assert res.estimated_liq_price == pytest.approx(59040.0)
    assert res.liq_before_sl is True
    assert res.suggested_safe_leverage is not None and res.suggested_safe_leverage < 50
    assert res.can_execute is False
    assert any("Liquidation Guard" in e for e in res.errors)
