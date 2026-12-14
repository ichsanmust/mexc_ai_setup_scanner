"""Optimasi AI Automation dari analisa paper 7-11 Des 2026 (P1-P5).

P1: Position Manager tidak lagi memindah SL ke BEP pada pemicu non-kritis (milestone +25% dihapus, guardrail Anti-BEP,
    anti-over-partial tanpa redirect BEP). P2: prompt Entry Agent. P3: migrasi setting risk. P5: skrip audit read-only.
Semua test memakai LLM palsu; tidak ada panggilan jaringan/MEXC.
"""

from datetime import datetime, timedelta
import json
from pathlib import Path
import re

import pytest

from app.automation import PaperBroker, PositionTrigger, detect_position_trigger, manage_paper_position
from app.automation.config import update_automation_config
from app.automation.position_manager import (
    BEP_ZONE_MAX_LOCK_R,
    PNL_MILESTONES_TP,
    compute_sl_lock_r,
    load_position_manager_prompt,
)
from app.automation.entry_agent import load_entry_approval_prompt
from app.models import AppSetting
from scripts.analyze_automation import (
    capped_tp,
    classify_move_sl,
    entry_group,
    go_no_go,
    hold_outcome,
    profit_factor,
)

ROOT = Path(__file__).resolve().parents[1]


class _FakeResp:
    def __init__(self, content: str):
        self.status_code = 200
        self.is_error = False
        self.text = content
        self._content = content

    def json(self):
        return {"choices": [{"message": {"content": self._content}, "finish_reason": "stop"}]}


class _FakeLLMClient:
    def __init__(self, decision: dict):
        self.resp = _FakeResp(json.dumps(decision))
        self.calls = 0

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        return self.resp


def _decision(action: str, **kw) -> dict:
    base = {
        "action": action,
        "confidence": 80.0,
        "new_stop_loss": None,
        "new_take_profit": None,
        "remove_take_profit": False,
        "partial_close_pct": None,
        "move_sl_to_bep": False,
        "severe_invalidation": False,
        "reasoning": "uji",
        "key_risks": [],
    }
    base.update(kw)
    return base


def _env(db):
    for k, v in [("commandcode_api_key", "cc-key"), ("openrouter_api_key", "or-key")]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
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


def _open_long(db, cfg, now):
    pos, _ = PaperBroker.open_position(
        db, cfg, symbol="ARB_USDT", direction="LONG", entry_type="MARKET",
        entry_price=1.0, stop_loss=0.95, take_profit=1.10, risk_usdt=10.0,
        current_price=1.0, now=now - timedelta(minutes=60),
    )
    return pos


# ---------------------------------------------------------------- P1


def test_profit_milestone_starts_at_50_pct_to_tp():
    assert PNL_MILESTONES_TP == (50, 75)
    kw = dict(direction="LONG", entry_price=100.0, stop_loss=95.0, take_profit=110.0)
    assert detect_position_trigger(current_price=103.0, **kw) is None  # +30% -> no LLM call any more
    t50 = detect_position_trigger(current_price=105.5, **kw)
    assert t50 is not None and t50.trigger_type == "PNL_MILESTONE" and not t50.is_critical


def test_compute_sl_lock_r_long_and_short():
    assert compute_sl_lock_r("LONG", 100.0, 95.0, 100.0) == pytest.approx(0.0)
    assert compute_sl_lock_r("LONG", 100.0, 95.0, 102.5) == pytest.approx(0.5)
    assert compute_sl_lock_r("LONG", 100.0, 95.0, 97.5) == pytest.approx(-0.5)
    assert compute_sl_lock_r("SHORT", 100.0, 105.0, 99.0) == pytest.approx(0.2)
    assert compute_sl_lock_r("SHORT", 100.0, 100.0, 99.0) is None


