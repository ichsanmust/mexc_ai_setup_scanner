from datetime import timedelta
from decimal import Decimal

import pytest

from app.models import OrderExecution, TradeSetup, utcnow
from app.web import dashboard as dash_mod


def _seed_filled_setup(db, *, symbol="SOL_USDT", decision="LONG", vol=24.0, synced_hold_vol=12.0, status="PARTIAL"):
    now = utcnow()
    setup = TradeSetup(
        symbol=symbol,
        strategy_used="TREND_PULLBACK",
        decision=decision,
        market_regime="TRENDING_UP",
        entry_type="MARKET",
        entry_price=Decimal("100.0"),
        manual_entry_price=Decimal("100.0"),
        stop_loss=Decimal("95.0"),
        take_profit=Decimal("110.0"),
        risk_reward_ratio=Decimal("2.0"),
        confidence=85,
        invalidation_reason="SL tembus",
        rationale="Test setup",
        status="ENTRY_HIT",
        entry_hit_at=now,
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(setup)
    db.flush()
    order = OrderExecution(
        setup_id=setup.id,
        external_oid=f"ext_{setup.id}",
        symbol=symbol,
        side="OPEN_LONG" if decision == "LONG" else "OPEN_SHORT",
        order_type="MARKET",
        open_type="ISOLATED",
        leverage=10,
        vol=Decimal(str(vol)),
        margin_usdt=Decimal("24.0"),
        risk_usdt=Decimal("10.0"),
        entry_price=Decimal("100.0"),
        avg_fill_price=Decimal("100.0"),
        stop_loss=Decimal("95.0"),
        take_profit=Decimal("110.0"),
        mexc_order_id="mexc_ord_1",
        tp50_order_id="tp50_ord_1",
        status=status,
        filled_at=now,
        raw_response={"synced_hold_vol": synced_hold_vol},
    )
    db.add(order)
    db.commit()
    db.refresh(setup)
    db.refresh(order)
    return setup, order


class _FakeMexcCloseClient:
    def __init__(self, *, hold_vol=12.0, last_price=105.0, realised=5.5, fee=0.15):
        self.is_configured = True
        self.hold_vol = hold_vol
        self.last_price = last_price
        self.realised = realised
        self.fee = fee
        self.submitted: list[dict] = []
        self.canceled: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get_open_positions(self, symbol=None):
        if self.hold_vol <= 0:
            return []
        return [{"symbol": symbol or "SOL_USDT", "positionType": 1, "holdVol": self.hold_vol}]

    async def get_ticker(self, symbol):
        return {"symbol": symbol, "lastPrice": self.last_price}

    async def cancel_order(self, order_id):
        self.canceled.append(str(order_id))
        return {"canceled": order_id}

    async def submit_order(self, **kwargs):
        self.submitted.append(kwargs)
        return {"orderId": "close_ord_99"}

    async def get_history_positions(self, symbol, page_size=5):
        return [
            {
                "symbol": symbol,
                "positionType": 1,
                "closeAvgPrice": self.last_price,
                "realised": self.realised,
                "totalFee": self.fee,
            }
        ]


def test_order_remaining_vol_and_pct_exposed_in_setups_api(api_client, db_session):
    db, _, _ = db_session
    setup, _ = _seed_filled_setup(db, vol=24.0, synced_hold_vol=12.0, status="PARTIAL")

    resp = api_client.get("/api/setups")
    assert resp.status_code == 200
    items = resp.json()["items"]
    row = next(x for x in items if x["id"] == setup.id)
    assert row["latest_order"]["vol"] == 24.0
    assert row["latest_order"]["remaining_vol"] == 12.0
    assert row["latest_order"]["remaining_pct"] == 50.0


@pytest.mark.parametrize(
    "realised,last_price,expected_status",
    [
        (5.5, 105.0, "CLOSED_MANUAL_TP"),
        (-4.2, 97.0, "CLOSED_MANUAL_CL"),
        (0.02, 100.05, "BEP"),
    ],
)
def test_close_position_endpoint_full_closes_remaining_and_classifies_status(
    api_client, db_session, monkeypatch, realised, last_price, expected_status
):
    db, _, _ = db_session
    # Enable live trading
    r_cfg = api_client.post("/api/scanner/settings", json={"mexc_trading_enabled": True})
    assert r_cfg.status_code == 200

    setup, _ = _seed_filled_setup(db, vol=24.0, synced_hold_vol=12.0, status="PARTIAL")
    fake_client = _FakeMexcCloseClient(hold_vol=12.0, last_price=last_price, realised=realised, fee=0.15)
    monkeypatch.setattr(dash_mod, "_build_mexc_private_client", lambda rt_cfg: fake_client)

    tg_calls: list[dict] = []

    async def fake_tg_closed(rt_cfg, **kwargs):
        tg_calls.append(kwargs)
        return True

    monkeypatch.setattr(dash_mod, "notify_mexc_position_closed", fake_tg_closed)

    resp = api_client.post(f"/api/setups/{setup.id}/order/close")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "CLOSED"
    assert body["close_reason"] == "MANUAL_CLOSE"
    assert body["remaining_vol"] == 0.0
    assert body["remaining_pct"] == 0.0

    # Verify MEXC received 100% of remaining holdVol (12.0) as MARKET close long (side=4, type=5)
    assert len(fake_client.submitted) == 1
    sub = fake_client.submitted[0]
    assert sub["vol"] == 12.0
    assert sub["side"] == 4
    assert sub["order_type"] == 5
    # Pending TP50 limit order was canceled cleanly
    assert fake_client.canceled == ["tp50_ord_1"]

    db.expire_all()
    refreshed = db.get(TradeSetup, setup.id)
    assert refreshed.status == expected_status
    assert tg_calls and tg_calls[0]["new_status"] == expected_status


def _seed_open_setup(db, *, symbol="SOL_USDT", strategy="TREND_PULLBACK", decision="LONG"):
    now = utcnow()
    setup = TradeSetup(
        symbol=symbol,
        strategy_used=strategy,
        decision=decision,
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal("100.0"),
        stop_loss=Decimal("95.0"),
        take_profit=Decimal("110.0"),
        risk_reward_ratio=Decimal("2.0"),
        confidence=82,
        invalidation_reason="SL tembus",
        rationale="Test open setup",
        status="OPEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(setup)
    db.commit()
    db.refresh(setup)
    return setup


class _FakeMexcSyncClient:
    def __init__(self, *, open_positions=None, stop_orders=None, open_orders=None):
        self.is_configured = True
        self._open_positions = open_positions or []
        self._stop_orders = stop_orders or []
        self._open_orders = open_orders or []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get_open_positions(self, symbol=None):
        return self._open_positions

    async def get_stop_orders(self, symbol, is_finished=0):
        return self._stop_orders

    async def get_open_orders(self, symbol, page_size=20):
        return self._open_orders


def test_sync_from_mexc_links_open_position_and_blocks_duplicate_strategy(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    setup_a = _seed_open_setup(db, symbol="SOL_USDT", strategy="TREND_PULLBACK", decision="LONG")
    setup_b = _seed_open_setup(db, symbol="SOL_USDT", strategy="BREAKOUT_MOMENTUM", decision="LONG")

    fake = _FakeMexcSyncClient(
        open_positions=[
            {
                "symbol": "SOL_USDT",
                "positionType": 1,
                "holdVol": 30,
                "openAvgPrice": 100.25,
                "leverage": 10,
                "openType": 1,
                "im": 30.5,
                "positionId": "777888",
            }
        ],
        stop_orders=[
            {"id": "so_99", "positionType": 1, "stopLossPrice": 95.5, "takeProfitPrice": 111.0}
        ],
    )
    monkeypatch.setattr(dash_mod, "_build_mexc_private_client", lambda rt_cfg: fake)

    # Link to Setup A (works even without skipping Setup B!)
    res_a = api_client.post(f"/api/setups/{setup_a.id}/order/sync")
    assert res_a.status_code == 200
    body = res_a.json()
    assert body["status"] == "FILLED"
    assert body["vol"] == 30.0
    assert body["remaining_vol"] == 30.0
    assert body["remaining_pct"] == 100.0
    assert body["avg_fill_price"] == 100.25
    assert body["stop_loss"] == 95.5
    assert body["take_profit"] == 111.0

    db.expire_all()
    assert db.get(TradeSetup, setup_a.id).status == "ENTRY_HIT"

    # Trying to link the same MEXC position to Setup B is blocked with 409 Conflict
    res_b = api_client.post(f"/api/setups/{setup_b.id}/order/sync")
    assert res_b.status_code == 409


def test_sync_from_mexc_links_pending_limit_order_and_404_when_none(api_client, db_session, monkeypatch):
    db, _, _ = db_session
    setup_a = _seed_open_setup(db, symbol="ETH_USDT", strategy="TREND_PULLBACK", decision="SHORT")
    setup_b = _seed_open_setup(db, symbol="BTC_USDT", strategy="TREND_PULLBACK", decision="LONG")

    fake_pending = _FakeMexcSyncClient(
        open_positions=[],
        open_orders=[
            {
                "orderId": "ord_limit_555",
                "symbol": "ETH_USDT",
                "side": 3,  # OPEN_SHORT
                "vol": 15,
                "price": 3200.0,
                "leverage": 5,
                "openType": 1,
                "orderMargin": 48.0,
            }
        ],
    )
    monkeypatch.setattr(dash_mod, "_build_mexc_private_client", lambda rt_cfg: fake_pending)

    res = api_client.post(f"/api/setups/{setup_a.id}/order/sync")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "LIMIT_PENDING"
    assert body["mexc_order_id"] == "ord_limit_555"
    assert body["vol"] == 15.0
    assert body["entry_price"] == 3200.0

    # Nothing on MEXC for BTC_USDT LONG -> 404
    fake_empty = _FakeMexcSyncClient(open_positions=[], open_orders=[])
    monkeypatch.setattr(dash_mod, "_build_mexc_private_client", lambda rt_cfg: fake_empty)
    res_404 = api_client.post(f"/api/setups/{setup_b.id}/order/sync")
    assert res_404.status_code == 404


def test_mexc_private_enabled_master_toggle_blocks_all_private_calls_and_forces_trading_off(api_client):
    # Save MEXC API key + secret, but turn mexc_private_enabled OFF (even while passing mexc_trading_enabled=True)
    r_off = api_client.post(
        "/api/scanner/settings",
        json={
            "mexc_api_key": "mx0testkey123456",
            "mexc_api_secret": "mx0testsecret123456",
            "mexc_private_enabled": False,
            "mexc_trading_enabled": True,
        },
    )
    assert r_off.status_code == 200
    body = r_off.json()
    assert body["has_mexc_api_key"] is True
    assert body["mexc_private_enabled"] is False
    assert body["mexc_trading_enabled"] is False

    # GET /api/mexc/account must NOT connect to MEXC and must report configured=False & trading_enabled=False
    acc = api_client.get("/api/mexc/account")
    assert acc.status_code == 200
    ab = acc.json()
    assert ab["configured"] is False
    assert ab["connected"] is False
    assert ab["trading_enabled"] is False
    assert "dinonaktifkan" in (ab.get("error") or "").lower()

    # Turning mexc_private_enabled ON while keeping mexc_trading_enabled OFF (read-only Dry-Run)
    r_on = api_client.post(
        "/api/scanner/settings",
        json={"mexc_private_enabled": True, "mexc_trading_enabled": False},
    )
    assert r_on.status_code == 200
    assert r_on.json()["mexc_private_enabled"] is True
    assert r_on.json()["mexc_trading_enabled"] is False
