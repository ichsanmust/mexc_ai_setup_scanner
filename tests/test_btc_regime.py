"""BTC Desk B1: Regime Engine, level kunci, Gerbang Regime, log bayangan, dan API /api/btc."""

from datetime import datetime, timedelta, timezone

import pytest

from app.core import btc_regime as br
from app.core.validator import validate_and_guard_setup
from app.models import BtcGateShadowLog, utcnow
from app.schemas import AISetupDecision


def _candles(start: datetime, step_sec: int, n: int, base: float = 100_000.0, drift: float = 0.0, wiggle: float = 50.0):
    out = []
    price = base
    for i in range(n):
        o = price
        c = price + drift
        out.append(
            {
                "time": int(start.timestamp()) + i * step_sec,
                "open": o,
                "high": max(o, c) + wiggle,
                "low": min(o, c) - wiggle,
                "close": c,
                "volume": 10.0 + (i % 5),
            }
        )
        price = c
    return out


NOW = datetime(2026, 12, 9, 15, 0, 5, tzinfo=timezone.utc)  # Rabu, sesi New York


def test_session_for_boundaries():
    assert br.session_for(datetime(2026, 12, 9, 6, 59, tzinfo=timezone.utc))["key"] == "ASIA"
    assert br.session_for(datetime(2026, 12, 9, 7, 0, tzinfo=timezone.utc))["key"] == "LONDON"
    assert br.session_for(datetime(2026, 12, 9, 13, 30, tzinfo=timezone.utc))["key"] == "NY"
    assert br.session_for(datetime(2026, 12, 9, 22, 0, tzinfo=timezone.utc))["key"] == "LATE"
    assert br.session_for(datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc))["weekend"] is True
    label, start, end = br.previous_session_window(datetime(2026, 12, 9, 2, 0, tzinfo=timezone.utc))
    assert label == "Akhir US" and start.day == 8 and start.hour == 21 and end.hour == 0


def test_percentile_and_atr_series():
    assert br.percentile_rank([1, 2, 3, 4], 2) == 50.0
    assert br.percentile_rank([], 1) is None
    candles = _candles(NOW - timedelta(hours=40), 3600, 40)
    series = br.atr_pct_series(candles)
    assert len(series) == 40 - 14 and all(v > 0 for v in series)


def test_key_levels_pdh_pdl_week_open_and_vwap():
    day_start = NOW.replace(hour=0, minute=0, second=0)
    c1h = _candles(day_start - timedelta(days=3), 3600, 3 * 24 + 15, drift=10.0)
    c15 = _candles(day_start - timedelta(days=1), 900, 4 * 39, drift=2.5)
    price = c15[-1]["close"]
    res = br.compute_key_levels(c15, c1h, NOW, price)
    keys = {lv["key"]: lv for lv in res["levels"]}
    yesterday = [c for c in c1h if day_start.timestamp() - 86400 <= c["time"] < day_start.timestamp()]
    assert keys["PDH"]["price"] == round(max(c["high"] for c in yesterday), 2)
    assert keys["PDL"]["price"] == round(min(c["low"] for c in yesterday), 2)
    # Senin 7 Des 00:00 UTC = open mingguan
    monday = datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()
    assert keys["WEEK_OPEN"]["price"] == round(next(c for c in c1h if c["time"] >= monday)["open"], 2)
    assert "VWAP" in keys and "SESSION_HIGH" in keys and "PREV_SESSION_HIGH" in keys
    assert res["nearest_above"] is None or res["nearest_above"]["price"] > price
    assert res["nearest_below"]["price"] <= price


def test_classify_regime_mapping():
    def mover(regime, comp=0.7):
        return {"overall_regime": regime, "styles": {"INTRADAY": {"ltf": {"compression_ratio": comp}}}}

    assert br.classify_regime(mover("TRENDING_UP"), 50)[0] == "TREND_UP"
    assert br.classify_regime(mover("TRENDING_DOWN"), 50)[0] == "TREND_DOWN"
    assert br.classify_regime(mover("HIGH_VOLATILITY"), 50)[0] == "SHOCK"
    assert br.classify_regime(mover("RANGING", comp=0.4), 50)[0] == "SQUEEZE"
    assert br.classify_regime(mover("RANGING"), 10)[0] == "SEPI"
    assert br.classify_regime(mover("RANGING"), 50)[0] == "RANGE"
    assert br.classify_regime(mover("MIXED"), 50)[0] == "MIXED"
    assert br.classify_regime(mover("TRENDING_UP"), 50, {"direction": "DOWN", "move_pct": -1.6})[0] == "SHOCK"


