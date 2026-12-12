"""Unit & API tests for Automation Phase 4 (Event-Driven AI Position Manager Agent)."""

from datetime import datetime, timedelta
import json

import pytest

from app.automation import (
    PaperBroker,
    PositionTrigger,
    compute_ai_vs_static_comparison,
    detect_position_trigger,
    evaluate_position_with_ai,
    load_position_manager_prompt,
    manage_paper_position,
    update_automation_config,
)
from app.models import AIModel, AppSetting, PaperPosition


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
        self.calls = 0
        self.last_url = ""

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        self.last_url = url
        return self.resp


def _setup_env(db, **cfg_overrides):
    for k, v in [
        ("commandcode_api_key", "cc-key"),
        ("openrouter_api_key", "or-key"),
        ("custom_llm_base_url", "https://custom.local/v1/chat/completions"),
        ("custom_llm_api_key", "custom-key"),
    ]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    if not db.query(AIModel).filter(AIModel.model_id == "custom/fast-pm").first():
        db.add(
            AIModel(
                name="Custom Fast PM",
                model_id="custom/fast-pm",
                provider="custom",
                is_active=False,
                is_custom=True,
            )
        )
    db.commit()

    base = {
        "enabled": True,
        "mode": "PAPER",
        "min_hold_minutes": 15,
        "position_action_cooldown_minutes": 10,
        "paper_initial_balance_usdt": 1000.0,
    }
    base.update(cfg_overrides)
    return update_automation_config(db, base)


def test_load_position_manager_prompt_reads_file():
    prompt = load_position_manager_prompt()
    assert "PARTIAL_CLOSE" in prompt
    assert "MOVE_SL" in prompt
    assert "CLOSE_NOW" in prompt


def test_detect_position_trigger_event_driven_rules():
    # Quiet mid-range tick -> no trigger (0 LLM tokens!)
    assert (
        detect_position_trigger(
            direction="LONG",
            entry_price=100.0,
            stop_loss=95.0,
            take_profit=110.0,
            current_price=101.0,
        )
        is None
    )

    # Opposing BTC reversal -> critical BTC_SHOCK
    t_btc = detect_position_trigger(
        direction="LONG",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        current_price=101.0,
        btc_reversal_direction="DOWN",
    )
    assert t_btc is not None
    assert t_btc.trigger_type == "BTC_SHOCK"
    assert t_btc.is_critical is True

    # Invalidation WARNING -> critical INVALIDATION_SIGNAL
    t_inv = detect_position_trigger(
        direction="LONG",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        current_price=99.0,
        invalidation_status="WARNING",
    )
    assert t_inv is not None
    assert t_inv.trigger_type == "INVALIDATION_SIGNAL"
    assert t_inv.is_critical is True

    # +50% to TP -> routine PNL_MILESTONE
    t_tp50 = detect_position_trigger(
        direction="LONG",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        current_price=105.5,
    )
    assert t_tp50 is not None
    assert t_tp50.trigger_type == "PNL_MILESTONE"
    assert t_tp50.is_critical is False

    # -60% drawdown to SL without BTC_SHOCK/INVALIDATION -> no panic trigger (respect initial SL breathing room)
    assert (
        detect_position_trigger(
            direction="LONG",
            entry_price=100.0,
            stop_loss=95.0,
            take_profit=110.0,
            current_price=97.0,
        )
        is None
    )

    # -75%+ drawdown to SL -> routine (non-critical) PNL_MILESTONE
    t_dd75 = detect_position_trigger(
        direction="LONG",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        current_price=96.0,
    )
    assert t_dd75 is not None
    assert t_dd75.trigger_type == "PNL_MILESTONE"
    assert t_dd75.is_critical is False

    # Routine candle close
    t_cc = detect_position_trigger(
        direction="LONG",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        current_price=101.0,
        candle_closed=True,
    )
    assert t_cc is not None
    assert t_cc.trigger_type == "CANDLE_CLOSE"
    assert t_cc.is_critical is False


