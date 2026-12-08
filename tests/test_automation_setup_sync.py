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
    approve_pending_decision,
    compute_counterfactual_comparison,
    notify_pending_approval_if_enabled,
    process_telegram_polling_updates,
    reject_pending_decision,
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
    for k, v in [("commandcode_api_key", "cc-test-key"), ("openrouter_api_key", "or-test-key")]:
        row = db.query(AppSetting).filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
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


def test_semi_auto_paper_full_approve_reject_and_semi_auto_live_locked(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 15, 0, 0)
    _enable_paper(db, mode="SEMI_AUTO")

    # 1. Entry PENDING_APPROVAL -> Reject -> TradeSetup becomes MANUAL_SKIPPED
    setup_rej = _create_setup(db, symbol="OP_USDT", entry=2.0, sl=1.9, tp=2.2, created_at=now)
    out_rej = ExecutionRouter.route_entry(
        db,
        symbol="OP_USDT",
        direction="LONG",
        entry_type="LIMIT",
        entry_price=2.0,
        stop_loss=1.9,
        take_profit=2.2,
        confidence=84.0,
        setup_id=setup_rej.id,
        reasoning="Test reject",
        idempotency_key="semi-rej-1",
        now=now,
    )
    assert out_rej.execution_status == "PENDING_APPROVAL"
    reject_pending_decision(db, out_rej.decision_log_id, rejector="dashboard")
    db.refresh(setup_rej)
    assert setup_rej.status == "MANUAL_SKIPPED"

    # 2. Entry PENDING_APPROVAL -> Approve -> PaperPosition created, then Position Mgmt approvals execute on PaperBroker
    setup_ok = _create_setup(db, symbol="SUI_USDT", entry=1.0, sl=0.95, tp=1.10, created_at=now)
    setup_ok.entry_type = "MARKET"
    db.commit()
    out_ok = ExecutionRouter.route_entry(
        db,
        symbol="SUI_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=1.0,
        stop_loss=0.95,
        take_profit=1.10,
        confidence=86.0,
        setup_id=setup_ok.id,
        reasoning="Test approve",
        idempotency_key="semi-ok-1",
        now=now,
    )
    assert out_ok.execution_status == "PENDING_APPROVAL"
    app_res = approve_pending_decision(db, out_ok.decision_log_id, approver="dashboard")
    assert app_res["execution_status"] == "EXECUTED"
    pos_id = app_res["paper_position_id"]
    db.refresh(setup_ok)
    assert setup_ok.status == "ENTRY_HIT"

    # Position Management PARTIAL_CLOSE + move_sl_to_bep in SEMI_AUTO
    t1 = now + timedelta(minutes=25)
    pm_partial = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pos_id,
        action="PARTIAL_CLOSE",
        mark_price=1.06,
        partial_close_pct=50.0,
        move_sl_to_bep=True,
        reasoning="Ambil profit 50% + geser SL ke BEP",
        idempotency_key="semi-pm-partial-1",
        now=t1,
    )
    assert pm_partial.execution_status == "PENDING_APPROVAL"
    app_partial = approve_pending_decision(db, pm_partial.decision_log_id, approver="dashboard")
    assert app_partial["execution_status"] == "EXECUTED"
    db.refresh(setup_ok)
    assert setup_ok.tp50_hit_at is not None
    assert setup_ok.sl_bep_price is not None

    # Position Management CLOSE_NOW in SEMI_AUTO
    t2 = now + timedelta(minutes=45)
    pm_close = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pos_id,
        action="CLOSE_NOW",
        mark_price=1.08,
        reasoning="Tutup sisa posisi dengan profit",
        idempotency_key="semi-pm-close-1",
        now=t2,
    )
    assert pm_close.execution_status == "PENDING_APPROVAL"
    app_close = approve_pending_decision(db, pm_close.decision_log_id, approver="dashboard")
    assert app_close["execution_status"] == "EXECUTED"
    db.refresh(setup_ok)
    assert setup_ok.status == "CLOSED_MANUAL_TP"

    # 3. SEMI_AUTO_LIVE is accepted in config but safely locked until Phase 6
    cfg_live = _enable_paper(db, mode="SEMI_AUTO_LIVE")
    assert cfg_live.mode == "SEMI_AUTO_LIVE"
    out_live = ExecutionRouter.route_entry(
        db,
        symbol="BTC_USDT",
        direction="LONG",
        entry_type="LIMIT",
        entry_price=90000.0,
        stop_loss=89000.0,
        take_profit=93000.0,
        confidence=90.0,
        reasoning="Should stay locked",
        idempotency_key="semi-live-lock-1",
        now=t2,
    )
    assert out_live.execution_status == "FAILED"
    assert out_live.reject_code == "LIVE_EXECUTION_LOCKED"