@pytest.mark.asyncio
async def test_anti_bep_guardrail_turns_milestone_move_sl_to_bep_into_hold(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 12, 9, 0, 0)
    cfg = _env(db)
    pos = _open_long(db, cfg, now)
    entry = float(pos.avg_entry_price)
    bep = round(entry * 1.001, 8)

    res = await manage_paper_position(
        db, pos.id, mark_price=1.06,
        trigger=PositionTrigger("PNL_MILESTONE", "Profit +60% TP", is_critical=False),
        client=_FakeLLMClient(_decision("MOVE_SL", new_stop_loss=bep)), now=now,
    )
    db.refresh(pos)
    assert res["decision"]["action"] == "HOLD"
    assert "Guardrail Anti-BEP" in res["decision"]["reasoning"]
    assert float(pos.stop_loss) == pytest.approx(0.95)  # initial SL untouched


@pytest.mark.asyncio
async def test_anti_bep_guardrail_also_blocks_bep_runner_tp_extension(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 12, 9, 0, 0)
    cfg = _env(db)
    pos = _open_long(db, cfg, now)
    entry = float(pos.avg_entry_price)

    res = await manage_paper_position(
        db, pos.id, mark_price=1.08,
        trigger=PositionTrigger("PNL_MILESTONE", "Profit +80% TP", is_critical=False),
        client=_FakeLLMClient(_decision("MOVE_SL", new_stop_loss=round(entry * 1.002, 8), new_take_profit=1.15)),
        now=now,
    )
    db.refresh(pos)
    assert res["decision"]["action"] == "HOLD"
    assert res["decision"]["new_take_profit"] is None
    assert float(pos.take_profit) == pytest.approx(1.10)


@pytest.mark.asyncio
async def test_profit_lock_beyond_bep_zone_is_still_allowed(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 12, 9, 0, 0)
    cfg = _env(db)
    pos = _open_long(db, cfg, now)
    entry = float(pos.avg_entry_price)
    lock_sl = round(entry + 0.5 * (entry - 0.95), 6)  # +0.5R > BEP_ZONE_MAX_LOCK_R
    assert compute_sl_lock_r("LONG", entry, 0.95, lock_sl) > BEP_ZONE_MAX_LOCK_R

    res = await manage_paper_position(
        db, pos.id, mark_price=1.08,
        trigger=PositionTrigger("PNL_MILESTONE", "Profit +80% TP", is_critical=False),
        client=_FakeLLMClient(_decision("MOVE_SL", new_stop_loss=lock_sl)), now=now,
    )
    db.refresh(pos)
    assert res["decision"]["action"] == "MOVE_SL"
    assert res["execution"]["execution_status"] == "EXECUTED"
    assert float(pos.stop_loss) == pytest.approx(lock_sl)


@pytest.mark.asyncio
async def test_critical_btc_shock_may_still_move_sl_to_bep(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 12, 9, 0, 0)
    cfg = _env(db)
    pos = _open_long(db, cfg, now)
    bep = round(float(pos.avg_entry_price) * 1.001, 8)

    res = await manage_paper_position(
        db, pos.id, mark_price=1.04,
        trigger=PositionTrigger("BTC_SHOCK", "BTC reversal DOWN berlawanan dengan LONG", is_critical=True),
        client=_FakeLLMClient(_decision("MOVE_SL", new_stop_loss=bep)), now=now,
    )
    db.refresh(pos)
    assert res["decision"]["action"] == "MOVE_SL"
    assert float(pos.stop_loss) == pytest.approx(bep)


@pytest.mark.asyncio
async def test_early_partial_becomes_hold_without_bep_redirect(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 12, 9, 0, 0)
    cfg = _env(db)
    pos = _open_long(db, cfg, now)

    res = await manage_paper_position(
        db, pos.id, mark_price=1.03,
        trigger=PositionTrigger("PNL_MILESTONE", "Profit +30% TP", is_critical=False),
        client=_FakeLLMClient(_decision("PARTIAL_CLOSE", partial_close_pct=50.0, move_sl_to_bep=True)), now=now,
    )
    db.refresh(pos)
    assert res["decision"]["action"] == "HOLD"
    assert res["bep_moved"] is False
    assert float(pos.stop_loss) == pytest.approx(0.95)
    assert float(pos.remaining_qty) == pytest.approx(float(pos.initial_qty))