@pytest.mark.asyncio
async def test_evaluate_position_with_ai_2tier_model_routing_and_failsafe(db_session):
    db, _, _ = db_session
    cfg = _setup_env(
        db,
        position_manager_routine_model_id="custom/fast-pm",
        position_manager_model_id="anthropic/claude-3.7-sonnet",  # openrouter in seed
    )

    # Routine trigger -> uses position_manager_routine (custom provider)
    c_routine = _FakeLLMClient(
        json.dumps(
            {
                "action": "HOLD",
                "confidence": 82.0,
                "new_stop_loss": None,
                "partial_close_pct": None,
                "move_sl_to_bep": False,
                "severe_invalidation": False,
                "reasoning": "Struktur masih sehat",
                "key_risks": [],
            }
        )
    )
    dec_r = await evaluate_position_with_ai(
        db,
        {"symbol": "SOL_USDT", "direction": "LONG"},
        PositionTrigger("CANDLE_CLOSE", "15m close", is_critical=False),
        cfg=cfg,
        client=c_routine,
    )
    assert dec_r.role_used == "position_manager_routine"
    assert dec_r.provider_used == "custom"
    assert "custom.local" in c_routine.last_url
    assert dec_r.action == "HOLD"

    # Critical trigger -> uses position_manager (openrouter provider)
    c_crit = _FakeLLMClient(
        json.dumps(
            {
                "action": "CLOSE_NOW",
                "confidence": 90.0,
                "new_stop_loss": None,
                "partial_close_pct": None,
                "move_sl_to_bep": False,
                "severe_invalidation": True,
                "reasoning": "BTC breakdown kuat",
                "key_risks": ["BTC flash dump"],
            }
        )
    )
    dec_c = await evaluate_position_with_ai(
        db,
        {"symbol": "SOL_USDT", "direction": "LONG"},
        PositionTrigger("BTC_SHOCK", "BTC -2%", is_critical=True),
        cfg=cfg,
        client=c_crit,
    )
    assert dec_c.role_used == "position_manager"
    assert dec_c.provider_used == "openrouter"
    assert "openrouter.ai" in c_crit.last_url
    assert dec_c.action == "CLOSE_NOW"
    assert dec_c.severe_invalidation is True

    # Fail-safe HOLD on HTTP 500
    dec_err = await evaluate_position_with_ai(
        db,
        {"symbol": "SOL_USDT", "direction": "LONG"},
        PositionTrigger("BTC_SHOCK", "BTC -2%", is_critical=True),
        cfg=cfg,
        client=_FakeLLMClient("Server error", status=500),
    )
    assert dec_err.action == "HOLD"
    assert dec_err.raw_error is not None


