"""Unit tests for MEXC order & position synchronization in app/core/tracker.py."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from app.core.tracker import check_open_setups
from app.models import OrderExecution, TradeSetup, utcnow


class FakePublicClient:
    def __init__(self, tickers: dict[str, dict]):
        self._tickers = tickers

    async def get_all_tickers(self):
        return self._tickers

    async def get_kline(self, symbol: str, interval: str = "Min1", limit: int = 60):
        return []


class FakePrivateClient:
    is_configured = True

    def __init__(self, *, orders=None, open_positions=None, history_positions=None, stop_orders=None):
        self._orders = orders or {}
        self._open_positions = open_positions or []
        self._history_positions = history_positions or {}
        self._stop_orders = stop_orders or {}
        self.submitted_orders: list[dict] = []
        self.changed_stops: list[dict] = []
        self.canceled_orders: list[str] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return None

    async def get_order(self, order_id: str):
        return self._orders.get(order_id, {})

    async def get_open_positions(self, symbol: str | None = None):
        return list(self._open_positions)

    async def get_history_positions(self, symbol: str, page_size: int = 20):
        return list(self._history_positions.get(symbol, []))

    async def get_stop_orders(self, symbol: str, is_finished: int = 0):
        return list(self._stop_orders.get(symbol, []))

    async def get_contract_detail(self, symbol: str, use_cache: bool = True):
        return {"symbol": symbol, "priceUnit": 0.1, "volUnit": 1, "minVol": 1}

    async def submit_order(self, **kwargs):
        self.submitted_orders.append(kwargs)
        return "tp50_auto_999"

    async def change_stop_order_price(self, **kwargs):
        self.changed_stops.append(kwargs)
        return {"ok": True}

    async def cancel_order(self, order_ids):
        self.canceled_orders.append(str(order_ids))
        return {"ok": True}



def _enable_mexc_trading(db):
    from app.models import AppSetting

    row = db.query(AppSetting).filter(AppSetting.key == "mexc_trading_enabled").first()
    if row:
        row.value = "true"
    else:
        db.add(AppSetting(key="mexc_trading_enabled", value="true"))

def _make_setup_with_order(db, *, setup_status="OPEN", order_status="LIMIT_PENDING", sl_bep=None):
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
        confidence=85,
        invalidation_reason="r",
        rationale="r",
        status=setup_status,
        sl_bep_price=Decimal(str(sl_bep)) if sl_bep is not None else None,
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(setup)
    db.flush()
    order = OrderExecution(
        setup_id=setup.id,
        external_oid=f"oid_{setup.id}_{order_status}",
        symbol="BTC_USDT",
        side="OPEN_LONG",
        order_type="LIMIT",
        open_type="ISOLATED",
        leverage=10,
        vol=Decimal("100"),
        margin_usdt=Decimal("60"),
        risk_usdt=Decimal("10"),
        entry_price=Decimal("60000"),
        avg_fill_price=Decimal("60010") if order_status == "FILLED" else None,
        stop_loss=Decimal("59000"),
        take_profit=Decimal("62000"),
        mexc_order_id="mexc_1001",
        status=order_status,
        filled_at=now if order_status == "FILLED" else None,
    )
    db.add(order)
    db.commit()
    db.refresh(setup)
    db.refresh(order)
    return setup, order


@pytest.mark.asyncio
async def test_tracker_syncs_limit_pending_to_filled_and_updates_actual_entry(db_session):
    db, _, _ = db_session
    setup, order = _make_setup_with_order(db, setup_status="OPEN", order_status="LIMIT_PENDING")

    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "60150"}})
    priv = FakePrivateClient(orders={"mexc_1001": {"orderId": "mexc_1001", "state": 3, "dealAvgPrice": 59995.5}})

    stats = await check_open_setups(db, pub, private_client=priv)
    db.refresh(setup)
    db.refresh(order)

    assert stats["entry_hit"] == 1
    assert order.status == "FILLED"
    assert float(order.avg_fill_price) == 59995.5
    assert setup.status == "ENTRY_HIT"
    assert float(setup.manual_entry_price) == 59995.5
    assert setup.entry_hit_at is not None


@pytest.mark.asyncio
async def test_tracker_updates_unrealized_pnl_and_tp50_for_open_mexc_position(db_session):
    db, _, _ = db_session
    setup, order = _make_setup_with_order(db, setup_status="ENTRY_HIT", order_status="FILLED")

    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "61100"}})  # > 50% toward TP 62000
    priv = FakePrivateClient(
        open_positions=[{"symbol": "BTC_USDT", "positionType": 1, "holdVol": 100}]
    )

    stats = await check_open_setups(db, pub, private_client=priv)
    db.refresh(setup)
    db.refresh(order)

    assert stats["tp50_hit"] == 1
    assert order.status == "FILLED"
    assert setup.status == "ENTRY_HIT"
    assert setup.unrealized_pnl_pct is not None and float(setup.unrealized_pnl_pct) > 50.0
    assert setup.tp50_hit_at is not None


@pytest.mark.asyncio
async def test_tracker_auto_closes_setup_to_hit_tp_with_realized_pnl_and_fee(db_session):
    db, _, _ = db_session
    setup, order = _make_setup_with_order(db, setup_status="ENTRY_HIT", order_status="FILLED")

    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "62100"}})
    priv = FakePrivateClient(
        open_positions=[],
        history_positions={
            "BTC_USDT": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "closeAvgPrice": 62005.0,
                    "realised": 19.85,
                    "totalFee": -0.35,
                }
            ]
        },
    )

    stats = await check_open_setups(db, pub, private_client=priv)
    db.refresh(setup)
    db.refresh(order)

    assert stats["hit_tp"] == 1
    assert order.status == "CLOSED"
    assert order.close_reason == "TP_HIT"
    assert float(order.avg_close_price) == 62005.0
    assert float(order.realized_pnl_usdt) == 19.85
    assert float(order.fee_usdt) == 0.35
    assert setup.status == "HIT_TP"
    assert float(setup.resolved_price) == 62005.0
    assert setup.unrealized_pnl_pct is None


@pytest.mark.asyncio
async def test_tracker_auto_closes_setup_to_bep_when_closed_near_sl_bep(db_session):
    db, _, _ = db_session
    setup, order = _make_setup_with_order(db, setup_status="ENTRY_HIT", order_status="FILLED", sl_bep=60015.0)

    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "59950"}})
    priv = FakePrivateClient(
        open_positions=[],
        history_positions={
            "BTC_USDT": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "closeAvgPrice": 60014.0,
                    "realised": 0.01,
                    "totalFee": -0.20,
                }
            ]
        },
    )

    stats = await check_open_setups(db, pub, private_client=priv)
    db.refresh(setup)
    db.refresh(order)

    assert stats["hit_bep"] == 1
    assert order.status == "CLOSED"
    assert order.close_reason == "BEP_HIT"
    assert setup.status == "BEP"


@pytest.mark.asyncio
async def test_tracker_detects_partial_tp_and_sl_bep_moved_in_mexc_app(db_session):
    db, _, _ = db_session
    setup, order = _make_setup_with_order(db, setup_status="ENTRY_HIT", order_status="FILLED")

    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "61200"}})
    # User took 50% partial TP in MEXC app (holdVol 100 -> 50) and moved SL to BEP (60015)
    priv = FakePrivateClient(
        open_positions=[{"symbol": "BTC_USDT", "positionType": 1, "holdVol": 50}],
        stop_orders={"BTC_USDT": [{"id": "so_555", "positionType": 1, "stopLossPrice": 60015.0}]},
    )

    await check_open_setups(db, pub, private_client=priv)
    db.refresh(setup)
    db.refresh(order)

    assert order.status == "PARTIAL"
    assert order.mexc_stop_order_id == "so_555"
    assert float(setup.sl_bep_price) == 60015.0
    assert setup.sl_bep_at is not None
    events = [h.get("event") for h in (setup.status_history or [])]
    assert "MEXC_PARTIAL_CLOSE" in events
    assert "SL_MOVED_TO_BEP" in events

    # Second cycle with same holdVol=50 & same SL=60015 should NOT duplicate events
    await check_open_setups(db, pub, private_client=priv)
    db.refresh(setup)
    events_after = [h.get("event") for h in (setup.status_history or [])]
    assert events_after.count("MEXC_PARTIAL_CLOSE") == 1
    assert events_after.count("SL_MOVED_TO_BEP") == 1


@pytest.mark.asyncio
async def test_tracker_opsi_b_places_tp50_limit_on_fill_and_auto_moves_sl_to_bep(db_session, monkeypatch):
    from app.models import AppSetting

    db, _, _ = db_session
    _enable_mexc_trading(db)
    db.commit()
    setup, order = _make_setup_with_order(db, setup_status="OPEN", order_status="LIMIT_PENDING")
    order.auto_tp50_bep = True
    db.commit()

    # Step 1: LIMIT entry fills -> tracker automatically places Limit Close 50% at 61000.0 (50 contracts)
    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "60100"}})
    priv = FakePrivateClient(orders={"mexc_1001": {"orderId": "mexc_1001", "state": 3, "dealAvgPrice": 60000.0}})
    await check_open_setups(db, pub, private_client=priv)
    db.refresh(order)
    assert order.status == "FILLED"
    assert order.tp50_order_id == "tp50_auto_999"
    assert float(order.tp50_target_price) == pytest.approx(61000.0)
    assert len(priv.submitted_orders) == 1
    assert priv.submitted_orders[0]["side"] == 4  # Close Long
    assert priv.submitted_orders[0]["vol"] == 50.0

    # Step 2: TP 50% Limit order fills in MEXC (holdVol drops 100 -> 50) -> tracker moves SL to BEP (+0.1% = 60060.0)
    pub2 = FakePublicClient({"BTC_USDT": {"lastPrice": "61050"}})
    priv2 = FakePrivateClient(
        open_positions=[{"symbol": "BTC_USDT", "positionType": 1, "holdVol": 50}],
        stop_orders={"BTC_USDT": [{"id": "so_888", "positionType": 1, "stopLossPrice": 59000.0}]},
    )
    await check_open_setups(db, pub2, private_client=priv2)
    db.refresh(setup)
    db.refresh(order)

    assert order.auto_tp50_executed_at is not None
    assert len(priv2.changed_stops) == 1
    assert priv2.changed_stops[0]["stop_order_id"] == "so_888"
    assert priv2.changed_stops[0]["stop_loss_price"] == pytest.approx(60060.0)
    assert float(setup.sl_bep_price) == pytest.approx(60060.0)

    # Step 3: Next cycle must NOT call change_stop_order_price again (idempotent)
    await check_open_setups(db, pub2, private_client=priv2)
    assert len(priv2.changed_stops) == 1


@pytest.mark.asyncio
async def test_tracker_sl_bep_only_never_places_limit_tp50_and_moves_sl_to_bep_on_target(db_session, monkeypatch):
    from app.models import AppSetting

    db, _, _ = db_session
    _enable_mexc_trading(db)
    db.commit()
    setup, order = _make_setup_with_order(db, setup_status="OPEN", order_status="LIMIT_PENDING")
    order.auto_tp50_bep = True
    order.auto_tp50_mode = "SL_BEP_ONLY"
    db.commit()

    # Step 1: LIMIT entry fills -> NO Limit Close 50% order submitted, only target price armed
    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "60100"}})
    priv = FakePrivateClient(orders={"mexc_1001": {"orderId": "mexc_1001", "state": 3, "dealAvgPrice": 60000.0}})
    await check_open_setups(db, pub, private_client=priv)
    db.refresh(order)
    assert order.status == "FILLED"
    assert order.tp50_order_id is None
    assert float(order.tp50_target_price) == pytest.approx(61000.0)
    assert len(priv.submitted_orders) == 0

    # Step 2: Live price reaches 61050 (>= 61000 target) -> tracker moves SL to BEP (+0.1% = 60060.0)
    pub2 = FakePublicClient({"BTC_USDT": {"lastPrice": "61050"}})
    priv2 = FakePrivateClient(
        open_positions=[{"symbol": "BTC_USDT", "positionType": 1, "holdVol": 100}],
        stop_orders={"BTC_USDT": [{"id": "so_777", "positionType": 1, "stopLossPrice": 59000.0}]},
    )
    await check_open_setups(db, pub2, private_client=priv2)
    db.refresh(setup)
    db.refresh(order)

    assert order.auto_tp50_executed_at is not None
    assert len(priv2.changed_stops) == 1
    assert priv2.changed_stops[0]["stop_order_id"] == "so_777"
    assert priv2.changed_stops[0]["stop_loss_price"] == pytest.approx(60060.0)
    assert float(setup.sl_bep_price) == pytest.approx(60060.0)


def test_compute_mexc_position_pnl_long_and_short():
    from app.core.tracker import compute_mexc_position_pnl

    # LONG losing position matching MEXC UI formula:
    # entry=60000, fair=59879.3, vol=10, contractSize=0.0001 -> qty=0.001 BTC -> upnl=-0.1207 USDT
    # margin=1.8994 USDT -> ROE = -0.1207 / 1.8994 * 100 = -6.3546%
    upnl, roe = compute_mexc_position_pnl(
        side="OPEN_LONG",
        hold_vol=10.0,
        entry_price=60000.0,
        fair_price=59879.3,
        contract_size=0.0001,
        margin_usdt=1.8994,
    )
    assert upnl == pytest.approx(-0.1207, abs=1e-6)
    assert roe == pytest.approx(-6.3546, abs=1e-3)

    # SHORT winning position
    upnl_s, roe_s = compute_mexc_position_pnl(
        side="OPEN_SHORT",
        hold_vol=10.0,
        entry_price=60000.0,
        fair_price=59985.0,
        contract_size=0.0001,
        margin_usdt=1.2442,
    )
    assert upnl_s == pytest.approx(0.0150, abs=1e-6)
    assert roe_s == pytest.approx(1.2056, abs=1e-3)


@pytest.mark.asyncio
async def test_tracker_syncs_mexc_margin_unrealized_and_realized_pnl(db_session):
    from app.schemas import OrderExecutionOut

    db, _, _ = db_session
    setup, order = _make_setup_with_order(db, setup_status="ENTRY_HIT", order_status="FILLED")

    # Fake contract detail with contractSize=0.0001
    pub = FakePublicClient({"BTC_USDT": {"lastPrice": "60500", "fairPrice": "60510"}})
    priv = FakePrivateClient(
        open_positions=[
            {
                "symbol": "BTC_USDT",
                "positionType": 1,
                "holdVol": 100,
                "holdAvgPrice": 60010.0,
                "im": 60.5,
                "realised": -0.0298,
            }
        ]
    )

    async def _detail(symbol: str, use_cache: bool = True):
        return {"symbol": symbol, "priceUnit": 0.1, "volUnit": 1, "minVol": 1, "contractSize": 0.0001}

    priv.get_contract_detail = _detail

    await check_open_setups(db, pub, private_client=priv)
    db.refresh(order)

    # qty_coin = 100 * 0.0001 = 0.01 BTC; fairPrice - holdAvgPrice = 60510 - 60010 = 500 -> upnl = +5.0 USDT
    # ROE = 5.0 / 60.5 * 100 = 8.2645%
    out = OrderExecutionOut.model_validate(order)
    assert out.contract_size == pytest.approx(0.0001)
    assert out.live_margin_usdt == pytest.approx(60.5)
    assert out.live_realized_pnl_usdt == pytest.approx(-0.0298)
    assert out.live_unrealized_pnl_usdt == pytest.approx(5.0)
    assert out.live_unrealized_roe_pct == pytest.approx(8.2645, abs=1e-3)
    assert out.live_fair_price == pytest.approx(60510.0)

    # When position closes, unrealized PNL is cleared and live_realized_pnl_usdt uses realized_pnl_usdt
    priv_closed = FakePrivateClient(
        open_positions=[],
        history_positions={
            "BTC_USDT": [
                {
                    "symbol": "BTC_USDT",
                    "positionType": 1,
                    "closeAvgPrice": 62005.0,
                    "realised": 19.85,
                    "totalFee": -0.35,
                }
            ]
        },
    )
    await check_open_setups(db, pub, private_client=priv_closed)
    db.refresh(order)
    out_closed = OrderExecutionOut.model_validate(order)
    assert out_closed.status == "CLOSED"
    assert out_closed.live_unrealized_pnl_usdt is None
    assert out_closed.live_unrealized_roe_pct is None
    assert out_closed.live_realized_pnl_usdt == pytest.approx(19.85)
