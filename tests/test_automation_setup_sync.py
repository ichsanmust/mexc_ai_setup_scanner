"""Unit tests for Unified Single Source of Truth sync (AI Automation <-> TradeSetup + tracker anti-conflict)."""

from datetime import datetime, timedelta
from decimal import Decimal
import json
from unittest.mock import AsyncMock

import pytest

from app.automation import (
    ExecutionRouter,
    PaperBroker,
    approve_and_route_setup,
    update_automation_config,
)
from app.core.tracker import check_open_setups
from app.models import AppSetting, TradeSetup


class _FakeResp:
    def __init__(self, content: str, status: int = 200):
        self.status_code = status
        self.is_error = status >= 400
        self.text = content
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}, "finish_reason": "stop"}]}


class _FakeLLMClient:
    def __init__(self, content: str, status: int = 200):
        self.resp = _FakeResp(content, status)

    async def post(self, url, headers=None, json=None):
        return self.resp


def _enable_paper(db, **overrides):
    if not db.query(AppSetting).filter_by(key="commandcode_api_key").first():
        db.add(AppSetting(key="commandcode_api_key", value="cc-test-key"))
        db.commit()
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
        "paper_slippage_pct": 0.0,
        "paper_default_leverage": 5,
    }
    base.update(overrides)
    return update_automation_config(db, base)