@pytest.mark.asyncio
async def test_telegram_semi_auto_prompt_and_polling_callback_execution(db_session, monkeypatch):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 16, 0, 0)
    _enable_paper(db, mode="SEMI_AUTO")

    # Configure Telegram runtime settings
    for k, v in [
        ("telegram_enabled", "true"),
        ("telegram_bot_token", "123456:FAKE_TOKEN"),
        ("telegram_chat_id", "999888777"),
    ]:
        row = db.query(AppSetting).filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()

    setup = _create_setup(db, symbol="NEAR_USDT", entry=5.0, sl=4.7, tp=5.6, created_at=now)
    setup.entry_type = "MARKET"
    db.commit()

    out = ExecutionRouter.route_entry(
        db,
        symbol="NEAR_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=5.0,
        stop_loss=4.7,
        take_profit=5.6,
        confidence=88.0,
        setup_id=setup.id,
        reasoning="Strong breakout retest",
        idempotency_key="tg-semi-1",
        now=now,
    )
    assert out.execution_status == "PENDING_APPROVAL"

    # 1. Verify notify_pending_approval_if_enabled sends inline [Approve]/[Reject]
    posted_calls = []

    class _FakeTgResp:
        is_error = False
        status_code = 200
        text = '{"ok": true}'

        def json(self):
            return {"ok": True}

    class _FakeTgClient:
        async def post(self, url, json=None):
            posted_calls.append((url, json))
            return _FakeTgResp()

    ok, msg = await notify_pending_approval_if_enabled(db, out.decision_log_id, client=_FakeTgClient())
    assert ok is True
    assert msg == "OK"
    assert len(posted_calls) == 1
    assert "sendMessage" in posted_calls[0][0]
    kb = posted_calls[0][1]["reply_markup"]["inline_keyboard"][0]
    assert kb[0]["callback_data"] == f"approve:{out.decision_log_id}"
    assert kb[1]["callback_data"] == f"reject:{out.decision_log_id}"

    # 2. Verify process_telegram_polling_updates executes callback_query & syncs TradeSetup
    sent_replies = []

    async def fake_send_tg(token, chat_id, text):
        sent_replies.append((chat_id, text))
        return True, "OK"

    monkeypatch.setattr("app.automation.telegram_bot.send_telegram_message", fake_send_tg)

    updates = [
        {
            "update_id": 5001,
            "callback_query": {
                "id": "cb-123",
                "message": {"chat": {"id": 999888777}},
                "data": f"approve:{out.decision_log_id}",
            },
        }
    ]
    next_offset = await process_telegram_polling_updates(
        db,
        bot_token="123456:FAKE_TOKEN",
        chat_id="999888777",
        updates=updates,
        client=_FakeTgClient(),
    )
    assert next_offset == 5002
    assert any("answerCallbackQuery" in url for url, _ in posted_calls)
    assert len(sent_replies) == 1
    assert "Disetujui" in sent_replies[0][1]
    db.refresh(setup)
    assert setup.status == "ENTRY_HIT"