def test_build_regime_snapshot_shape():
    candles = {
        "Min5": _candles(NOW - timedelta(minutes=5 * 250), 300, 250, drift=2.0),
        "Min15": _candles(NOW - timedelta(minutes=15 * 250), 900, 250, drift=5.0),
        "Min30": _candles(NOW - timedelta(minutes=30 * 250), 1800, 250, drift=8.0),
        "Min60": _candles(NOW - timedelta(hours=750), 3600, 750, drift=12.0),
        "Hour4": _candles(NOW - timedelta(hours=4 * 220), 14400, 220, drift=40.0),
        "Day1": _candles(NOW - timedelta(days=120), 86400, 120, drift=200.0),
    }
    snap = br.build_regime_snapshot(
        candles, {"lastPrice": 101_000, "fundingRate": 0.0001, "holdVol": 1100.0}, now=NOW, oi_1h_ago=1000.0
    )
    assert snap["regime"] in br.REGIMES
    assert snap["session"]["key"] == "NY"
    assert snap["oi_chg_1h_pct"] == 10.0 and snap["oi_chg_4h_pct"] is None
    assert snap["vol_percentile"] is not None and snap["levels"]


def _snap(regime, bias="NEUTRAL", minutes_ago=5, **extra):
    base = {"regime": regime, "bias": bias, "computed_at": (utcnow() - timedelta(minutes=minutes_ago)).isoformat()}
    base.update(extra)
    return base


def test_regime_gate_matrix():
    up = _snap("TREND_UP", "BULLISH")
    assert br.regime_gate("TREND_PULLBACK", "LONG", 70, up)[0] is True
    assert br.regime_gate("TREND_PULLBACK", "SHORT", 99, up)[0] is False
    assert br.regime_gate("MEAN_REVERSION_SCALP", "SHORT", 99, up)[0] is False
    # contrarian melawan tren: perlu confidence tinggi (SOFT)
    assert br.regime_gate("SWING_CONTRARIAN_SQUEEZE", "SHORT", 90, up)[0] is True
    assert br.regime_gate("SWING_CONTRARIAN_SQUEEZE", "SHORT", 70, up)[0] is False

    rng = _snap("RANGE")
    assert br.regime_gate("MEAN_REVERSION_SCALP", "LONG", 60, rng)[0] is True
    assert br.regime_gate("TREND_PULLBACK", "LONG", 70, rng)[0] is False
    assert br.regime_gate("TREND_PULLBACK", "LONG", 90, rng)[0] is True
    assert br.regime_gate("TREND_PULLBACK", "LONG", 90, rng, mode="STRICT")[0] is False

    sq = _snap("SQUEEZE")
    assert br.regime_gate("INTRADAY_BREAKOUT_RETEST", "SHORT", 60, sq)[0] is True

    shock = _snap("SHOCK", shock={"direction": "UP"})
    assert br.regime_gate("MEAN_REVERSION_SCALP", "SHORT", 99, shock)[0] is False
    assert br.regime_gate("TREND_PULLBACK", "LONG", 90, shock)[0] is True

    # OFF: hanya aturan setara F4 yang tersisa
    assert br.regime_gate("TREND_PULLBACK", "SHORT", 10, up, mode="OFF")[0] is True
    assert br.regime_gate("MEAN_REVERSION_SCALP", "SHORT", 99, up, mode="OFF")[0] is False


def test_regime_gate_level_proximity():
    near_pdh = _snap(
        "TREND_UP",
        "BULLISH",
        nearest_above={"key": "PDH", "label": "High kemarin (PDH)", "price": 100_100, "dist_pct": 0.1},
    )
    ok, reason = br.regime_gate("TREND_PULLBACK", "LONG", 70, near_pdh)
    assert ok is False and "PDH" in reason
    assert br.regime_gate("TREND_PULLBACK", "LONG", 90, near_pdh)[0] is True
    # scalp tidak terkena aturan level
    assert br.regime_gate("MEAN_REVERSION_SCALP", "LONG", 60, near_pdh)[0] is True


