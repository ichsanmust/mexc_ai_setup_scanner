"""Comprehensive unit & API tests for Automation Phase 2 (PaperBroker, ExecutionRouter, Idempotency, Virtual Equity)."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app.automation import (
    ExecutionRouter,
    PaperBroker,
    build_portfolio_state,
    update_automation_config,
)
from app.models import AIDecisionLog, PaperOrder, PaperPosition, TradeSetup


def _enable_paper(db, **overrides):
    base = {
        "enabled": True,
        "mode": "PAPER",
        "max_open_positions": 3,
        "max_same_direction": 2,
        "max_daily_loss_pct": 5.0,
        "max_risk_per_trade_pct": 2.0,
        "min_entry_confidence": 75,
        "min_hold_minutes": 15,
        "position_action_cooldown_minutes": 10,
        "paper_initial_balance_usdt": 1000.0,
        "paper_maker_fee_pct": 0.0,
        "paper_taker_fee_pct": 0.02,
        "paper_slippage_pct": 0.05,
        "paper_default_leverage": 5,
    }
    base.update(overrides)
    return update_automation_config(db, base)


def test_paper_broker_market_fill_fee_slippage_and_tp_hit(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 0, 0)
    cfg = _enable_paper(db)

    pos, created = PaperBroker.open_position(
        db,
        cfg,
        symbol="SOL_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        risk_usdt=10.0,  # qty = 10 / 5 = 2.0 SOL
        current_price=100.0,
        idempotency_key="paper-market-1",
        now=now,
    )
    assert created is True
    assert pos.status == "OPEN"
    assert float(pos.initial_qty) == pytest.approx(2.0)
    # Slippage 0.05% adverse on LONG open -> 100.05
    assert float(pos.avg_entry_price) == pytest.approx(100.05)
    assert float(pos.total_fee_usdt) > 0.0

    # Idempotent retry must NOT create a duplicate position
    pos_dup, created_dup = PaperBroker.open_position(
        db,
        cfg,
        symbol="SOL_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        risk_usdt=10.0,
        idempotency_key="paper-market-1",
        now=now,
    )
    assert created_dup is False
    assert pos_dup.id == pos.id

    # Mark price rises to 105 -> unrealized PnL positive
    tick_mid = PaperBroker.evaluate_price_tick(db, cfg, "SOL_USDT", 105.0, now=now + timedelta(minutes=10))
    assert tick_mid["updated"] == 1
    db.refresh(pos)
    assert float(pos.unrealized_pnl_usdt) == pytest.approx((105.0 - 100.05) * 2.0, abs=1e-3)

    # TP hit at 110 -> closes with HIT_TP and updates virtual equity
    tick_tp = PaperBroker.evaluate_price_tick(
        db, cfg, "SOL_USDT", 110.0, high=110.5, low=106.0, now=now + timedelta(minutes=30)
    )
    assert tick_tp["hit_tp"] == 1
    db.refresh(pos)
    assert pos.status == "CLOSED"
    assert pos.close_reason == "HIT_TP"
    assert float(pos.realized_pnl_usdt) > 19.0  # ~20 USDT gross minus tiny slippage & fee

    summary = PaperBroker.compute_account_summary(db, cfg)
    assert summary["closed_trades_count"] == 1
    assert summary["wins"] == 1
    assert summary["winrate_pct"] == 100.0
    assert summary["equity_usdt"] > 1019.0


def test_paper_broker_limit_pending_fill_partial_move_sl_and_bep(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 0, 0)
    cfg = _enable_paper(db)

    # LIMIT LONG at 100 while current_price is 102 -> PENDING
    pos, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="ETH_USDT",
        direction="LONG",
        entry_type="LIMIT",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=115.0,
        risk_usdt=10.0,  # qty = 2.0
        current_price=102.0,
        now=now,
    )
    assert pos.status == "PENDING"
    assert pos.opened_at is None

    # Price drops to 99.8 -> LIMIT fills at 100.0 (0% maker fee)
    t_fill = PaperBroker.evaluate_price_tick(
        db, cfg, "ETH_USDT", 100.2, high=102.0, low=99.8, now=now + timedelta(minutes=5)
    )
    assert t_fill["filled"] == 1
    db.refresh(pos)
    assert pos.status == "OPEN"
    assert float(pos.avg_entry_price) == pytest.approx(100.0)
    assert float(pos.total_fee_usdt) == pytest.approx(0.0)

    # Partial close 50% at 108.0 + Move SL to BEP (100.1)
    PaperBroker.partial_close(db, cfg, pos.id, 50.0, 108.0, now=now + timedelta(minutes=25))
    db.refresh(pos)
    assert pos.status == "PARTIAL"
    assert float(pos.remaining_qty) == pytest.approx(1.0)
    assert float(pos.realized_pnl_usdt) > 7.5

    PaperBroker.move_stop_loss(db, pos.id, 100.1, now=now + timedelta(minutes=40))
    db.refresh(pos)
    assert float(pos.stop_loss) == pytest.approx(100.1)

    # Price retraces to 100.0 -> triggers BEP stop
    t_bep = PaperBroker.evaluate_price_tick(
        db, cfg, "ETH_USDT", 100.0, high=102.0, low=99.9, now=now + timedelta(minutes=60)
    )
    assert t_bep["hit_bep"] == 1
    db.refresh(pos)
    assert pos.status == "CLOSED"
    assert pos.close_reason == "BEP"


def test_execution_router_entry_modes_idempotency_and_portfolio_sync(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 11, 0, 0)
    _enable_paper(db)

    # 1. PAPER mode: opens position & logs EXECUTED
    out1 = ExecutionRouter.route_entry(
        db,
        symbol="BTC_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=90000.0,
        stop_loss=89000.0,
        take_profit=93000.0,
        confidence=84.0,
        current_price=90000.0,
        position_size_multiplier=0.8,
        setup_id=None,
        reasoning="Strong HTF pullback",
        provider_used="commandcode",
        model_used="google/gemini-2.5-flash",
        idempotency_key="router-btc-1",
        now=now,
    )
    assert out1.execution_status == "EXECUTED"
    assert out1.risk_check_passed is True
    assert out1.paper_position_id is not None

    # 2. Idempotent retry with same key -> SKIPPED (no duplicate order)
    out_dup = ExecutionRouter.route_entry(
        db,
        symbol="BTC_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=90000.0,
        stop_loss=89000.0,
        take_profit=93000.0,
        confidence=84.0,
        current_price=90000.0,
        idempotency_key="router-btc-1",
        now=now,
    )
    assert out_dup.execution_status == "SKIPPED"
    assert out_dup.deduplicated is True
    assert db.query(PaperPosition).count() == 1

    # 3. build_portfolio_state in PAPER mode sees the virtual open position & equity
    pf = build_portfolio_state(db, mode="PAPER", now=now)
    assert pf.open_positions_count == 1
    assert pf.long_count == 1
    assert pf.equity_usdt > 995.0

    # 4. SEMI_AUTO mode -> logs PENDING_APPROVAL without creating PaperPosition
    update_automation_config(db, {"enabled": True, "mode": "SEMI_AUTO"})
    out_semi = ExecutionRouter.route_entry(
        db,
        symbol="ARB_USDT",
        direction="SHORT",
        entry_type="LIMIT",
        entry_price=1.0,
        stop_loss=1.05,
        take_profit=0.88,
        confidence=85.0,
        idempotency_key="router-semi-1",
        now=now,
    )
    assert out_semi.execution_status == "PENDING_APPROVAL"
    assert out_semi.paper_position_id is None

    # 5. LIVE mode -> safely locked in Phase 2
    update_automation_config(db, {"enabled": True, "mode": "LIVE"})
    out_live = ExecutionRouter.route_entry(
        db,
        symbol="AVAX_USDT",
        direction="LONG",
        entry_type="LIMIT",
        entry_price=30.0,
        stop_loss=28.5,
        take_profit=34.5,
        confidence=88.0,
        idempotency_key="router-live-1",
        now=now,
    )
    assert out_live.execution_status == "FAILED"
    assert out_live.reject_code == "LIVE_EXECUTION_LOCKED"


def test_execution_router_position_actions_and_scanner_hook(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 12, 0, 0)
    _enable_paper(db)

    setup = TradeSetup(
        symbol="SUI_USDT",
        strategy_used="BREAKOUT_MOMENTUM",
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="MARKET",
        entry_price=Decimal("4.0"),
        stop_loss=Decimal("3.8"),
        take_profit=Decimal("4.6"),
        risk_reward_ratio=Decimal("3.0"),
        confidence=86,
        llm_provider="openrouter",
        llm_model="google/gemini-2.5-flash",
        invalidation_reason="Close below 3.8",
        rationale="Clean breakout",
        status="OPEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(setup)
    db.commit()
    db.refresh(setup)

    # Scanner hook automatically routes into PaperBroker
    routed = ExecutionRouter.route_setup_from_scanner(db, setup, current_price=4.0, spread_pct=0.03, now=now)
    assert routed is not None
    assert routed.execution_status == "EXECUTED"
    pid = routed.paper_position_id
    assert pid is not None

    # Reject SL widening via ExecutionRouter
    bad_sl = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pid,
        action="MOVE_SL",
        mark_price=4.15,
        new_stop_loss=3.70,
        reasoning="Trying to widen SL",
        now=now + timedelta(minutes=20),
    )
    assert bad_sl.execution_status == "REJECTED"
    assert bad_sl.reject_code == "SL_WIDENING_FORBIDDEN"

    # Allow SL tightening via ExecutionRouter
    good_sl = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pid,
        action="MOVE_SL",
        mark_price=4.25,
        new_stop_loss=4.02,
        reasoning="Lock profit above entry",
        now=now + timedelta(minutes=20),
    )
    assert good_sl.execution_status == "EXECUTED"

    # Allow CLOSE_NOW after min_hold_minutes
    closed = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pid,
        action="CLOSE_NOW",
        mark_price=4.40,
        reasoning="Early TP near resistance",
        now=now + timedelta(minutes=40),
    )
    assert closed.execution_status == "EXECUTED"
    pos = db.get(PaperPosition, pid)
    assert pos.status == "CLOSED"
    assert db.query(AIDecisionLog).filter(AIDecisionLog.symbol == "SUI_USDT").count() == 4


def test_paper_trading_api_endpoints(api_client, db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 13, 0, 0)

    # Enable PAPER mode via API
    r_cfg = api_client.post(
        "/api/automation/config",
        json={"enabled": True, "mode": "PAPER", "paper_initial_balance_usdt": 2000.0},
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["paper_initial_balance_usdt"] == 2000.0

    # Open a paper position via router
    out = ExecutionRouter.route_entry(
        db,
        symbol="DOGE_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=0.20,
        stop_loss=0.19,
        take_profit=0.23,
        confidence=82.0,
        current_price=0.20,
        now=now - timedelta(minutes=30),
    )
    assert out.execution_status == "EXECUTED"
    pid = out.paper_position_id

    # GET positions & orders
    r_pos = api_client.get("/api/automation/paper/positions?status=OPEN")
    assert r_pos.status_code == 200
    assert r_pos.json()["total"] == 1

    r_ord = api_client.get(f"/api/automation/paper/orders?position_id={pid}")
    assert r_ord.status_code == 200
    assert r_ord.json()["total"] == 1

    # POST tick -> updates unrealized PnL
    r_tick = api_client.post("/api/automation/paper/tick", json={"symbol": "DOGE_USDT", "price": 0.215})
    assert r_tick.status_code == 200
    assert r_tick.json()["updated"] == 1

    # POST action MOVE_SL
    r_act = api_client.post(
        f"/api/automation/paper/positions/{pid}/action",
        json={"action": "MOVE_SL", "mark_price": 0.215, "new_stop_loss": 0.201, "reasoning": "Trail to BEP"},
    )
    assert r_act.status_code == 200
    assert r_act.json()["execution_status"] == "EXECUTED"

    # GET summary
    r_sum = api_client.get("/api/automation/paper/summary")
    assert r_sum.status_code == 200
    assert r_sum.json()["initial_balance_usdt"] == 2000.0
    assert r_sum.json()["open_positions_count"] == 1

    # POST reset
    r_rst = api_client.post("/api/automation/paper/reset")
    assert r_rst.status_code == 200
    assert r_rst.json()["positions_deleted"] == 1
    assert db.query(PaperOrder).count() == 0