def test_trailing_runner_extend_and_remove_tp_with_bep_guardrail(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 17, 0, 0)
    cfg = _enable_paper(db, position_action_cooldown_minutes=0)
    setup = _create_setup(db, symbol="TIA_USDT", entry=10.0, sl=9.5, tp=11.0, created_at=now)

    pos, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="TIA_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=10.0,
        stop_loss=9.5,
        take_profit=11.0,
        risk_usdt=10.0,
        current_price=10.0,
        setup_id=setup.id,
        idempotency_key="trail-runner-1",
        now=now,
    )

    # 1. Trying to remove TP while SL is still in loss (9.8 < 10.0) MUST be rejected by HardRiskEngine
    rej = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pos.id,
        action="MOVE_SL",
        mark_price=10.5,
        new_stop_loss=9.8,
        remove_take_profit=True,
        reasoning="Should be blocked because SL not yet BEP/profit",
        idempotency_key="trail-rej-1",
        now=now + timedelta(minutes=20),
    )
    assert rej.execution_status == "REJECTED"
    assert rej.reject_code == "TP_CHANGE_REQUIRES_BEP_SL"

    # 2. MOVE_SL to profit (10.3) + extend TP to 12.0 -> ALLOWED, TradeSetup becomes EXTENDED
    ext = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pos.id,
        action="MOVE_SL",
        mark_price=10.8,
        new_stop_loss=10.3,
        new_take_profit=12.0,
        reasoning="Strong breakout momentum, lock profit & extend TP",
        idempotency_key="trail-ext-1",
        now=now + timedelta(minutes=30),
    )
    assert ext.execution_status == "EXECUTED"
    db.refresh(pos)
    db.refresh(setup)
    assert float(pos.stop_loss) == pytest.approx(10.3)
    assert float(pos.take_profit) == pytest.approx(12.0)
    assert setup.status == "EXTENDED"

    # 3. MOVE_SL higher into profit (11.2) + remove_take_profit=True -> Open Trailing Runner (tp == 0)
    rm = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pos.id,
        action="MOVE_SL",
        mark_price=11.8,
        new_stop_loss=11.2,
        remove_take_profit=True,
        reasoning="Parabolic trend, remove TP and trail with SL",
        idempotency_key="trail-rm-1",
        now=now + timedelta(minutes=45),
    )
    assert rm.execution_status == "EXECUTED"
    db.refresh(pos)
    assert float(pos.take_profit) == pytest.approx(0.0)

    # 4. Price rallies to 13.5 (way past old TP 11.0 / 12.0) -> stays OPEN (does NOT auto-close!)
    tick_up = PaperBroker.evaluate_price_tick(
        db, cfg, "TIA_USDT", 13.5, high=13.6, low=11.8, now=now + timedelta(minutes=60)
    )
    assert tick_up["hit_tp"] == 0
    db.refresh(pos)
    assert pos.status == "OPEN"

    # 5. Price pulls back to profit-locked SL (11.2) -> closes as TRAILING_TP -> TradeSetup HIT_TP (WIN!)
    tick_trail = PaperBroker.evaluate_price_tick(
        db, cfg, "TIA_USDT", 11.15, high=13.0, low=11.1, now=now + timedelta(minutes=75)
    )
    assert tick_trail["hit_tp"] == 1
    db.refresh(pos)
    db.refresh(setup)
    assert pos.status == "CLOSED"
    assert pos.close_reason == "TRAILING_TP"
    assert float(pos.realized_pnl_usdt) > 0
    assert setup.status == "HIT_TP"


@pytest.mark.asyncio
async def test_entry_approval_rejects_duplicate_symbol_when_pending_or_open(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 8, 18, 0, 0)
    cfg = _enable_paper(db)

    # Existing PENDING LIMIT order on WIF_USDT from Strategy A
    setup1 = _create_setup(db, symbol="WIF_USDT", entry=2.0, sl=1.9, tp=2.3, created_at=now)
    PaperBroker.open_position(
        db,
        cfg,
        symbol="WIF_USDT",
        direction="LONG",
        entry_type="LIMIT",
        entry_price=2.0,
        stop_loss=1.9,
        take_profit=2.3,
        risk_usdt=10.0,
        setup_id=setup1.id,
        idempotency_key="dup-sym-pending-1",
        now=now,
    )

    # New setup on SAME symbol WIF_USDT from a DIFFERENT strategy -> MUST be rejected with 0 LLM calls!
    setup2 = _create_setup(db, symbol="WIF_USDT", entry=2.02, sl=1.92, tp=2.32, created_at=now + timedelta(minutes=5))
    setup2.strategy_used = "BREAKOUT_RETEST"
    db.commit()

    llm_calls = {"n": 0}

    class _CountingClient:
        async def post(self, *args, **kwargs):
            llm_calls["n"] += 1
            raise AssertionError("LLM should NOT be called for duplicate active/pending symbol!")

    out = await approve_and_route_setup(db, setup2, current_price=2.05, client=_CountingClient(), now=now + timedelta(minutes=5))
    assert llm_calls["n"] == 0
    assert out.execution_status == "REJECTED"
    assert out.reject_code == "SYMBOL_ALREADY_OPEN"
    db.refresh(setup2)
    assert setup2.status == "MANUAL_SKIPPED"

    # Also test SEMI_AUTO mode (ensures AIDecisionLog import & PENDING_APPROVAL duplicate guard work cleanly)
    _enable_paper(db, mode="SEMI_AUTO")
    setup3 = _create_setup(db, symbol="SEI_USDT", entry=0.50, sl=0.47, tp=0.56, created_at=now + timedelta(minutes=10))
    fake_open = _FakeLLMClient(
        json.dumps({"decision": "OPEN_ORDER", "confidence": 85.0, "position_size_multiplier": 1.0, "reasoning": "Clean setup", "key_risks": []})
    )
    out_semi = await approve_and_route_setup(db, setup3, current_price=0.505, client=fake_open, now=now + timedelta(minutes=10))
    assert out_semi.execution_status == "PENDING_APPROVAL"

    # Second setup on SEI_USDT while first is PENDING_APPROVAL -> rejected with 0 LLM calls
    setup4 = _create_setup(db, symbol="SEI_USDT", entry=0.502, sl=0.47, tp=0.56, created_at=now + timedelta(minutes=12))
    out_semi_dup = await approve_and_route_setup(db, setup4, current_price=0.505, client=_CountingClient(), now=now + timedelta(minutes=12))
    assert out_semi_dup.execution_status == "REJECTED"
    assert out_semi_dup.reject_code == "SYMBOL_ALREADY_OPEN"


