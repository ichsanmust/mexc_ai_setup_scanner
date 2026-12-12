"""AI Critic (Tahap 2): runs only after the validator on FINAL levels, ADVISORY vs BLOCK mode, and robust parsing.

Data VPS (Des 2026): 65% penolakan Critic lama sudah tercakup Filter Searah BTC, ~30% jawaban terpotong
(fail-open), dan Critic dipanggil sebelum validator (boros token, menilai level mentah).
"""

import httpx
import pytest

from app.ai import analyzer as analyzer_mod
from app.ai.analyzer import critique_trade_setup, parse_critic_response
from app.core import telegram_notifier as tg_mod
from app.core.pipeline import ScanPipeline
from app.core.runtime_settings import resolve_runtime_settings
from app.models import AppSetting, ScanEvaluation, TradeSetup
from app.schemas import AISetupDecision
from tests.test_pipeline import _make_sample_candles


def _decision(symbol: str, strategy: str, *, stop_loss: float = 129.5, take_profit: float = 140.0) -> AISetupDecision:
    return AISetupDecision(
        symbol=symbol,
        strategy_used=strategy,
        decision="LONG",
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=131.5,
        stop_loss=stop_loss,
        take_profit=take_profit,
        risk_reward_ratio=round((take_profit - 131.5) / (131.5 - stop_loss), 2) if stop_loss < 131.5 else 2.0,
        confidence=86,
        invalidation_reason="Break below SL",
        rationale="Valid pullback",
    )


def _setup_pipeline(db_session, monkeypatch, mode: str, analyze_fn, critic_calls: list):
    from app.core import pipeline as pipeline_mod

    db, TestingSessionLocal, _ = db_session
    db.query(AppSetting).filter(AppSetting.key == "commandcode_api_key").first().value = "test-cmd-key"
    db.add(AppSetting(key="ai_critic_enabled", value="true", description="critic on"))
    db.add(AppSetting(key="ai_critic_mode", value=mode, description="critic mode"))
    db.add(AppSetting(key="btc_reversal_guard_enabled", value="false", description="off for critic test"))
    db.commit()
    monkeypatch.setattr(pipeline_mod, "SessionLocal", TestingSessionLocal)

    async def fake_get_top_pairs(self, top_n=None, min_quote_volume=None):
        pair = lambda s: {  # noqa: E731
            "symbol": s,
            "contract": {"symbol": s},
            "ticker": {"lastPrice": 132.0, "amount24": 50_000_000, "fundingRate": 0.0001, "holdVol": 5000},
            "amount24": 50_000_000,
        }
        return 2, [pair("GOOD_USDT"), pair("BAD_USDT")]

    async def fake_get_kline(self, symbol, interval="Min15", limit=250, start_ts=None, end_ts=None):
        return _make_sample_candles(80)

    async def fake_critic(snapshot, decision, llm_config, **kwargs):
        critic_calls.append((snapshot["symbol"], decision))
        if snapshot["symbol"] == "BAD_USDT":
            return {"verdict": "REJECT", "risk_flags": ["Dekat resistance makro 4H"], "reason": "Entry di bawah resistance makro", "skipped": False}
        return {"verdict": "APPROVE", "risk_flags": [], "reason": "Struktur bersih", "skipped": False}

    monkeypatch.setattr(pipeline_mod.MexcPublicClient, "get_top_pairs", fake_get_top_pairs)
    monkeypatch.setattr(pipeline_mod.MexcPublicClient, "get_kline", fake_get_kline)
    monkeypatch.setattr(pipeline_mod, "analyze_market_snapshot", analyze_fn)
    monkeypatch.setattr(pipeline_mod, "critique_trade_setup", fake_critic)
    return TestingSessionLocal


@pytest.mark.asyncio
async def test_advisory_mode_keeps_setup_with_critic_warning(db_session, monkeypatch):
    calls: list = []

    async def fake_analyze(snapshot, strategy, llm_config, client=None, timeout_seconds=None):
        return _decision(snapshot["symbol"], strategy, take_profit=136.5), {"mock": True}

    TestingSessionLocal = _setup_pipeline(db_session, monkeypatch, "ADVISORY", fake_analyze, calls)
    summary = await ScanPipeline().run_once(strategies=["TREND_PULLBACK"], top_n=2)
    assert summary["setups_created"] == 2

    v = TestingSessionLocal()
    try:
        by_sym = {s.symbol: s for s in v.query(TradeSetup).all()}
        assert by_sym["BAD_USDT"].ai_payload["ai_critic"]["verdict"] == "REJECT"
        assert by_sym["BAD_USDT"].ai_payload["ai_critic"]["mode"] == "ADVISORY"
        assert by_sym["GOOD_USDT"].ai_payload["ai_critic"]["verdict"] == "APPROVE"
        assert not v.query(ScanEvaluation).filter(ScanEvaluation.rejection_reason.like("[AI CRITIC]%")).count()
    finally:
        v.close()


