"""Unit & API tests for Automation Phase 3 (Portfolio-Aware Entry Approval Agent)."""

from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from app.automation import (
    approve_and_route_setup,
    build_portfolio_state,
    evaluate_entry_with_ai,
    load_entry_approval_prompt,
    set_kill_switch,
    update_automation_config,
)
from app.core.market_mover import LATEST_BTC_MOVER_KEY
from app.models import AIDecisionLog, AppSetting, PaperPosition, TradeSetup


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
        self.last_payload = None

    async def post(self, url, headers=None, json=None):
        self.calls += 1
        self.last_url = url
        self.last_payload = json
        return self.resp


def _seed_keys_and_paper(db, **cfg_overrides):
    for k, v in [
        ("commandcode_api_key", "cc-test-key"),
        ("openrouter_api_key", "or-test-key"),
        (
            LATEST_BTC_MOVER_KEY,
            json.dumps(
                {
                    "regime": "TRENDING_UP",
                    "bias": "BULLISH",
                    "volatility": "NORMAL",
                    "btc_price": 92500.0,
                    "reversal_alert": None,
                }
            ),
        ),
    ]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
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
        "min_entry_confidence": 75,
        "paper_initial_balance_usdt": 1000.0,
        "max_risk_per_trade_pct": 1.0,
    }
    base.update(cfg_overrides)
    return update_automation_config(db, base)