@pytest.mark.asyncio
async def test_counterfactual_what_if_measures_ai_alpha_and_saved_from_sl(db_session):
    from datetime import timezone

    db, _, _ = db_session
    now = datetime(2026, 12, 8, 10, 0, 0)
    cfg = _enable_paper(db)
    setup = _create_setup(db, symbol="SOL_USDT", entry=100.0, sl=95.0, tp=110.0, created_at=now)

    # Open LONG @ 100 (initial SL=95, TP=110, qty=2.0 -> full SL loss would be -$10)
    pos, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="SOL_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        risk_usdt=10.0,
        current_price=100.0,
        setup_id=setup.id,
        idempotency_key="cf-test-1",
        now=now,
    )
    # AI moves SL to BEP (100.1) and closes at BEP (~$0 PnL)
    PaperBroker.move_stop_loss(db, pos.id, 100.1, now=now + timedelta(minutes=15))
    PaperBroker.evaluate_price_tick(
        db, cfg, "SOL_USDT", 100.0, high=102.0, low=99.9, now=now + timedelta(minutes=25)
    )

    # Historical candles show price later dumped to 94.0 (would have hit initial SL 95.0!)
    t0 = int(now.replace(tzinfo=timezone.utc).timestamp())
    fake_mexc = AsyncMock()
    fake_mexc.get_kline.return_value = [
        {"time": t0 + 300, "open": 100.0, "high": 103.0, "low": 99.5, "close": 102.0, "volume": 100.0},
        {"time": t0 + 600, "open": 102.0, "high": 102.5, "low": 94.0, "close": 94.5, "volume": 150.0},
    ]

    cf = await compute_counterfactual_comparison(db, mexc_client=fake_mexc, now=now + timedelta(hours=1))
    assert cf["evaluated_trades"] == 1
    assert cf["saved_from_sl_count"] == 1
    assert cf["alpha_usdt"] > 9.0
    assert cf["items"][0]["what_if_outcome"] == "HIT_SL"
    assert cf["items"][0]["what_if_pnl_usdt"] < -9.5


def test_prune_ai_decision_logs_dry_run_and_keep_pending(db_session):
    from app.models import AIDecisionLog
    from app.web.automation_routes import prune_ai_decision_logs

    db, _, _ = db_session
    # Seed 3 logs: 1 old EXECUTED (Dec 1), 1 old PENDING_APPROVAL (Dec 1), 1 recent EXECUTED (Dec 8)
    log_old = AIDecisionLog(
        decision_type="ENTRY", symbol="SOL_USDT", mode="PAPER",
        ai_action="OPEN_ORDER", risk_check_passed=True, execution_status="EXECUTED",
        created_at=datetime(2026, 12, 1, 10, 0, 0),
    )
    log_pending = AIDecisionLog(
        decision_type="ENTRY", symbol="ETH_USDT", mode="SEMI_AUTO",
        ai_action="OPEN_ORDER", risk_check_passed=True, execution_status="PENDING_APPROVAL",
        created_at=datetime(2026, 12, 1, 11, 0, 0),
    )
    log_new = AIDecisionLog(
        decision_type="ENTRY", symbol="BTC_USDT", mode="PAPER",
        ai_action="SKIP", risk_check_passed=True, execution_status="SKIPPED",
        created_at=datetime(2026, 12, 8, 10, 0, 0),
    )
    db.add_all([log_old, log_pending, log_new])
    db.commit()
    old_id, pending_id, new_id = log_old.id, log_pending.id, log_new.id

    # 1. Dry run for before_date=2026-12-05 (WIB) keeping PENDING_APPROVAL -> matches only log_old
    prev = prune_ai_decision_logs(
        before_date="2026-12-05", tz_offset=-420, keep_pending_approval=True, dry_run=True, db=db
    )
    assert prev["matched_count"] == 1
    assert prev["deleted_count"] == 0

    # 2. Execute delete -> deletes log_old only, keeps log_pending & log_new
    res = prune_ai_decision_logs(
        before_date="2026-12-05", tz_offset=-420, keep_pending_approval=True, dry_run=False, db=db
    )
    assert res["deleted_count"] == 1
    remaining_ids = {r.id for r in db.query(AIDecisionLog).all()}
    assert old_id not in remaining_ids
    assert pending_id in remaining_ids
    assert new_id in remaining_ids