def test_is_regime_fresh():
    assert br.is_regime_fresh(_snap("RANGE")) is True
    assert br.is_regime_fresh(_snap("RANGE", minutes_ago=90)) is False
    assert br.is_regime_fresh(_snap("UNKNOWN")) is False
    assert br.is_regime_fresh(None) is False


def test_seconds_until_next_close():
    t = datetime(2026, 12, 9, 15, 14, 0, tzinfo=timezone.utc)
    assert br.seconds_until_next_close(t) == 60 + 8


def _decision(strategy, side, conf=80, symbol="ETH_USDT"):
    entry, sl, tp = (100.0, 98.0, 104.0) if side == "LONG" else (100.0, 102.0, 96.0)
    return AISetupDecision(
        symbol=symbol,
        strategy_used=strategy,
        decision=side,
        confidence=conf,
        market_regime="TRENDING_UP",
        entry_type="LIMIT",
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        risk_reward_ratio=2.0,
        invalidation_reason="close below support",
        rationale="test",
    )


def _validator_cfg(db, source):
    from app.core.runtime_settings import resolve_runtime_settings

    cfg = resolve_runtime_settings(db)
    cfg["btc_filter_source"] = source
    cfg["btc_alignment_mode"] = "SOFT"
    return cfg


def test_validator_source_switch(db_session):
    db, _, _ = db_session
    # BTC HTF bearish (filter lama menolak LONG), regime engine TREND_UP (gerbang baru meloloskan LONG)
    snapshot = {"market_context": {"btc": {"htf": {"ema_bias": "BEARISH_ALIGNED"}, "ltf": {}}}}
    regime = _snap("TREND_UP", "BULLISH")
    dec = _decision("TREND_PULLBACK", "LONG")

    ok_legacy, _, reason_legacy = validate_and_guard_setup(
        dec, snapshot=snapshot, runtime_cfg=_validator_cfg(db, "LEGACY"), btc_regime=regime
    )
    assert ok_legacy is False and "BTC Alignment Gate" in reason_legacy

    ok_regime, _, reason_regime = validate_and_guard_setup(
        dec, snapshot=snapshot, runtime_cfg=_validator_cfg(db, "REGIME"), btc_regime=regime
    )
    assert "BTC Alignment Gate" not in reason_regime and "Gerbang Regime" not in reason_regime

    # snapshot basi -> REGIME kembali ke filter lama
    ok_stale, _, reason_stale = validate_and_guard_setup(
        dec, snapshot=snapshot, runtime_cfg=_validator_cfg(db, "REGIME"), btc_regime=_snap("TREND_UP", minutes_ago=120)
    )
    assert ok_stale is False and "BTC Alignment Gate" in reason_stale


def test_record_gate_shadow_and_summary(db_session):
    db, _, _ = db_session
    cfg = _validator_cfg(db, "LEGACY")
    snap_btc = {"htf": {"ema_bias": "BEARISH_ALIGNED"}, "ltf": {}}
    br.record_gate_shadow(
        db, scan_run_id=None, symbol="ETH_USDT", strategy="TREND_PULLBACK", decision="LONG", confidence=80,
        snap_btc=snap_btc, regime_snap=_snap("TREND_UP", "BULLISH"), rt_cfg=cfg, final_valid=False, final_reason="x",
    )
    br.record_gate_shadow(
        db, scan_run_id=None, symbol="SOL_USDT", strategy="TREND_PULLBACK", decision="SHORT", confidence=80,
        snap_btc=snap_btc, regime_snap=_snap("TREND_DOWN", "BEARISH"), rt_cfg=cfg, final_valid=True, final_reason="ok",
    )
    assert br.record_gate_shadow(
        db, scan_run_id=None, symbol="BTC_USDT", strategy="TREND_PULLBACK", decision="LONG", confidence=80,
        snap_btc=snap_btc, regime_snap=None, rt_cfg=cfg, final_valid=True, final_reason="",
    ) is None
    db.commit()
    assert db.query(BtcGateShadowLog).count() == 2
    summary = br.gate_shadow_summary(db)
    assert summary["compared"] == 2 and summary["same"] == 1 and summary["different"] == 1
    assert summary["regime_looser"] == 1 and summary["diffs"][0]["symbol"] == "ETH_USDT"