@pytest.mark.asyncio
async def test_manage_paper_position_partial_bep_anti_panic_and_comparison(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 15, 0, 0)
    cfg = _setup_env(db)

    # Position 1: AI-managed (PARTIAL_CLOSE 50% + auto SL->BEP, then AI CLOSE_NOW)
    pos1, _ = PaperBroker.open_position(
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
        now=now,
    )

    # 1. Early panic CLOSE_NOW at +5 min without severe_invalidation -> blocked by HardRiskEngine!
    res_panic = await manage_paper_position(
        db,
        pos1.id,
        101.0,
        client=_FakeLLMClient(
            json.dumps(
                {
                    "action": "CLOSE_NOW",
                    "confidence": 70.0,
                    "new_stop_loss": None,
                    "partial_close_pct": None,
                    "move_sl_to_bep": False,
                    "severe_invalidation": False,
                    "reasoning": "Sedikit ragu",
                    "key_risks": ["Noise"],
                }
            )
        ),
        now=now + timedelta(minutes=5),
    )
    assert res_panic["execution"]["execution_status"] == "REJECTED"
    assert res_panic["execution"]["reject_code"] == "MIN_HOLD_TIME"

    # 2. At +25 min, price hits 106 -> AI decides PARTIAL_CLOSE 50% + move_sl_to_bep=True
    res_partial = await manage_paper_position(
        db,
        pos1.id,
        106.0,
        trigger=PositionTrigger("PNL_MILESTONE", "+60% TP", is_critical=False),
        client=_FakeLLMClient(
            json.dumps(
                {
                    "action": "PARTIAL_CLOSE",
                    "confidence": 85.0,
                    "new_stop_loss": None,
                    "partial_close_pct": 50.0,
                    "move_sl_to_bep": True,
                    "severe_invalidation": False,
                    "reasoning": "Amankan 50% profit & geser SL ke BEP",
                    "key_risks": ["Resistance lokal 107"],
                }
            )
        ),
        now=now + timedelta(minutes=25),
    )
    assert res_partial["execution"]["execution_status"] == "EXECUTED"
    assert res_partial["bep_moved"] is True
    db.refresh(pos1)
    assert pos1.status == "PARTIAL"
    assert float(pos1.stop_loss) > 100.0

    # 3. Close remaining pos1 via AI CLOSE_NOW at 108
    res_close = await manage_paper_position(
        db,
        pos1.id,
        108.0,
        client=_FakeLLMClient(
            json.dumps(
                {
                    "action": "CLOSE_NOW",
                    "confidence": 88.0,
                    "new_stop_loss": None,
                    "partial_close_pct": None,
                    "move_sl_to_bep": False,
                    "severe_invalidation": False,
                    "reasoning": "Momentum melemah dekat TP",
                    "key_risks": [],
                }
            )
        ),
        now=now + timedelta(minutes=45),
    )
    assert res_close["execution"]["execution_status"] == "EXECUTED"

    # Position 2: Purely static SL hit (no AI management)
    pos2, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="ETH_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=2000.0,
        stop_loss=1950.0,
        take_profit=2100.0,
        risk_usdt=10.0,
        current_price=2000.0,
        now=now,
    )
    PaperBroker.evaluate_price_tick(db, cfg, "ETH_USDT", 1945.0, low=1945.0, now=now + timedelta(minutes=30))

    comp = compute_ai_vs_static_comparison(db)
    assert comp["ai_managed"]["trades"] == 1
    assert comp["ai_managed"]["wins"] == 1
    assert comp["ai_managed"]["total_pnl_usdt"] > 0
    assert comp["static_rules"]["trades"] == 1
    assert comp["static_rules"]["losses"] == 1
    assert comp["static_rules"]["total_pnl_usdt"] < 0


def test_position_manager_api_and_comparison_endpoints(api_client, db_session, monkeypatch):
    from app.automation import position_manager as pm_mod

    db, _, _ = db_session
    now = datetime(2026, 12, 7, 16, 0, 0)
    cfg = _setup_env(db)
    pos, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="ARB_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=1.0,
        stop_loss=0.95,
        take_profit=1.15,
        risk_usdt=10.0,
        current_price=1.0,
        now=now - timedelta(minutes=30),
    )

    async def fake_eval_pm(db_s, pos_payload, trigger, **kwargs):
        return pm_mod.PositionManagerDecision(
            action="MOVE_SL",
            confidence=84.0,
            new_stop_loss=1.01,
            reasoning="Trail SL above entry",
            key_risks=[],
            provider_used="commandcode",
            model_used="google/gemini-2.5-flash",
            role_used="position_manager",
            input_snapshot={},
        )

    monkeypatch.setattr(pm_mod, "evaluate_position_with_ai", fake_eval_pm)

    r_eval = api_client.post(f"/api/automation/position-manager/evaluate/{pos.id}?mark_price=1.08")
    assert r_eval.status_code == 200
    assert r_eval.json()["execution"]["execution_status"] == "EXECUTED"

    r_comp = api_client.get("/api/automation/paper/comparison")
    assert r_comp.status_code == 200
    assert "ai_managed" in r_comp.json()
    assert "static_rules" in r_comp.json()