def _make_setup(db, now: datetime, symbol="SOL_USDT", decision="LONG") -> TradeSetup:
    s = TradeSetup(
        symbol=symbol,
        strategy_used="TREND_PULLBACK",
        decision=decision,
        market_regime="TRENDING_UP",
        entry_type="MARKET",
        entry_price=Decimal("150.0"),
        stop_loss=Decimal("145.0"),
        take_profit=Decimal("165.0"),
        risk_reward_ratio=Decimal("3.0"),
        confidence=84,
        llm_provider="commandcode",
        llm_model="google/gemini-2.5-flash",
        invalidation_reason="Close below 145",
        rationale="Pullback to EMA21 with strong volume",
        status="OPEN",
        expires_at=now + timedelta(hours=12),
        features_snapshot={
            "ticker": {"lastPrice": 150.0, "fundingRate": 0.0001, "bid1": 149.98, "ask1": 150.02},
            "market_context": {"btc": {"ema_bias": "BULLISH_ALIGNED"}},
        },
        ai_payload={},
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


def test_load_entry_approval_prompt_reads_file():
    prompt = load_entry_approval_prompt()
    assert "OPEN_ORDER" in prompt
    # Size is decided by code now: the prompt must not ask the LLM for position_size_multiplier
    assert "position_size_multiplier" not in prompt
    assert "strategy_track_record" in prompt


@pytest.mark.asyncio
async def test_evaluate_entry_with_ai_sends_full_context_and_supports_cross_provider(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 14, 0, 0)
    # Override entry_agent to an OpenRouter model while Active Model is CommandCode
    cfg = _seed_keys_and_paper(db, entry_agent_model_id="anthropic/claude-3.7-sonnet")
    portfolio = build_portfolio_state(db, mode="PAPER", now=now)

    fake_client = _FakeLLMClient(
        json.dumps(
            {
                "decision": "OPEN_ORDER",
                "confidence": 86.0,
                "position_size_multiplier": 1.8,  # must be clamped to 1.0!
                "reasoning": "BTC bullish, slot portfolio masih kosong",
                "key_risks": ["Funding sedikit positif"],
            }
        )
    )

    dec = await evaluate_entry_with_ai(
        db,
        {"symbol": "SOL_USDT", "direction": "LONG", "entry_price": 150.0},
        portfolio,
        cfg=cfg,
        client=fake_client,
    )

    assert fake_client.calls == 1
    assert "openrouter.ai" in fake_client.last_url
    assert dec.decision == "OPEN_ORDER"
    assert dec.provider_used == "openrouter"
    assert dec.model_used == "anthropic/claude-3.7-sonnet"
    assert dec.position_size_multiplier == 1.0  # hard clamped
    assert dec.confidence == 86.0
    assert "btc_market_mover" in dec.input_snapshot["macro_context"]
    assert dec.input_snapshot["portfolio"]["remaining_position_slots"] == 3


@pytest.mark.asyncio
async def test_evaluate_entry_with_ai_fails_safe_to_skip_on_error(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 14, 0, 0)
    cfg = _seed_keys_and_paper(db)
    portfolio = build_portfolio_state(db, mode="PAPER", now=now)

    # HTTP 500 error -> fail-safe SKIP
    dec_err = await evaluate_entry_with_ai(
        db,
        {"symbol": "SOL_USDT", "direction": "LONG"},
        portfolio,
        cfg=cfg,
        client=_FakeLLMClient("Internal Server Error", status=500),
    )
    assert dec_err.decision == "SKIP"
    assert dec_err.raw_error is not None

    # Malformed JSON -> fail-safe SKIP
    dec_bad = await evaluate_entry_with_ai(
        db,
        {"symbol": "SOL_USDT", "direction": "LONG"},
        portfolio,
        cfg=cfg,
        client=_FakeLLMClient("not valid json at all", status=200),
    )
    assert dec_bad.decision == "SKIP"
    assert dec_bad.raw_error is not None


@pytest.mark.asyncio
async def test_approve_and_route_setup_skip_open_and_risk_reject(db_session):
    db, _, _ = db_session
    now = datetime(2026, 12, 7, 14, 0, 0)
    _seed_keys_and_paper(db)

    # 1. AI returns SKIP -> no PaperPosition opened, logged as SKIPPED
    setup_skip = _make_setup(db, now, symbol="ETH_USDT")
    out_skip = await approve_and_route_setup(
        db,
        setup_skip,
        current_price=150.0,
        client=_FakeLLMClient(
            json.dumps(
                {
                    "decision": "SKIP",
                    "confidence": 62.0,
                    "position_size_multiplier": 0.5,
                    "reasoning": "BTC dekat resistance kuat",
                    "key_risks": ["BTC resistance 4H"],
                }
            )
        ),
        now=now,
    )
    assert out_skip is not None
    assert out_skip.execution_status == "SKIPPED"
    assert out_skip.paper_position_id is None
    assert db.query(PaperPosition).count() == 0

    # 2. AI returns OPEN_ORDER -> routed to PaperBroker with scaled multiplier (0.7)
    setup_ok = _make_setup(db, now, symbol="SOL_USDT")
    out_ok = await approve_and_route_setup(
        db,
        setup_ok,
        current_price=150.0,
        spread_pct=0.03,
        client=_FakeLLMClient(
            json.dumps(
                {
                    "decision": "OPEN_ORDER",
                    "confidence": 85.0,
                    "position_size_multiplier": 0.7,
                    "reasoning": "Konfluensi kuat & eksposur aman",
                    "key_risks": ["Volatilitas moderat"],
                }
            )
        ),
        now=now,
    )
    assert out_ok is not None
    assert out_ok.execution_status == "EXECUTED"
    assert out_ok.paper_position_id is not None
    pos = db.get(PaperPosition, out_ok.paper_position_id)
    assert pos is not None
    # LLM multiplier (0.7) is ignored; without losing-streak reduction the size is full (1% of 1000)
    assert float(pos.risk_usdt) == pytest.approx(10.0)

    # 3. AI returns OPEN_ORDER while Kill Switch is active -> HardRiskEngine MUST reject!
    set_kill_switch(db, active=True, reason="Manual emergency pause")
    setup_blocked = _make_setup(db, now, symbol="ARB_USDT")
    out_blocked = await approve_and_route_setup(
        db,
        setup_blocked,
        current_price=150.0,
        client=_FakeLLMClient(
            json.dumps(
                {
                    "decision": "OPEN_ORDER",
                    "confidence": 95.0,
                    "position_size_multiplier": 1.0,
                    "reasoning": "Setup sempurna",
                    "key_risks": [],
                }
            )
        ),
        now=now,
    )
    assert out_blocked is not None
    assert out_blocked.execution_status == "REJECTED"
    assert out_blocked.reject_code == "KILL_SWITCH_ACTIVE"
    assert db.query(AIDecisionLog).count() == 3


def test_entry_agent_evaluate_api_endpoint(api_client, db_session, monkeypatch):
    from app.automation import entry_agent as ea_mod

    db, _, _ = db_session
    now = datetime(2026, 12, 7, 15, 0, 0)
    _seed_keys_and_paper(db)
    setup = _make_setup(db, now, symbol="AVAX_USDT")

    async def fake_eval(db_s, setup_payload, portfolio, **kwargs):
        return ea_mod.EntryAgentDecision(
            decision="OPEN_ORDER",
            confidence=88.0,
            position_size_multiplier=0.8,
            reasoning="Approved by mocked Entry Agent",
            key_risks=["Low risk"],
            provider_used="commandcode",
            model_used="google/gemini-2.5-flash",
            input_snapshot={},
        )

    monkeypatch.setattr(ea_mod, "evaluate_entry_with_ai", fake_eval)

    resp = api_client.post(f"/api/automation/entry-agent/evaluate/{setup.id}?current_price=150.0")
    assert resp.status_code == 200
    body = resp.json()
    assert body["execution_status"] == "EXECUTED"
    assert body["paper_position_id"] is not None


@pytest.mark.asyncio
async def test_losing_streak_size_reduction_configurable_in_settings(api_client, db_session):
    from app.automation.portfolio_state import PortfolioStateSnapshot

    db, _, _ = db_session
    _seed_keys_and_paper(db)

    # 1. Save custom losing-streak size reduction settings via /api/automation/config
    r_save = api_client.post(
        "/api/automation/config",
        json={"losing_streak_reduce_after": 4, "losing_streak_size_multiplier": 0.75},
    )
    assert r_save.status_code == 200
    cfg_json = r_save.json()
    assert cfg_json["losing_streak_reduce_after"] == 4
    assert cfg_json["losing_streak_size_multiplier"] == pytest.approx(0.75)

    setup_payload = {"symbol": "SOL_USDT", "direction": "LONG", "entry_price": 150.0, "stop_loss": 145.0, "take_profit": 165.0}
    ai_full_resp = json.dumps(
        {
            "decision": "OPEN_ORDER",
            "entry_type": "LIMIT",
            "confidence": 86.0,
            "position_size_multiplier": 1.0,
            "reasoning": "Setup kuat",
            "key_risks": [],
        }
    )

    # 2. Streak = 3 (< 4) -> size reduction NOT active, multiplier stays 1.0
    pf_3 = PortfolioStateSnapshot(
        captured_at=datetime(2026, 12, 10, 6, 30, 0),
        mode="PAPER",
        equity_usdt=1000.0,
        available_balance_usdt=1000.0,
        used_margin_usdt=0.0,
        consecutive_losses=3,
    )
    dec_3 = await evaluate_entry_with_ai(db, setup_payload, pf_3, client=_FakeLLMClient(ai_full_resp))
    assert dec_3.input_snapshot["portfolio"]["losing_streak_reduce_after"] == 4
    assert dec_3.input_snapshot["portfolio"]["losing_streak_size_reduction_active"] is False
    assert dec_3.position_size_multiplier == pytest.approx(1.0)

    # 3. Streak = 4 (>= 4) -> size reduction active, multiplier capped to 0.75
    pf_4 = PortfolioStateSnapshot(
        captured_at=datetime(2026, 12, 10, 6, 30, 0),
        mode="PAPER",
        equity_usdt=1000.0,
        available_balance_usdt=1000.0,
        used_margin_usdt=0.0,
        consecutive_losses=4,
    )
    dec_4 = await evaluate_entry_with_ai(db, setup_payload, pf_4, client=_FakeLLMClient(ai_full_resp))
    assert dec_4.input_snapshot["portfolio"]["losing_streak_size_reduction_active"] is True
    assert dec_4.position_size_multiplier == pytest.approx(0.75)

    # 4. Disable by setting losing_streak_reduce_after = 0 -> even at streak 5, stays 1.0
    r_off = api_client.post("/api/automation/config", json={"losing_streak_reduce_after": 0})
    assert r_off.status_code == 200
    assert r_off.json()["losing_streak_reduce_after"] == 0
    dec_off = await evaluate_entry_with_ai(db, setup_payload, pf_4, client=_FakeLLMClient(ai_full_resp))
    assert dec_off.input_snapshot["portfolio"]["losing_streak_size_reduction_active"] is False
    assert dec_off.position_size_multiplier == pytest.approx(1.0)
