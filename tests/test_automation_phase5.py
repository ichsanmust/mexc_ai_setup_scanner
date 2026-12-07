"""Unit & API tests for Automation Phase 5 (Reconciler, Two-Way Telegram Bot, SEMI_AUTO Approvals, UI route)."""

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from app.automation import (
    ExecutionRouter,
    PaperBroker,
    approve_pending_decision,
    emergency_close_all_positions,
    handle_telegram_update,
    reconcile_mexc_positions,
    reject_pending_decision,
    update_automation_config,
)
from app.models import AIDecisionLog, OrderExecution, PaperPosition, TradeSetup


class _FakePrivateClient:
    def __init__(self, positions, stop_orders):
        self._positions = positions
        self._stop_orders = stop_orders
        self.repaired_calls = []

    async def get_open_positions(self):
        return self._positions

    async def get_stop_orders(self, symbol: str, is_finished: int = 0):
        sym = symbol.strip().upper()
        return [so for so in self._stop_orders if str(so.get("symbol") or "").upper() == sym]

    async def change_stop_order_price(self, *, stop_order_id, stop_loss_price=None, take_profit_price=None):
        self.repaired_calls.append((stop_order_id, stop_loss_price, take_profit_price))
        return {"success": True}


def _make_setup(db, now: datetime, symbol="SOL_USDT", decision="LONG") -> TradeSetup:
    s = TradeSetup(
        symbol=symbol,
        strategy_used="TREND_PULLBACK",
        decision=decision,
        market_regime="TRENDING_UP",
        entry_type="MARKET",
        entry_price=Decimal("100.0"),
        stop_loss=Decimal("95.0"),
        take_profit=Decimal("115.0"),
        risk_reward_ratio=Decimal("3.0"),
        confidence=85,
        invalidation_reason="Break below 95",
        rationale="Valid setup",
        status="OPEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={},
        ai_payload={},
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


@pytest.mark.asyncio
async def test_reconciler_detects_closed_orphan_and_missing_hard_sl(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 16, 0, 0)
    setup = _make_setup(db, now, symbol="SOL_USDT")

    # Local DB has 2 open orders:
    # 1) SOL_USDT LONG (still open on MEXC, but missing exchange-side hard SL!)
    # 2) ETH_USDT SHORT (already closed manually on MEXC -> must sync to CLOSED!)
    o_sol = OrderExecution(
        setup_id=setup.id,
        external_oid="ext_sol_1",
        symbol="SOL_USDT",
        side="OPEN_LONG",
        order_type="MARKET",
        open_type="ISOLATED",
        leverage=5,
        vol=Decimal("10"),
        margin_usdt=Decimal("100"),
        risk_usdt=Decimal("10"),
        entry_price=Decimal("100"),
        stop_loss=Decimal("95"),
        take_profit=Decimal("115"),
        mexc_stop_order_id="stop_sol_123",
        status="FILLED",
    )
    o_eth = OrderExecution(
        setup_id=setup.id,
        external_oid="ext_eth_1",
        symbol="ETH_USDT",
        side="OPEN_SHORT",
        order_type="MARKET",
        open_type="ISOLATED",
        leverage=5,
        vol=Decimal("5"),
        margin_usdt=Decimal("100"),
        risk_usdt=Decimal("10"),
        entry_price=Decimal("3000"),
        stop_loss=Decimal("3100"),
        take_profit=Decimal("2800"),
        status="FILLED",
    )
    db.add_all([o_sol, o_eth])
    db.commit()

    # MEXC has SOL_USDT (no hard SL) + orphan DOGE_USDT (not in local DB)
    fake_mexc = _FakePrivateClient(
        positions=[
            {"symbol": "SOL_USDT", "positionType": 1, "holdVol": 10, "openAvgPrice": 100.0},
            {"symbol": "DOGE_USDT", "positionType": 1, "holdVol": 500, "openAvgPrice": 0.2},
        ],
        stop_orders=[],
    )

    report = await reconcile_mexc_positions(db, private_client=fake_mexc, auto_repair_hard_sl=True, now=now)
    assert report.mexc_open_count == 2
    assert report.local_open_count == 2
    assert len(report.closed_locally_synced) == 1
    assert report.closed_locally_synced[0]["symbol"] == "ETH_USDT"
    assert len(report.orphan_exchange_positions) == 1
    assert report.orphan_exchange_positions[0]["symbol"] == "DOGE_USDT"
    assert len(report.repaired_hard_sl) == 1
    assert fake_mexc.repaired_calls == [("stop_sol_123", 95.0, 115.0)]

    db.refresh(o_eth)
    assert o_eth.status == "CLOSED"
    assert o_eth.close_reason == "EXCHANGE_CLOSED_SYNC"


def test_telegram_bot_two_way_commands_security_and_inline_approvals(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 16, 30, 0)
    cfg = update_automation_config(db, {"enabled": True, "mode": "SEMI_AUTO", "paper_initial_balance_usdt": 1000.0})
    setup = _make_setup(db, now, symbol="ARB_USDT")

    # Unauthorized chat_id MUST be ignored
    unauth = handle_telegram_update(
        db,
        {"message": {"chat": {"id": "999999"}, "text": "/pause"}},
        allowed_chat_id="123456",
    )
    assert unauth["handled"] is False
    assert unauth["unauthorized"] is True

    # /status command
    r_stat = handle_telegram_update(
        db,
        {"message": {"chat": {"id": "123456"}, "text": "/status"}},
        allowed_chat_id="123456",
    )
    assert r_stat["handled"] is True
    assert r_stat["action"] == "STATUS"
    assert "SEMI_AUTO" in r_stat["reply_text"]

    # /pause & /resume toggle Kill Switch
    r_pause = handle_telegram_update(
        db,
        {"message": {"chat": {"id": "123456"}, "text": "/pause"}},
        allowed_chat_id="123456",
    )
    assert r_pause["action"] == "PAUSE"
    db.refresh(cfg)
    assert cfg.kill_switch_active is True

    r_resume = handle_telegram_update(
        db,
        {"message": {"chat": {"id": "123456"}, "text": "/resume"}},
        allowed_chat_id="123456",
    )
    assert r_resume["action"] == "RESUME"
    db.refresh(cfg)
    assert cfg.kill_switch_active is False

    # Create SEMI_AUTO PENDING_APPROVAL decision -> approve via Telegram inline callback!
    out = ExecutionRouter.route_entry(
        db,
        symbol=setup.symbol,
        direction=setup.decision,
        entry_type="MARKET",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=115.0,
        confidence=86.0,
        setup_id=setup.id,
        reasoning="Strong setup",
        now=now,
    )
    assert out.execution_status == "PENDING_APPROVAL"
    dec_id = out.decision_log_id

    r_cb = handle_telegram_update(
        db,
        {
            "callback_query": {
                "id": "cb_1",
                "data": f"approve:{dec_id}",
                "message": {"chat": {"id": "123456"}},
            }
        },
        allowed_chat_id="123456",
    )
    assert r_cb["handled"] is True
    assert r_cb["action"] == "APPROVE"
    assert db.query(PaperPosition).count() == 1

    # /close_all requires 2-step confirmation
    r_ca1 = handle_telegram_update(
        db,
        {"message": {"chat": {"id": "123456"}, "text": "/close_all"}},
        allowed_chat_id="123456",
    )
    assert r_ca1["action"] == "CLOSE_ALL_CONFIRM_REQUIRED"
    assert db.query(PaperPosition).filter(PaperPosition.status == "OPEN").count() == 1

    r_ca2 = handle_telegram_update(
        db,
        {"message": {"chat": {"id": "123456"}, "text": "/close_all CONFIRM"}},
        allowed_chat_id="123456",
    )
    assert r_ca2["action"] == "CLOSE_ALL_EXECUTED"
    assert db.query(PaperPosition).filter(PaperPosition.status == "OPEN").count() == 0
    db.refresh(cfg)
    assert cfg.kill_switch_active is True


def test_phase5_api_endpoints_and_automation_ui_page(api_client, db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 17, 0, 0)

    # Automation Control UI & Guide HTML pages serve cleanly
    r_html = api_client.get("/automation")
    assert r_html.status_code == 200
    assert "AI Automation Control" in r_html.text

    r_guide = api_client.get("/automation/guide")
    assert r_guide.status_code == 200
    assert "Panduan Fitur AI Automation" in r_guide.text

    # SEMI_AUTO decision reject via API
    update_automation_config(db, {"enabled": True, "mode": "SEMI_AUTO"})
    setup = _make_setup(db, now, symbol="SUI_USDT")
    out = ExecutionRouter.route_entry(
        db,
        symbol=setup.symbol,
        direction=setup.decision,
        entry_type="LIMIT",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=115.0,
        confidence=84.0,
        setup_id=setup.id,
        now=now,
    )
    assert out.execution_status == "PENDING_APPROVAL"

    r_rej = api_client.post(f"/api/automation/decisions/{out.decision_log_id}/reject")
    assert r_rej.status_code == 200
    assert r_rej.json()["execution_status"] == "REJECTED"

    # Close-all API endpoint
    r_close = api_client.post("/api/automation/close-all")
    assert r_close.status_code == 200
    assert r_close.json()["kill_switch_active"] is True