@pytest.mark.asyncio
async def test_drawdown_anti_panic_guardrail_blocks_loss_zone_move_sl_without_btc_shock(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 10, 6, 0, 0)
    cfg = _setup_env(db)

    pos, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="WIF_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=0.1200,
        stop_loss=0.1144,
        take_profit=0.1320,
        risk_usdt=10.0,
        current_price=0.1200,
        now=now - timedelta(minutes=60),
    )

    fake_move_sl = _FakeLLMClient(
        json.dumps(
            {
                "action": "MOVE_SL",
                "confidence": 82.0,
                "new_stop_loss": 0.1145,
                "partial_close_pct": None,
                "move_sl_to_bep": False,
                "severe_invalidation": False,
                "reasoning": "Drawdown dalam, perketat SL ke 0.1145",
                "key_risks": ["Support tipis"],
            }
        )
    )

    # 1. Calm drawdown (PNL_MILESTONE, no BTC_SHOCK, not INVALIDATED) -> MOVE_SL in loss zone is overridden to HOLD
    res_calm = await manage_paper_position(
        db,
        pos.id,
        mark_price=0.1165,
        trigger=PositionTrigger("PNL_MILESTONE", "Evaluasi rutin drawdown", is_critical=False),
        client=fake_move_sl,
        now=now,
    )
    db.refresh(pos)
    assert res_calm["decision"]["action"] == "HOLD"
    assert "Guardrail Anti-Panik Drawdown" in res_calm["decision"]["reasoning"]
    assert float(pos.stop_loss) == pytest.approx(0.1144)

    # 2. With real BTC_SHOCK trigger -> defensive MOVE_SL in loss zone IS allowed
    res_shock = await manage_paper_position(
        db,
        pos.id,
        mark_price=0.1165,
        trigger=PositionTrigger("BTC_SHOCK", "BTC reversal DOWN berlawanan dengan LONG", is_critical=True),
        client=fake_move_sl,
        now=now + timedelta(minutes=15),
    )
    db.refresh(pos)
    assert res_shock["decision"]["action"] == "MOVE_SL"
    assert res_shock["execution"]["execution_status"] == "EXECUTED"
    assert float(pos.stop_loss) == pytest.approx(0.1145)


@pytest.mark.asyncio
async def test_profit_anti_over_partial_guardrail_protects_upside_without_btc_shock(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 10, 6, 15, 0)
    cfg = _setup_env(db)

    pos, _ = PaperBroker.open_position(
        db,
        cfg,
        symbol="ARB_USDT",
        direction="LONG",
        entry_type="MARKET",
        entry_price=1.0,
        stop_loss=0.95,
        take_profit=1.10,
        risk_usdt=10.0,
        current_price=1.0,
        now=now - timedelta(minutes=60),
    )

    # 1. Early PARTIAL_CLOSE at +30% TP (1.03) without BTC_SHOCK -> HOLD (size stays 100%, SL stays at the
    #    initial level: no SL->BEP redirect any more, replay shows BEP lowers results)
    res_early = await manage_paper_position(
        db,
        pos.id,
        mark_price=1.03,
        trigger=PositionTrigger("PNL_MILESTONE", "Profit +30% TP", is_critical=False),
        client=_FakeLLMClient(
            json.dumps(
                {
                    "action": "PARTIAL_CLOSE",
                    "confidence": 80.0,
                    "new_stop_loss": None,
                    "partial_close_pct": 50.0,
                    "move_sl_to_bep": True,
                    "severe_invalidation": False,
                    "reasoning": "Ambil partial cepat di +30%",
                    "key_risks": [],
                }
            )
        ),
        now=now,
    )
    db.refresh(pos)
    assert res_early["decision"]["action"] == "HOLD"
    assert "Guardrail Anti-Over-Partial" in res_early["decision"]["reasoning"]
    assert float(pos.remaining_qty) == pytest.approx(float(pos.initial_qty))
    assert float(pos.stop_loss) == pytest.approx(0.95)

    # 2. At +60% TP (1.06), oversized PARTIAL_CLOSE 70% without BTC_SHOCK -> clamped to 50%
    res_clamped = await manage_paper_position(
        db,
        pos.id,
        mark_price=1.06,
        trigger=PositionTrigger("PNL_MILESTONE", "Profit +60% TP", is_critical=False),
        client=_FakeLLMClient(
            json.dumps(
                {
                    "action": "PARTIAL_CLOSE",
                    "confidence": 85.0,
                    "new_stop_loss": None,
                    "partial_close_pct": 70.0,
                    "move_sl_to_bep": True,
                    "severe_invalidation": False,
                    "reasoning": "Ambil 70% di +60% TP",
                    "key_risks": [],
                }
            )
        ),
        now=now + timedelta(minutes=20),
    )
    db.refresh(pos)
    assert res_clamped["decision"]["action"] == "PARTIAL_CLOSE"
    assert res_clamped["decision"]["partial_close_pct"] == pytest.approx(50.0)
    assert float(pos.remaining_qty) == pytest.approx(float(pos.initial_qty) * 0.5)