def test_btc_api_endpoints(api_client, db_session):
    client = api_client
    db, _, _ = db_session
    snap = {**_snap("RANGE"), "price": 100_000.0, "session": {"key": "NY"}, "levels": []}
    br.save_regime_snapshot(db, snap)
    res = client.get("/api/btc/regime")
    assert res.status_code == 200
    body = res.json()
    assert body["latest"]["regime"] == "RANGE" and body["fresh"] is True
    assert len(body["history"]) == 1 and body["settings"]["btc_filter_source"] == "LEGACY"

    res = client.get("/api/btc/gate-shadow")
    assert res.status_code == 200 and res.json()["total"] == 0

    res = client.post("/api/scanner/settings", json={"btc_filter_source": "REGIME"})
    assert res.status_code == 200 and res.json()["btc_filter_source"] == "REGIME"


@pytest.mark.asyncio
async def test_pipeline_records_gate_shadow_without_changing_decision(db_session, monkeypatch):
    """Scan alt (sumber LEGACY) mencatat log bayangan; keputusan setup tetap mengikuti filter lama."""
    from app.core import pipeline as pipeline_mod
    from app.core.pipeline import ScanPipeline
    from app.models import AppSetting, TradeSetup
    from tests.test_pipeline import _make_sample_candles

    db, TestingSessionLocal, _ = db_session
    db.query(AppSetting).filter(AppSetting.key == "commandcode_api_key").first().value = "test-cmd-key"
    db.commit()
    br.save_regime_snapshot(db, {**_snap("TREND_DOWN", "BEARISH"), "price": 100_000.0, "session": {"key": "NY"}})
    monkeypatch.setattr(pipeline_mod, "SessionLocal", TestingSessionLocal)

    async def fake_get_top_pairs(self, top_n=None, min_quote_volume=None):
        return 100, [
            {
                "symbol": "ETH_USDT",
                "contract": {"symbol": "ETH_USDT"},
                "ticker": {"lastPrice": 132.0, "amount24": 50_000_000, "fundingRate": 0.0001, "holdVol": 9999},
                "amount24": 50_000_000,
            }
        ]

    async def fake_get_kline(self, symbol, interval="Min15", limit=250, start_ts=None, end_ts=None):
        return _make_sample_candles(80)

    async def fake_analyze(snapshot, strategy, llm_config, client=None, timeout_seconds=None):
        return (
            AISetupDecision(
                symbol=snapshot["symbol"],
                strategy_used="TREND_PULLBACK",
                decision="LONG",
                market_regime="TRENDING_UP",
                entry_type="LIMIT",
                entry_price=131.5,
                stop_loss=129.5,
                take_profit=136.0,
                risk_reward_ratio=2.25,
                confidence=86,
                invalidation_reason="Break below 129.5",
                rationale="Valid HTF uptrend & LTF pullback",
            ),
            {"mock": True},
        )

    monkeypatch.setattr(pipeline_mod.MexcPublicClient, "get_top_pairs", fake_get_top_pairs)
    monkeypatch.setattr(pipeline_mod.MexcPublicClient, "get_kline", fake_get_kline)
    monkeypatch.setattr(pipeline_mod, "analyze_market_snapshot", fake_analyze)

    summary = await ScanPipeline().run_once(strategies=["TREND_PULLBACK"], top_n=5)
    assert summary["status"] == "COMPLETED"

    verify = TestingSessionLocal()
    try:
        rows = verify.query(BtcGateShadowLog).all()
        assert len(rows) == 1
        row = rows[0]
        assert row.symbol == "ETH_USDT" and row.source_used == "LEGACY"
        # BTC sample candles trending up -> filter lama meloloskan LONG; regime TREND_DOWN menolak LONG
        assert row.legacy_verdict == "PASS" and row.regime_verdict == "REJECT" and row.regime == "TREND_DOWN"
        # Keputusan akhir tetap milik validator lama: di data contoh F5 (BTC Intraday Gate, tidak diubah) yang menolak.
        assert row.final_valid is False and "BTC Intraday Gate" in row.final_reason
        assert verify.query(TradeSetup).count() == 0
    finally:
        verify.close()