def _create_setup(
    db,
    *,
    symbol="SOL_USDT",
    decision="LONG",
    entry=100.0,
    sl=95.0,
    tp=110.0,
    status="OPEN",
    created_at=None,
) -> TradeSetup:
    now = created_at or datetime(2026, 12, 8, 10, 0, 0)
    setup = TradeSetup(
        symbol=symbol,
        strategy_used="TREND_PULLBACK",
        decision=decision,
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=Decimal(str(entry)),
        stop_loss=Decimal(str(sl)),
        take_profit=Decimal(str(tp)),
        risk_reward_ratio=Decimal("2.0"),
        confidence=85,
        invalidation_reason="Break SL",
        rationale="Test setup",
        status=status,
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(setup)
    db.commit()
    db.refresh(setup)
    return setup


def test_paper_lifecycle_syncs_trade_setup_end_to_end(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 10, 0, 0)
    cfg = _enable_paper(db)
    setup = _create_setup(db, symbol="SOL_USDT", entry=100.0, sl=95.0, tp=110.0, created_at=now)

    # 1. LIMIT open -> PaperPosition PENDING, TradeSetup stays OPEN
    pos, created = PaperBroker.open_position(
        db,
        cfg,
        symbol="SOL_USDT",
        direction="LONG",
        entry_type="LIMIT",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        risk_usdt=10.0,
        setup_id=setup.id,
        idempotency_key="sync-e2e-1",
        now=now,
    )
    assert created is True
    assert pos.status == "PENDING"
    db.refresh(setup)
    assert setup.status == "OPEN"

    # 2. Price touches limit entry -> PaperPosition OPEN, TradeSetup becomes ENTRY_HIT
    t1 = now + timedelta(minutes=5)
    ev1 = PaperBroker.evaluate_price_tick(db, cfg, "SOL_USDT", 100.0, high=101.0, low=99.8, now=t1)
    assert ev1["filled"] == 1
    db.refresh(setup)
    assert setup.status == "ENTRY_HIT"
    assert setup.entry_hit_at is not None

    # 3. Price rallies to 105 -> TradeSetup unrealized_pnl_pct updates (+50%)
    t2 = now + timedelta(minutes=15)
    PaperBroker.evaluate_price_tick(db, cfg, "SOL_USDT", 105.0, high=105.5, low=102.0, now=t2)
    db.refresh(setup)
    assert float(setup.unrealized_pnl_pct) == pytest.approx(50.0, abs=0.5)

    # 4. AI MOVE_SL to BEP (100.2) -> TradeSetup.sl_bep_price updated
    t3 = now + timedelta(minutes=20)
    PaperBroker.move_stop_loss(db, pos.id, 100.2, now=t3)
    db.refresh(setup)
    assert float(setup.sl_bep_price) == pytest.approx(100.2)

    # 5. AI PARTIAL_CLOSE 50% @ 106 -> TradeSetup.tp50_hit_at & tp50_hit_price populated
    t4 = now + timedelta(minutes=25)
    PaperBroker.partial_close(db, cfg, pos.id, pct=50.0, mark_price=106.0, now=t4)
    db.refresh(setup)
    assert setup.tp50_hit_at is not None
    assert float(setup.tp50_hit_price) == pytest.approx(106.0)

    # 6. AI CLOSE_NOW in profit @ 107 -> TradeSetup CLOSED_MANUAL_TP
    t5 = now + timedelta(minutes=30)
    PaperBroker.close_position(db, cfg, pos.id, mark_price=107.0, close_reason="AI_CLOSE", now=t5)
    db.refresh(setup)
    assert setup.status == "CLOSED_MANUAL_TP"
    assert float(setup.resolved_price) == pytest.approx(107.0, rel=1e-3)
    assert setup.resolved_at is not None
    assert setup.unrealized_pnl_pct is None


def test_paper_tp_sl_and_cancel_sync_trade_setup(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 11, 0, 0)
    cfg = _enable_paper(db)

    # Case A: HIT_TP
    setup_tp = _create_setup(db, symbol="ETH_USDT", entry=2000.0, sl=1900.0, tp=2200.0, created_at=now)
    PaperBroker.open_position(
        db, cfg, symbol="ETH_USDT", direction="LONG", entry_type="MARKET",
        entry_price=2000.0, stop_loss=1900.0, take_profit=2200.0,
        risk_usdt=10.0, current_price=2000.0, setup_id=setup_tp.id,
        idempotency_key="sync-tp-1", now=now,
    )
    ev_tp = PaperBroker.evaluate_price_tick(
        db, cfg, "ETH_USDT", 2205.0, high=2210.0, low=2000.0, now=now + timedelta(minutes=10)
    )
    assert ev_tp["hit_tp"] == 1
    db.refresh(setup_tp)
    assert setup_tp.status == "HIT_TP"

    # Case B: HIT_SL
    setup_sl = _create_setup(db, symbol="BTC_USDT", entry=50000.0, sl=49000.0, tp=52000.0, created_at=now)
    PaperBroker.open_position(
        db, cfg, symbol="BTC_USDT", direction="LONG", entry_type="MARKET",
        entry_price=50000.0, stop_loss=49000.0, take_profit=52000.0,
        risk_usdt=10.0, current_price=50000.0, setup_id=setup_sl.id,
        idempotency_key="sync-sl-1", now=now,
    )
    ev_sl = PaperBroker.evaluate_price_tick(
        db, cfg, "BTC_USDT", 48900.0, high=50000.0, low=48800.0, now=now + timedelta(minutes=10)
    )
    assert ev_sl["hit_sl"] == 1
    db.refresh(setup_sl)
    assert setup_sl.status == "HIT_SL"

    # Case C: CANCEL_ORDER on pending limit -> MANUAL_SKIPPED
    setup_c = _create_setup(db, symbol="AVAX_USDT", entry=30.0, sl=28.0, tp=34.0, created_at=now)
    pos_c, _ = PaperBroker.open_position(
        db, cfg, symbol="AVAX_USDT", direction="LONG", entry_type="LIMIT",
        entry_price=30.0, stop_loss=28.0, take_profit=34.0,
        risk_usdt=10.0, setup_id=setup_c.id, idempotency_key="sync-cancel-1", now=now,
    )
    PaperBroker.cancel_pending_position(db, pos_c.id, reason="AI_CANCEL", now=now + timedelta(minutes=5))
    db.refresh(setup_c)
    assert setup_c.status == "MANUAL_SKIPPED"


def test_risk_rejection_marks_trade_setup_manual_skipped(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 12, 0, 0)
    _enable_paper(db, min_entry_confidence=85)
    setup = _create_setup(db, symbol="LINK_USDT", entry=20.0, sl=19.0, tp=22.0, created_at=now)

    out = ExecutionRouter.route_entry(
        db,
        symbol="LINK_USDT",
        direction="LONG",
        entry_type="LIMIT",
        entry_price=20.0,
        stop_loss=19.0,
        take_profit=22.0,
        confidence=60.0,  # Below min_entry_confidence=85 -> Risk Engine rejects
        reasoning="Low confidence test",
        setup_id=setup.id,
        idempotency_key="sync-risk-rej-1",
        now=now,
    )
    assert out.execution_status == "REJECTED"
    db.refresh(setup)
    assert setup.status == "MANUAL_SKIPPED"
    assert setup.resolved_at is not None


@pytest.mark.asyncio
async def test_entry_agent_skip_marks_trade_setup_manual_skipped(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 13, 0, 0)
    _enable_paper(db)
    setup = _create_setup(db, symbol="ARB_USDT", entry=1.0, sl=0.95, tp=1.10, created_at=now)

    fake_client = _FakeLLMClient(
        json.dumps(
            {
                "decision": "SKIP",
                "confidence": 82,
                "position_size_multiplier": 0.0,
                "reasoning": "BTC bearish divergence",
            }
        )
    )

    out = await approve_and_route_setup(db, setup, current_price=1.01, client=fake_client, now=now)
    assert out.execution_status == "SKIPPED"
    db.refresh(setup)
    assert setup.status == "MANUAL_SKIPPED"
    assert any(h.get("event") == "AI_ENTRY_SKIPPED" for h in (setup.status_history or []))


@pytest.mark.asyncio
async def test_tracker_skips_paper_managed_setups_when_automation_active(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 14, 0, 0)
    cfg = _enable_paper(db)

    # Setup 1: Managed by an active PaperPosition (OPEN) -> tracker MUST skip it
    setup_managed = _create_setup(db, symbol="SOL_USDT", entry=100.0, sl=95.0, tp=110.0, created_at=now)
    PaperBroker.open_position(
        db, cfg, symbol="SOL_USDT", direction="LONG", entry_type="MARKET",
        entry_price=100.0, stop_loss=95.0, take_profit=110.0,
        risk_usdt=10.0, current_price=100.0, setup_id=setup_managed.id,
        idempotency_key="sync-tracker-skip-1", now=now,
    )
    db.refresh(setup_managed)
    assert setup_managed.status == "ENTRY_HIT"

    # Setup 2: NOT managed by PaperPosition -> tracker MUST evaluate it normally
    setup_manual = _create_setup(db, symbol="DOGE_USDT", entry=0.20, sl=0.18, tp=0.24, status="ENTRY_HIT", created_at=now)
    setup_manual.entry_hit_at = now
    db.commit()

    # Fake MEXC client reporting SL-breaking price for BOTH symbols
    fake_mexc = AsyncMock()
    fake_mexc.get_all_tickers.return_value = {
        "SOL_USDT": {"lastPrice": 90.0},   # Would hit SL if tracker didn't skip!
        "DOGE_USDT": {"lastPrice": 0.17},  # Should hit SL in tracker!
    }
    fake_mexc.get_kline.return_value = []

    await check_open_setups(db, fake_mexc)

    db.refresh(setup_managed)
    db.refresh(setup_manual)
    # Managed setup was NOT touched by tracker.py
    assert setup_managed.status == "ENTRY_HIT"
    # Manual setup WAS resolved to HIT_SL by tracker.py
    assert setup_manual.status == "HIT_SL"
