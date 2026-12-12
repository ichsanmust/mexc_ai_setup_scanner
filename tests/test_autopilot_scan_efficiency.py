"""Efficiency/correctness fixes for AI Hunter + Autopilot + Hybrid Event Radar scans.

A. Stage-1 OI delta is reused in Stage-3 (not lost to the <60s re-compute window).
B. NO_TRADE memo: same pair+strategy is not re-sent to the LLM until its LTF candle closes.
C. Active setup on same symbol+strategy is skipped before the LLM call.
D. Scheduled scan that is SKIPPED (lock busy) is retried instead of waiting a full interval.
E. Hybrid radar queue drops only pairs Autopilot analyzed (others stay queued).
"""

import asyncio
from datetime import timedelta
from decimal import Decimal
import json
import time

import pytest

from app.models import AppSetting, ScanEvaluation, TradeSetup, utcnow

STRATS = ["TREND_PULLBACK", "BREAKOUT_MOMENTUM", "MEAN_REVERSION_SCALP"]


def _ticker(**kw):
    base = {
        "lastPrice": 100.0,
        "amount24": 50_000_000.0,
        "high24Price": 110.0,
        "lower24Price": 95.0,
        "riseFallRate": 0.04,
        "fundingRate": 0.0001,
        "holdVol": 1_000_000.0,
        "bid1": 99.99,
        "ask1": 100.01,
    }
    base.update(kw)
    return base


def _make_candles(base_price: float = 100.0, n: int = 120):
    start_ts = 1_700_000_000
    candles = []
    price = base_price
    for i in range(n):
        price *= 1.001 if i % 3 != 0 else 0.999
        candles.append(
            {
                "time": start_ts + i * 900,
                "open": price * 0.999,
                "high": price * 1.004,
                "low": price * 0.996,
                "close": price,
                "volume": 1000.0 + (i % 5) * 200.0,
            }
        )
    return candles


def _no_trade(symbol: str, strategy: str):
    from app.schemas import AISetupDecision, SetupChecklist

    return AISetupDecision(
        symbol=symbol,
        strategy_used=strategy,
        htf_analysis="ok",
        ltf_trigger_analysis="ok",
        checklist=SetupChecklist(
            htf_trend_ok=False,
            pullback_or_level_ok=False,
            trigger_candle_ok=False,
            volume_ok=False,
            momentum_ok=False,
            rr_ok=False,
        ),
        market_regime="RANGING",
        decision="NO_TRADE",
        entry_type="NONE",
        entry_price=None,
        stop_loss=None,
        take_profit=None,
        risk_reward_ratio=None,
        confidence=40,
        invalidation_reason="Belum ada trigger",
        rationale="Skip",
    )


@pytest.fixture
def autopilot_env(monkeypatch, db_session):
    """AI_AUTOPILOT pipeline with mocked MEXC + LLM (no network). Routes SOL->TP, ARB->BREAKOUT."""
    from app.core import pipeline as pipeline_mod
    from app.scanner.mexc_public import MexcPublicClient

    db, SessionMaker, _ = db_session
    monkeypatch.setattr(pipeline_mod, "SessionLocal", SessionMaker)
    for k, v in [
        ("pair_selection_mode", "AI_AUTOPILOT"),
        ("autopilot_pool_size", "12"),
        ("autopilot_max_picks", "2"),
        ("commandcode_api_key", "test-key"),
    ]:
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()

    async def fake_auto_pairs(self, top_n=None, min_quote_volume=None):
        syms = ["SOL_USDT", "ETH_USDT", "ARB_USDT", "DOGE_USDT"]
        return 100, [{"symbol": s, "auto_score": 70.0, "auto_reasons": [], "ticker": _ticker()} for s in syms]

    async def fake_get_kline(self, symbol, interval="Min15", limit=200):
        return _make_candles(100.0, max(120, min(limit, 150)))

    async def fake_get_depth(self, symbol, limit=20):
        return None

    async def fake_triage(candidates, strategies, max_picks, llm_config, **kwargs):
        return [
            {"symbol": "SOL_USDT", "strategy": "TREND_PULLBACK", "bias": "LONG", "reason": "Tren"},
            {"symbol": "ARB_USDT", "strategy": "BREAKOUT_MOMENTUM", "bias": "LONG", "reason": "Squeeze"},
        ], {}

    calls: list[tuple[str, str]] = []
    snapshots: dict[str, dict] = {}

    async def fake_analyze(snapshot, strategy, llm_config, **kwargs):
        calls.append((snapshot["symbol"], strategy))
        snapshots[snapshot["symbol"]] = snapshot
        return _no_trade(snapshot["symbol"], strategy), {}

    monkeypatch.setattr(MexcPublicClient, "get_auto_pairs", fake_auto_pairs)
    monkeypatch.setattr(MexcPublicClient, "get_kline", fake_get_kline)
    monkeypatch.setattr(MexcPublicClient, "get_depth", fake_get_depth)
    monkeypatch.setattr(pipeline_mod, "triage_and_route_pairs_with_ai", fake_triage)
    monkeypatch.setattr(pipeline_mod, "analyze_market_snapshot", fake_analyze)
    monkeypatch.setattr(pipeline_mod, "prescreen_for_strategy", lambda *a, **kw: (True, "OK"))

    return {"db": db, "pipe": pipeline_mod.ScanPipeline(), "calls": calls, "snapshots": snapshots}