def test_position_manager_prompt_no_longer_asks_for_bep():
    prompt = load_position_manager_prompt()
    assert "kunci dengan MOVE_SL ke BEP" not in prompt
    assert "Paling tepat untuk mengunci profit atau BEP" not in prompt
    assert "Jangan memindah SL ke BEP" in prompt


# ---------------------------------------------------------------- P2


def test_entry_prompt_does_not_skip_on_grade_label_or_repeat_btc_filter():
    prompt = load_entry_approval_prompt()
    assert "SKIP bila setup B-grade" not in prompt
    assert "bukan alasan SKIP" in prompt
    assert "Jangan SKIP hanya karena alasan makro BTC yang sama" in prompt
    assert "OPEN_ORDER" in prompt and "strategy_track_record" in prompt


# ---------------------------------------------------------------- P3


def test_risk_tuning_migration_values_and_scope():
    sql = (ROOT / "update_database" / "20261212_automation_risk_tuning.sql").read_text(encoding="utf-8")
    body = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    assert re.search(r"`max_risk_per_trade_pct`\s*=\s*1\.00", body)
    assert re.search(r"`max_daily_loss_pct`\s*=\s*5\.00", body)
    assert re.search(r"`symbol_sl_cooldown_minutes`\s*=\s*120", body)
    assert "WHERE `id` = 1" in body
    # Must never touch mode / enabled / kill switch / live trading flags.
    for forbidden in ("`mode`", "`enabled`", "kill_switch", "mexc_trading_enabled", "LIVE"):
        assert forbidden not in body


def test_risk_tuning_values_pass_config_clamps(db_session):
    db, _, _ = db_session
    cfg = update_automation_config(
        db, {"max_risk_per_trade_pct": 1.0, "max_daily_loss_pct": 5.0, "symbol_sl_cooldown_minutes": 120}
    )
    assert float(cfg.max_risk_per_trade_pct) == pytest.approx(1.0)
    assert float(cfg.max_daily_loss_pct) == pytest.approx(5.0)
    assert cfg.symbol_sl_cooldown_minutes == 120
    assert cfg.mode == "OFF" and cfg.enabled is False  # migration values do not switch automation on


# ---------------------------------------------------------------- P5


def test_entry_group_classification():
    assert entry_group({"action": "OPEN_ORDER", "status": "EXECUTED"}) == "APPROVE"
    assert entry_group({"action": "OPEN_ORDER", "status": "REJECTED"}) == "RISK_REJECT"
    assert entry_group({"action": "SKIP", "status": "SKIPPED", "reasoning": "B-grade"}) == "SKIP_LLM"
    assert entry_group({"action": "SKIP", "status": "SKIPPED", "reasoning": "Fail-safe SKIP: x"}) == "SKIP_FAILSAFE"


def test_classify_move_sl_and_capped_tp():
    assert classify_move_sl("LONG", 100.0, 95.0, 97.0) == "MOVE_SL_LOSS"
    assert classify_move_sl("LONG", 100.0, 95.0, 100.1) == "MOVE_SL_BEP"
    assert classify_move_sl("SHORT", 100.0, 105.0, 97.0) == "MOVE_SL_PROFIT"
    assert capped_tp("LONG", 100.0, 95.0, 120.0, 2.0) == pytest.approx(110.0)
    assert capped_tp("SHORT", 100.0, 105.0, 95.0, 2.0) == pytest.approx(95.0)
    assert capped_tp("LONG", 100.0, 95.0, 120.0, None) == pytest.approx(120.0)


def _c(t, high, low, close):
    return {"time": t, "high": high, "low": low, "close": close}


def test_hold_outcome_sl_first_tp_and_limit_fill():
    kw = dict(direction="LONG", entry=100.0, stop_loss=95.0, take_profit=110.0, start_ts=0)
    assert hold_outcome([_c(0, 111, 94, 100)], **kw) == ("SL", -1.0)  # same candle -> SL (conservative)
    assert hold_outcome([_c(0, 103, 99, 102), _c(300, 111, 101, 110)], **kw) == ("TP", 2.0)
    assert hold_outcome([], **kw)[0] == "NO_DATA"
    limit = hold_outcome([_c(0, 105, 101, 104), _c(300, 104, 100, 101)], need_fill=True, expires_ts=100, **kw)
    assert limit == ("NO_FILL", 0.0)


