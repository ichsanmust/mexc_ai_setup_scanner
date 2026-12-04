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