# ---------------- A ----------------
@pytest.mark.asyncio
async def test_stage1_oi_delta_reaches_deep_analysis_snapshot(autopilot_env):
    pipe = autopilot_env["pipe"]
    # Previous scan saw SOL OI at 900k 15 minutes ago -> current 1.0M = +11.1%
    pipe._oi_history["SOL_USDT"] = (time.time() - 900.0, 900_000.0)

    res = await pipe.run_once(strategies=STRATS)

    assert res["status"] == "COMPLETED"
    snap = autopilot_env["snapshots"]["SOL_USDT"]
    assert "oi_delta_pct" in json.dumps(snap, default=str)
    assert snap["market_ticker"]["oi_delta_pct"] == pytest.approx(11.111, abs=0.01)


# ---------------- B ----------------
@pytest.mark.asyncio
async def test_no_trade_memo_skips_until_ltf_candle_closes(autopilot_env):
    pipe, calls, db = autopilot_env["pipe"], autopilot_env["calls"], autopilot_env["db"]

    res1 = await pipe.run_once(strategies=STRATS)
    assert res1["status"] == "COMPLETED"
    assert set(calls) == {("SOL_USDT", "TREND_PULLBACK"), ("ARB_USDT", "BREAKOUT_MOMENTUM")}
    assert len(pipe._no_trade_memo) == 2

    # Same candle -> LLM is not asked again
    calls.clear()
    res2 = await pipe.run_once(strategies=STRATS)
    assert res2["status"] == "COMPLETED"
    assert calls == []
    assert res2["no_trade_memo_skipped"] == 2
    memo_rows = (
        db.query(ScanEvaluation)
        .filter(
            ScanEvaluation.scan_run_id == res2["scan_run_id"],
            ScanEvaluation.rejection_reason.like("[NO_TRADE MEMO]%"),
        )
        .count()
    )
    assert memo_rows == 2

    # Simulate LTF candle close (bucket moved on) -> analyzed again
    pipe._no_trade_memo = {k: (iv, bucket - 1) for k, (iv, bucket) in pipe._no_trade_memo.items()}
    calls.clear()
    res3 = await pipe.run_once(strategies=STRATS)
    assert res3["no_trade_memo_skipped"] == 0
    assert set(calls) == {("SOL_USDT", "TREND_PULLBACK"), ("ARB_USDT", "BREAKOUT_MOMENTUM")}


@pytest.mark.asyncio
async def test_no_trade_memo_disabled_by_setting(autopilot_env, monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "no_trade_memo_enabled", False)
    pipe, calls = autopilot_env["pipe"], autopilot_env["calls"]
    await pipe.run_once(strategies=STRATS)
    calls.clear()
    res2 = await pipe.run_once(strategies=STRATS)
    assert len(calls) == 2
    assert res2["no_trade_memo_skipped"] == 0


@pytest.mark.asyncio
async def test_failed_ai_call_is_not_memoized(autopilot_env, monkeypatch):
    from app.core import pipeline as pipeline_mod

    async def boom(snapshot, strategy, llm_config, **kwargs):
        if snapshot["symbol"] == "SOL_USDT":
            raise RuntimeError("timeout")
        return _no_trade(snapshot["symbol"], strategy), {}

    monkeypatch.setattr(pipeline_mod, "analyze_market_snapshot", boom)
    pipe = autopilot_env["pipe"]
    await pipe.run_once(strategies=STRATS)
    assert ("SOL_USDT", "TREND_PULLBACK") not in pipe._no_trade_memo
    assert ("ARB_USDT", "BREAKOUT_MOMENTUM") in pipe._no_trade_memo


def test_ltf_candle_bucket_changes_exactly_on_close():
    from app.core.pipeline import ScanPipeline

    base = 1_700_000_100 // 900 * 900  # aligned Min15 open
    assert ScanPipeline._ltf_candle_bucket("Min15", base) == ScanPipeline._ltf_candle_bucket("Min15", base + 899)
    assert ScanPipeline._ltf_candle_bucket("Min15", base + 900) == ScanPipeline._ltf_candle_bucket("Min15", base) + 1