@pytest.mark.asyncio
async def test_critic_skipped_when_validator_rejects_and_sees_final_levels(db_session, monkeypatch):
    calls: list = []

    async def fake_analyze(snapshot, strategy, llm_config, client=None, timeout_seconds=None):
        if snapshot["symbol"] == "BAD_USDT":
            # SL above entry for a LONG -> invalid geometry, validator rejects before any critic call
            return _decision(snapshot["symbol"], strategy, stop_loss=133.0, take_profit=136.0), {"mock": True}
        # TP 4.25R -> validator caps it at max(min_rr 1.8, tp_max_rr 2.0) = 2R
        return _decision(snapshot["symbol"], strategy, take_profit=140.0), {"mock": True}

    _setup_pipeline(db_session, monkeypatch, "BLOCK", fake_analyze, calls)
    summary = await ScanPipeline().run_once(strategies=["TREND_PULLBACK"], top_n=2)

    assert [sym for sym, _ in calls] == ["GOOD_USDT"]
    critic_decision = calls[0][1]
    assert critic_decision.take_profit < 140.0
    assert float(critic_decision.risk_reward_ratio) <= 2.0 + 1e-6  # final (capped) plan, not the raw 4.25R
    assert summary["setups_created"] == 1


def test_parse_critic_response_full_partial_and_garbage():
    full = parse_critic_response('{"verdict":"reject","risk_flags":["a","b"],"reason":"x"}')
    assert full == {"verdict": "REJECT", "risk_flags": ["a", "b"], "reason": "x", "skipped": False}

    cut = parse_critic_response('{"verdict":"REJECT","risk_flags":["Entry dekat resistance","cho')
    assert cut["verdict"] == "REJECT" and cut["partial"] is True
    assert cut["risk_flags"] == ["Entry dekat resistance"]

    assert parse_critic_response("", 'pikir dulu... {"verdict":"APPROVE"}')["verdict"] == "APPROVE"
    assert parse_critic_response('{"verd') is None
    assert parse_critic_response(None, None) is None


@pytest.mark.asyncio
async def test_critic_retries_with_bigger_budget_when_truncated(monkeypatch):
    sent_budgets: list[int] = []
    replies = iter(['{"verdict":', '{"verdict":"REJECT","risk_flags":["Spread lebar"],"reason":"Spread 0.4%"}'])

    async def fake_post(client, endpoint_url, headers, payload):
        sent_budgets.append(max(int(v) for k, v in payload.items() if "max" in k and "token" in k))
        return httpx.Response(200, json={"choices": [{"message": {"content": next(replies)}, "finish_reason": "length"}]})

    monkeypatch.setattr(analyzer_mod, "_post_llm_with_temp_fallback", fake_post)
    llm_cfg = {"api_key": "k", "base_url": "https://llm.test/v1", "model_id": "m", "provider": "openrouter"}
    async with httpx.AsyncClient() as client:
        res = await critique_trade_setup({"symbol": "X_USDT"}, _decision("X_USDT", "TREND_PULLBACK"), llm_cfg, client=client, max_tokens=512)

    assert res["verdict"] == "REJECT" and res["skipped"] is False and res["attempts"] == 2
    assert sent_budgets[0] >= analyzer_mod.CRITIC_MIN_TOKENS
    assert sent_budgets[1] > sent_budgets[0]


@pytest.mark.asyncio
async def test_critic_fail_open_after_retries(monkeypatch):
    async def fake_post(client, endpoint_url, headers, payload):
        return httpx.Response(200, json={"choices": [{"message": {"content": ""}}]})

    monkeypatch.setattr(analyzer_mod, "_post_llm_with_temp_fallback", fake_post)
    llm_cfg = {"api_key": "k", "base_url": "https://llm.test/v1", "model_id": "m", "provider": "openrouter"}
    async with httpx.AsyncClient() as client:
        res = await critique_trade_setup({"symbol": "X_USDT"}, _decision("X_USDT", "TREND_PULLBACK"), llm_cfg, client=client)
    assert res["verdict"] == "APPROVE" and res["skipped"] is True


def test_runtime_critic_mode_parsing(db_session):
    db, _, _ = db_session
    assert resolve_runtime_settings(db)["ai_critic_mode"] == "ADVISORY"
    db.add(AppSetting(key="ai_critic_mode", value="block", description="x"))
    db.commit()
    assert resolve_runtime_settings(db)["ai_critic_mode"] == "BLOCK"
    db.query(AppSetting).filter(AppSetting.key == "ai_critic_mode").first().value = "WHATEVER"
    db.commit()
    assert resolve_runtime_settings(db)["ai_critic_mode"] == "ADVISORY"


@pytest.mark.asyncio
async def test_telegram_new_setup_shows_critic_warning(monkeypatch):
    sent: list[str] = []

    async def fake_send(token, chat_id, text, client=None):
        sent.append(text)
        return True, "ok"

    monkeypatch.setattr(tg_mod, "send_telegram_message", fake_send)
    monkeypatch.setattr(tg_mod, "emit_agent_event", lambda *a, **k: None)
    rt = {"telegram_enabled": True, "telegram_bot_token": "t", "telegram_chat_id": "c"}
    base = {"symbol": "BAD_USDT", "decision": "LONG", "strategy_used": "TREND_PULLBACK", "entry_price": 1, "stop_loss": 0.9,
            "take_profit": 1.2, "risk_reward_ratio": 2.0, "confidence": 80}
    await tg_mod.notify_new_setup(rt, {**base, "ai_critic": {"verdict": "REJECT", "reason": "Dekat resistance <4H>"}})
    await tg_mod.notify_new_setup(rt, {**base, "ai_critic": {"verdict": "APPROVE", "reason": "ok"}})
    assert "Critic: berisiko" in sent[0] and "&lt;4H&gt;" in sent[0]
    assert "Critic" not in sent[1]