@pytest.mark.asyncio
async def test_decisions_position_id_filter_and_audit_chart_endpoint(db_session, monkeypatch):
    from datetime import timezone
    from app.models import AIDecisionLog
    from app.web.automation_routes import get_paper_position_audit_chart, list_ai_decision_logs

    db, _, _ = db_session
    now = datetime(2026, 12, 8, 12, 0, 0)
    cfg = _enable_paper(db)
    setup = _create_setup(db, symbol="SOL_USDT", entry=100.0, sl=95.0, tp=110.0, created_at=now)

    pos, _ = PaperBroker.open_position(
        db, cfg, symbol="SOL_USDT", direction="LONG", entry_type="MARKET",
        entry_price=100.0, stop_loss=95.0, take_profit=110.0,
        risk_usdt=10.0, current_price=100.0, setup_id=setup.id,
        idempotency_key="audit-chart-pos-1", now=now,
    )
    PaperBroker.move_stop_loss(db, pos.id, 100.2, now=now + timedelta(minutes=20))

    # Seed 2 decision logs for this position + 1 decision log for ANOTHER position on the SAME symbol
    db.add_all([
        AIDecisionLog(
            decision_type="POSITION_MGMT", symbol="SOL_USDT", position_id=f"paper:{pos.id}",
            mode="PAPER", ai_action="MOVE_SL", model_used="claude-haiku-5.5", provider_used="custom",
            confidence=85, reasoning="Geser SL ke BEP karena momentum melambat",
            risk_check_passed=True, execution_status="EXECUTED",
            created_at=now + timedelta(minutes=20),
        ),
        AIDecisionLog(
            decision_type="POSITION_MGMT", symbol="SOL_USDT", position_id=f"paper:{pos.id}",
            mode="PAPER", ai_action="HOLD", model_used="claude-haiku-5.5", provider_used="custom",
            confidence=80, reasoning="Struktur masih sehat",
            risk_check_passed=True, execution_status="SKIPPED",
            created_at=now + timedelta(minutes=30),
        ),
        AIDecisionLog(
            decision_type="ENTRY", symbol="SOL_USDT", position_id="paper:99999",
            mode="PAPER", ai_action="OPEN_ORDER", risk_check_passed=True, execution_status="EXECUTED",
            created_at=now + timedelta(minutes=5),
        ),
    ])
    db.commit()

    # 1. Verify position_id filter returns ONLY logs for paper:<pos.id> (2 rows, not 3)
    res_list = list_ai_decision_logs(
        decision_type=None, symbol=None, position_id=f"paper:{pos.id}",
        execution_status=None, date_from=None, date_to=None,
        tz_offset_minutes=-420, limit=50, offset=0, db=db,
    )
    assert res_list.total == 2
    assert all(item.position_id == f"paper:{pos.id}" for item in res_list.items)

    # 2. Verify audit-chart endpoint merges AI reasoning onto MOVE_SL order & marks HOLD as routine
    t0 = int(now.replace(tzinfo=timezone.utc).timestamp())

    async def fake_get_kline(self, symbol, interval="Min15", limit=250, start_ts=None, end_ts=None):
        return [
            {"time": t0, "open": 100.0, "high": 102.0, "low": 99.5, "close": 101.5, "volume": 100.0},
            {"time": t0 + 900, "open": 101.5, "high": 104.0, "low": 101.0, "close": 103.2, "volume": 120.0},
        ]

    monkeypatch.setattr("app.scanner.mexc_public.MexcPublicClient.get_kline", fake_get_kline)

    chart_data = await get_paper_position_audit_chart(position_id=pos.id, interval="Min15", limit=250, db=db)
    assert chart_data["position"]["id"] == pos.id
    assert chart_data["position"]["original_take_profit"] == pytest.approx(110.0)
    assert len(chart_data["candles"]) == 2
    move_evs = [e for e in chart_data["events"] if e["kind"] == "MOVE_SL"]
    assert len(move_evs) == 1
    assert move_evs[0]["model_used"] == "claude-haiku-5.5"
    assert "BEP" in move_evs[0]["reasoning"]
    hold_evs = [e for e in chart_data["events"] if e["kind"] == "AI_HOLD"]
    assert len(hold_evs) == 1
    assert hold_evs[0]["is_routine_or_blocked"] is True