# ---------------- C ----------------
@pytest.mark.asyncio
async def test_active_setup_same_symbol_strategy_skips_llm(autopilot_env):
    db, pipe, calls = autopilot_env["db"], autopilot_env["pipe"], autopilot_env["calls"]
    db.add(
        TradeSetup(
            symbol="SOL_USDT",
            strategy_used="TREND_PULLBACK",
            decision="SHORT",
            market_regime="TRENDING_DOWN",
            entry_type="LIMIT",
            entry_price=Decimal("100.0"),
            stop_loss=Decimal("102.0"),
            take_profit=Decimal("96.0"),
            risk_reward_ratio=Decimal("2.0"),
            confidence=80,
            invalidation_reason="test",
            rationale="test",
            status="OPEN",
            expires_at=utcnow() + timedelta(hours=12),
            features_snapshot={},
            ai_payload={},
        )
    )
    db.commit()

    res = await pipe.run_once(strategies=STRATS)

    assert res["status"] == "COMPLETED"
    assert calls == [("ARB_USDT", "BREAKOUT_MOMENTUM")]
    assert res["active_setup_skipped"] == 1
    row = (
        db.query(ScanEvaluation)
        .filter(ScanEvaluation.scan_run_id == res["scan_run_id"], ScanEvaluation.symbol == "SOL_USDT")
        .one()
    )
    assert row.raw_decision == "SKIPPED"
    assert row.rejection_reason.startswith("[ACTIVE SETUP]")


# ---------------- E ----------------
def test_mark_scanned_elsewhere_keeps_unanalyzed_anomalies():
    from app.core.event_radar import EventRadar

    radar = EventRadar()
    now = 1_700_000_000.0
    radar.enqueue_pending(
        [
            {"symbol": "SOL_USDT", "triggers": ["price_burst:+1.5%"], "anomaly_score": 60.0},
            {"symbol": "PEPE_USDT", "triggers": ["oi_spike:+2.0%"], "anomaly_score": 50.0},
        ],
        now_s=now,
    )

    removed = radar.mark_scanned_elsewhere(["SOL_USDT", "ARB_USDT"], cooldown_minutes=30, now_s=now)

    assert removed == 1
    assert list(radar._pending_queue.keys()) == ["PEPE_USDT"]
    assert radar._cooldowns["SOL_USDT"] == pytest.approx(now + 1800.0)
    assert radar._cooldowns["ARB_USDT"] == pytest.approx(now + 1800.0)
    assert "PEPE_USDT" not in radar._cooldowns


# ---------------- D ----------------
@pytest.mark.asyncio
async def test_scheduler_retries_when_scan_skipped(monkeypatch):
    from app.web import dashboard

    cfg = {
        "pair_selection_mode": "AI_AUTOPILOT",
        "auto_scan_enabled": True,
        "scan_interval_minutes": 30,
        "autopilot_event_radar_enabled": True,
        "event_cooldown_minutes": 30,
    }
    monkeypatch.setattr(dashboard, "SessionLocal", lambda: type("S", (), {"close": lambda self: None})())
    monkeypatch.setattr(dashboard, "resolve_runtime_settings", lambda db: cfg)
    monkeypatch.setattr(dashboard, "emit_agent_event", lambda *a, **kw: None)

    results = [
        {"status": "SKIPPED"},
        {"status": "COMPLETED", "ai_autopilot": {"routes": [{"symbol": "SOL_USDT"}]}},
    ]
    run_calls: list[int] = []

    async def fake_run_once(*a, **kw):
        run_calls.append(1)
        return results[len(run_calls) - 1]

    monkeypatch.setattr(dashboard.scan_pipeline, "run_once", fake_run_once)
    marked: list[list[str]] = []
    monkeypatch.setattr(
        dashboard.event_radar,
        "mark_scanned_elsewhere",
        lambda syms, cooldown_minutes: marked.append(list(syms)) or 0,
    )

    real_sleep = asyncio.sleep
    sleeps = {"n": 0}

    async def fast_sleep(_sec):
        sleeps["n"] += 1
        if sleeps["n"] > 6:
            raise asyncio.CancelledError
        await real_sleep(0)

    monkeypatch.setattr(dashboard.asyncio, "sleep", fast_sleep)

    with pytest.raises(asyncio.CancelledError):
        await dashboard._scheduler_scan_loop()

    # SKIPPED run is retried on the next tick (not after a full 30m interval), then completes once.
    assert len(run_calls) == 2
    assert marked == [["SOL_USDT"]]
