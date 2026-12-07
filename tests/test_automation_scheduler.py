"""Unit tests for the event-driven Position Manager background scheduler."""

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


def _seed_paper_env(db):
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
async def test_scheduler_zero_llm_calls_when_off_or_quiet(db_session):
    db, _, _ = db_session
    clear_scheduler_trigger_cache()
    now = datetime(2026, 12, 7, 10, 7, 0)  # non-15m boundary

    llm = _FakeLLMClient("{}")
    res_off = await run_position_manager_cycle(db, now=now, llm_client=llm)
    assert res_off["triggers_fired"] == 0
    assert llm.calls == 0

    cfg = _seed_paper_env(db)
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
        now=now - timedelta(minutes=25),
    )
    # Mark price slightly up (+10% to TP) -> below +25% milestone & not 15m close -> 0 LLM calls!
    PaperBroker.evaluate_price_tick(db, cfg, "SOL_USDT", 101.0, now=now)
    res_quiet = await run_position_manager_cycle(db, now=now, llm_client=llm)
    assert res_quiet["positions_checked"] == 1
    assert res_quiet["triggers_fired"] == 0
    assert llm.calls == 0


@pytest.mark.asyncio
async def test_scheduler_milestone_dedup_and_btc_shock_override(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 10, 7, 0)
    cfg = _seed_paper_env(db)

    pos, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="ETH_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=2000.0,
        stop_loss=1900.0,
        take_profit=2200.0,
        risk_usdt=10.0,
        current_price=2000.0,
        now=now - timedelta(minutes=30),
    )

    # Price hits +50% to TP (2105)
    PaperBroker.evaluate_price_tick(db, cfg, "ETH_USDT", 2105.0, now=now)
    llm_partial = _FakeLLMClient(
        json.dumps(
            {
                "action": "PARTIAL_CLOSE",
                "confidence": 85.0,
                "new_stop_loss": None,
                "partial_close_pct": 50.0,
                "move_sl_to_bep": True,
                "severe_invalidation": False,
                "reasoning": "TP50 tercapai, amankan sebagian & geser SL ke BEP",
                "key_risks": [],
            }
        )
    )

    # 1st run -> fires PNL_MILESTONE:TP50 and executes PARTIAL_CLOSE + BEP
    r1 = await run_position_manager_cycle(db, now=now, llm_client=llm_partial)
    assert r1["triggers_fired"] == 1
    assert llm_partial.calls == 1
    assert r1["ai_actions"][0]["action"] == "PARTIAL_CLOSE"
    assert r1["ai_actions"][0]["bep_moved"] is True

    # 2nd run 1 minute later at same +50% level -> DEDUPLICATED (0 extra LLM calls!)
    r2 = await run_position_manager_cycle(db, now=now + timedelta(minutes=1), llm_client=llm_partial)
    assert r2["triggers_fired"] == 0
    assert r2["skipped_dedup"] == 1
    assert llm_partial.calls == 1

    # BTC reversal DOWN alert arrives -> NEW critical BTC_SHOCK trigger fires immediately!
    db.add(
        AppSetting(
            key=LATEST_BTC_MOVER_KEY,
            value=json.dumps({"reversal_alert": {"direction": "DOWN", "move_pct": -1.8}}),
        )
    )
    db.commit()

    llm_close = _FakeLLMClient(
        json.dumps(
            {
                "action": "CLOSE_NOW",
                "confidence": 90.0,
                "new_stop_loss": None,
                "partial_close_pct": None,
                "move_sl_to_bep": False,
                "severe_invalidation": True,
                "reasoning": "BTC reversal turun tajam, amankan sisa profit",
                "key_risks": ["BTC flash dump"],
            }
        )
    )
    r3 = await run_position_manager_cycle(db, now=now + timedelta(minutes=2), llm_client=llm_close)
    assert r3["triggers_fired"] == 1
    assert llm_close.calls == 1
    assert r3["ai_actions"][0]["trigger"] == "BTC_SHOCK"
    assert r3["ai_actions"][0]["execution_status"] == "EXECUTED"

    db.refresh(pos)
    assert pos.status == "CLOSED"
