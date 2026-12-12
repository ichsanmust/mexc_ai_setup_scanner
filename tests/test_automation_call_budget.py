"""Call-budget guards for the Position Manager scheduler (mock LLM, no network).

- CANDLE_CLOSE is skipped for ACTIVE (OPEN/PARTIAL) positions, but still evaluated for PENDING limit orders.
- Non-critical triggers are skipped (no LLM call) while the MOVE_SL/PARTIAL action cooldown is active,
  and re-evaluated once the cooldown ends.
- Critical triggers (BTC_SHOCK) are never skipped by the cooldown guard.
"""

from datetime import datetime, timedelta
import json

import pytest

from app.automation import (
    PaperBroker,
    clear_scheduler_trigger_cache,
    run_position_manager_cycle,
    update_automation_config,
)
from app.core.market_mover import LATEST_BTC_MOVER_KEY
from app.models import AppSetting, PaperPosition


class _FakeResp:
    def __init__(self, content: str, status: int = 200):
        self.status_code = status
        self.is_error = status >= 400
        self.text = content
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}, "finish_reason": "stop"}]}


class _FakeLLMClient:
    def __init__(self, content: str):
        self.resp = _FakeResp(content, 200)
        self.calls = 0

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        return self.resp


class _FakePublicClient:
    """Stands in for MexcPublicClient: returns no tickers, so no network call and marks stay as set."""

    async def get_all_tickers(self):
        return {}

    async def get_ticker(self, symbol):
        return None

    async def close(self):
        return None


HOLD = json.dumps(
    {
        "action": "HOLD",
        "confidence": 80.0,
        "new_stop_loss": None,
        "partial_close_pct": None,
        "move_sl_to_bep": False,
        "severe_invalidation": False,
        "reasoning": "Struktur masih utuh, tahan.",
        "key_risks": [],
    }
)


def _seed(db):
    clear_scheduler_trigger_cache()
    row = db.query(AppSetting).filter(AppSetting.key == "commandcode_api_key").first()
    if row:
        row.value = "cc-test-key"
    else:
        db.add(AppSetting(key="commandcode_api_key", value="cc-test-key"))
    db.commit()
    return update_automation_config(
        db,
        {
            "enabled": True,
            "mode": "PAPER",
            "min_hold_minutes": 15,
            "position_action_cooldown_minutes": 10,
            "paper_initial_balance_usdt": 1000.0,
        },
    )


@pytest.mark.asyncio
async def test_candle_close_is_skipped_for_active_position(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 15, 0)  # 15m boundary -> is_15m_close True
    cfg = _seed(db)
    PaperBroker.open_position(
        db, cfg, symbol="SOL_USDT", direction="LONG", entry_type="MARKET",
        entry_price=100.0, stop_loss=95.0, take_profit=110.0, risk_usdt=10.0,
        current_price=100.0, now=now - timedelta(minutes=25),
    )
    PaperBroker.evaluate_price_tick(db, cfg, "SOL_USDT", 101.0, now=now)  # +10% to TP: no milestone

    llm = _FakeLLMClient(HOLD)
    res = await run_position_manager_cycle(db, now=now, llm_client=llm, public_client=_FakePublicClient())
    assert res["skipped_candle_close_active"] == 1
    assert res["triggers_fired"] == 0
    assert llm.calls == 0


@pytest.mark.asyncio
async def test_candle_close_still_evaluated_for_pending_limit(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 15, 0)
    cfg = _seed(db)
    pos, _ = PaperBroker.open_position(
        db, cfg, symbol="SOL_USDT", direction="LONG", entry_type="LIMIT",
        entry_price=100.0, stop_loss=95.0, take_profit=110.0, risk_usdt=10.0,
        current_price=100.5, now=now - timedelta(minutes=40),
    )
    assert pos.status == "PENDING"

    llm = _FakeLLMClient(HOLD)
    res = await run_position_manager_cycle(db, now=now, llm_client=llm, public_client=_FakePublicClient())
    assert res["skipped_candle_close_active"] == 0
    assert res["triggers_fired"] == 1
    assert llm.calls == 1


@pytest.mark.asyncio
async def test_non_critical_trigger_skipped_during_action_cooldown_then_fires(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 7, 0)  # not a 15m boundary
    cfg = _seed(db)
    pos, _ = PaperBroker.open_position(
        db, cfg, symbol="ETH_USDT", direction="LONG", entry_type="MARKET",
        entry_price=2000.0, stop_loss=1900.0, take_profit=2200.0, risk_usdt=10.0,
        current_price=2000.0, now=now - timedelta(minutes=30),
    )
    PaperBroker.evaluate_price_tick(db, cfg, "ETH_USDT", 2060.0, now=now)  # ~+30% -> PNL_MILESTONE +25 (non-critical); slippage keeps it above 25
    pos = db.get(PaperPosition, pos.id)
    pos.last_action_at = now - timedelta(minutes=2)  # action 2 min ago -> cooldown (10 min) active
    db.commit()

    llm = _FakeLLMClient(HOLD)
    r1 = await run_position_manager_cycle(db, now=now, llm_client=llm, public_client=_FakePublicClient())
    assert r1["skipped_action_cooldown"] == 1
    assert r1["triggers_fired"] == 0
    assert llm.calls == 0

    # After cooldown ends, the same milestone is evaluated (it was not recorded as fired while skipped).
    r2 = await run_position_manager_cycle(db, now=now + timedelta(minutes=10), llm_client=llm, public_client=_FakePublicClient())
    assert r2["skipped_action_cooldown"] == 0
    assert r2["triggers_fired"] == 1
    assert llm.calls == 1


@pytest.mark.asyncio
async def test_critical_btc_shock_is_not_skipped_by_action_cooldown(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 7, 0)
    cfg = _seed(db)
    pos, _ = PaperBroker.open_position(
        db, cfg, symbol="ETH_USDT", direction="LONG", entry_type="MARKET",
        entry_price=2000.0, stop_loss=1900.0, take_profit=2200.0, risk_usdt=10.0,
        current_price=2000.0, now=now - timedelta(minutes=30),
    )
    PaperBroker.evaluate_price_tick(db, cfg, "ETH_USDT", 2060.0, now=now)
    pos = db.get(PaperPosition, pos.id)
    pos.last_action_at = now - timedelta(minutes=2)
    db.add(
        AppSetting(
            key=LATEST_BTC_MOVER_KEY,
            value=json.dumps({"reversal_alert": {"direction": "DOWN", "move_pct": -1.8}}),
        )
    )
    db.commit()

    llm = _FakeLLMClient(HOLD)
    res = await run_position_manager_cycle(db, now=now, llm_client=llm, public_client=_FakePublicClient())
    assert res["skipped_action_cooldown"] == 0
    assert res["triggers_fired"] == 1
    assert res["ai_actions"][0]["trigger"] == "BTC_SHOCK"
    assert llm.calls == 1