def test_go_no_go_gate():
    assert go_no_go([1.0, -1.0] * 10)["go"] is False  # too few trades
    r = go_no_go([2.0] * 20 + [-1.0] * 30)
    assert r["closed_trades"] == 50 and r["pf_r"] == pytest.approx(1.33) and r["go"] is True
    assert profit_factor([-1.0, -1.0]) == 0.0


# ---------------------------------------------------------------- Track record sampel kecil (2026-12-14)


def _closed_strategy_trade(db, strategy, direction, pnl, risk=1.0):
    from datetime import datetime, timedelta
    from decimal import Decimal

    from app.models import PaperPosition, TradeSetup

    now = datetime(2026, 12, 14, 0, 0, 0)
    setup = TradeSetup(
        symbol="ENA_USDT", strategy_used=strategy, decision=direction, market_regime="TRENDING_UP",
        entry_type="LIMIT", entry_price=Decimal("1"), stop_loss=Decimal("0.9"), take_profit=Decimal("1.2"),
        risk_reward_ratio=Decimal("2.0"), confidence=80, invalidation_reason="x", rationale="x",
        status="HIT_TP" if pnl > 0 else "HIT_SL", created_at=now, updated_at=now, expires_at=now + timedelta(hours=12), features_snapshot={}, ai_payload={},
    )
    db.add(setup)
    db.flush()
    db.add(PaperPosition(
        setup_id=setup.id, symbol="ENA_USDT", direction=direction, entry_type="LIMIT", leverage=5,
        initial_qty=Decimal("1"), remaining_qty=Decimal("0"), margin_usdt=Decimal("1"),
        risk_usdt=Decimal(str(risk)), requested_entry_price=Decimal("1"), avg_entry_price=Decimal("1"),
        stop_loss=Decimal("0.9"), initial_stop_loss=Decimal("0.9"), take_profit=Decimal("1.2"),
        realized_pnl_usdt=Decimal(str(pnl)), status="CLOSED", close_reason="TP" if pnl > 0 else "SL",
        opened_at=now - timedelta(hours=1), closed_at=now, created_at=now - timedelta(hours=2),
    ))
    db.commit()


def test_track_record_hides_stats_below_min_sample(db_session):
    """Sampel < 10 trade: Entry Agent hanya melihat jumlah, bukan win rate/avg R (paper 14 Des: qwen SKIP di 5 trade)."""
    from app.automation.entry_agent import TRACK_RECORD_MIN_SAMPLE, _collect_strategy_track_record

    db, _, _ = db_session
    assert TRACK_RECORD_MIN_SAMPLE == 10
    for pnl in (1.0, -1.0, -1.0, -1.0, -1.0):
        _closed_strategy_trade(db, "INTRADAY_BREAKOUT_RETEST", "SHORT", pnl)

    tr = _collect_strategy_track_record(db, "INTRADAY_BREAKOUT_RETEST", "LONG")
    assert tr["closed_trades"] == 5 and tr["sample_status"] == "BELUM_CUKUP"
    assert "win_rate_pct" not in tr and "avg_r" not in tr
    same = tr["same_direction"]
    assert same["closed_trades"] == 0 and same["sample_status"] == "BELUM_CUKUP" and "win_rate_pct" not in same

    for pnl in (2.0, -1.0, -1.0, 2.0, -1.0):
        _closed_strategy_trade(db, "INTRADAY_BREAKOUT_RETEST", "SHORT", pnl)
    tr = _collect_strategy_track_record(db, "INTRADAY_BREAKOUT_RETEST", "SHORT")
    assert tr["closed_trades"] == 10 and tr["sample_status"] == "CUKUP"
    assert tr["win_rate_pct"] == 30.0 and tr["avg_r"] == pytest.approx(-0.2)
    assert tr["same_direction"]["sample_status"] == "CUKUP"


def test_entry_prompt_treats_small_sample_as_neutral():
    prompt = load_entry_approval_prompt()
    assert "BELUM_CUKUP" in prompt
    assert "bukan** alasan SKIP" in prompt
    assert "sampel ≥ 10" not in prompt
