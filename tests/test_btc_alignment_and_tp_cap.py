"""P1 BTC HTF alignment gate, P2 TP cap, P3 BTC-aligned hunter re-ranking, P4 setup replay."""

import calendar
from datetime import datetime, timedelta

import pytest

from app.config import settings
from app.core.validator import validate_and_guard_setup
from app.scanner.features import apply_btc_alignment_to_hunter, btc_alignment_for, hunter_candidate_direction
from app.schemas import AISetupDecision
from scripts.replay_setups import replay_setup, setup_btc_alignment, summarize


def _decision(**kw) -> AISetupDecision:
    base = {
        "symbol": "ETH_USDT",
        "strategy_used": "TREND_PULLBACK",
        "decision": "LONG",
        "market_regime": "TRENDING_UP",
        "entry_type": "LIMIT",
        "entry_price": 100.0,
        "stop_loss": 98.0,
        "take_profit": 108.0,  # 4R
        "risk_reward_ratio": 4.0,
        "confidence": 80,
        "invalidation_reason": "Close di bawah 98",
        "rationale": "Pullback EMA21",
    }
    base.update(kw)
    return AISetupDecision(**base)


def _snap(btc_htf_bias: str, pair_htf_bias: str = "BULLISH_ALIGNED", live: float = 100.2) -> dict:
    return {
        "market_ticker": {"last_price": live},
        "htf_1h": {"ema_bias": pair_htf_bias},
        "ltf_15m": {"close": live, "atr14": 2.0, "dss": 50.0, "volume_ratio": 1.2, "interval": "Min15"},
        "market_context": {
            "btc": {
                "htf": {"ema_bias": btc_htf_bias},
                "ltf": {"close": 45000.0, "ema50": 45000.0, "ema_bias": "MIXED", "ema21_slope_pct": 0.0,
                        "return_1h_pct": 0.0, "volume_ratio": 1.0},
            }
        },
    }


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.setattr(settings, "btc_alignment_mode", "SOFT")
    monkeypatch.setattr(settings, "btc_alignment_neutral_min_confidence", 85)
    monkeypatch.setattr(settings, "tp_max_rr", 2.0)
    monkeypatch.setattr(settings, "min_confidence", 65)


# ---------------- P1 ----------------
def test_btc_alignment_classification():
    assert btc_alignment_for("LONG", "BULLISH_ALIGNED") == "ALIGNED"
    assert btc_alignment_for("SHORT", "BEARISH_ALIGNED") == "ALIGNED"
    assert btc_alignment_for("LONG", "BEARISH_ALIGNED") == "AGAINST"
    assert btc_alignment_for("SHORT", "BULLISH_ALIGNED") == "AGAINST"
    assert btc_alignment_for("LONG", "MIXED") == "NEUTRAL"
    assert btc_alignment_for("LONG", None) == "UNKNOWN"


def test_soft_gate_blocks_counter_btc_and_weak_neutral():
    ok, norm, reason = validate_and_guard_setup(_decision(), snapshot=_snap("BEARISH_ALIGNED"))
    assert ok is False and "BTC Alignment Gate (SOFT)" in reason and "melawan" in reason
    assert norm.entry_price is None

    ok_n, _, reason_n = validate_and_guard_setup(_decision(confidence=80), snapshot=_snap("MIXED"))
    assert ok_n is False and "netral" in reason_n

    ok_n2, _, reason_n2 = validate_and_guard_setup(_decision(confidence=88), snapshot=_snap("FLAT_RANGING"))
    assert ok_n2 is True, reason_n2

    ok_a, _, reason_a = validate_and_guard_setup(_decision(), snapshot=_snap("BULLISH_ALIGNED"))
    assert ok_a is True, reason_a


def test_strict_gate_rejects_neutral_and_off_allows_counter(monkeypatch):
    monkeypatch.setattr(settings, "btc_alignment_mode", "STRICT")
    ok, _, reason = validate_and_guard_setup(_decision(confidence=95), snapshot=_snap("MIXED"))
    assert ok is False and "STRICT" in reason

    monkeypatch.setattr(settings, "btc_alignment_mode", "OFF")
    ok_off, _, reason_off = validate_and_guard_setup(_decision(), snapshot=_snap("BEARISH_ALIGNED"))
    assert ok_off is True, reason_off


def test_gate_skipped_for_btc_itself_and_missing_context():
    ok_btc, _, reason_btc = validate_and_guard_setup(
        _decision(symbol="BTC_USDT"), snapshot=_snap("BEARISH_ALIGNED")
    )
    assert ok_btc is True, reason_btc
    snap = _snap("BEARISH_ALIGNED")
    snap.pop("market_context")
    ok_nc, _, reason_nc = validate_and_guard_setup(_decision(), snapshot=snap)
    assert ok_nc is True, reason_nc


def test_gate_reads_db_runtime_setting(db_session):
    from app.models import AppSetting

    db, _, _ = db_session
    for k, v in (("btc_alignment_mode", "OFF"), ("min_confidence", "65")):
        row = db.query(AppSetting).filter(AppSetting.key == k).first()
        if row:
            row.value = v
        else:
            db.add(AppSetting(key=k, value=v))
    db.commit()
    ok, _, reason = validate_and_guard_setup(_decision(), db=db, snapshot=_snap("BEARISH_ALIGNED"))
    assert ok is True, reason


# ---------------- P2 ----------------
def test_tp_cap_pulls_far_target_to_2r_and_keeps_sl():
    ok, norm, reason = validate_and_guard_setup(_decision(), snapshot=_snap("BULLISH_ALIGNED"))
    assert ok is True, reason
    assert norm.stop_loss == 98.0
    assert norm.risk_reward_ratio == pytest.approx(2.0)
    fee = 100.0 * 0.0004
    assert norm.take_profit == pytest.approx(100.0 + 2.0 * (2.0 + fee) + fee)
    assert "[TP cap 2R" in norm.rationale


def test_tp_cap_short_and_disabled(monkeypatch):
    short = _decision(decision="SHORT", stop_loss=102.0, take_profit=92.0, market_regime="TRENDING_DOWN")
    ok, norm, reason = validate_and_guard_setup(short, snapshot=_snap("BEARISH_ALIGNED", "BEARISH_ALIGNED", live=99.8))
    assert ok is True, reason
    assert 95.0 < norm.take_profit < 96.0
    assert norm.stop_loss == 102.0

    monkeypatch.setattr(settings, "tp_max_rr", 0.0)
    ok2, norm2, _ = validate_and_guard_setup(_decision(), snapshot=_snap("BULLISH_ALIGNED"))
    assert ok2 is True
    assert norm2.take_profit == 108.0


def test_tp_cap_never_goes_below_strategy_min_rr():
    # Strategy min R:R (override 2.5) above cap 2.0 -> cap at 2.5R, not 2R
    ok, norm, reason = validate_and_guard_setup(
        _decision(), snapshot=_snap("BULLISH_ALIGNED"), min_rr_override=2.5
    )
    assert ok is True, reason
    assert norm.risk_reward_ratio == pytest.approx(2.5)


def test_tp_within_cap_is_untouched():
    ok, norm, reason = validate_and_guard_setup(
        _decision(take_profit=103.9, risk_reward_ratio=1.95), snapshot=_snap("BULLISH_ALIGNED")
    )
    assert ok is True, reason
    assert norm.take_profit == 103.9
    assert "TP cap" not in (norm.rationale or "")


# ---------------- P3 ----------------
def test_hunter_rerank_by_btc_alignment():
    bull = {"symbol": "A", "hunter_score": 60.0, "ema_bias": "BULLISH_ALIGNED"}
    bear = {"symbol": "B", "hunter_score": 60.0, "ema_bias": "BEARISH_ALIGNED"}
    flat = {"symbol": "C", "hunter_score": 60.0, "ema_bias": "MIXED", "structure": "MIXED_RANGE"}
    for p in (bull, bear, flat):
        apply_btc_alignment_to_hunter(p, "BEARISH_ALIGNED", "SOFT")
    assert bear["hunter_score"] == 70.0 and bear["btc_alignment"] == "ALIGNED"
    assert bull["hunter_score"] == 45.0 and bull["btc_alignment"] == "AGAINST"
    assert flat["hunter_score"] == 60.0 and flat["btc_alignment"] == "NEUTRAL"

    untouched = {"symbol": "D", "hunter_score": 60.0, "ema_bias": "BULLISH_ALIGNED"}
    apply_btc_alignment_to_hunter(untouched, "BEARISH_ALIGNED", "OFF")
    assert untouched == {"symbol": "D", "hunter_score": 60.0, "ema_bias": "BULLISH_ALIGNED"}


def test_hunter_direction_guess_fallbacks():
    assert hunter_candidate_direction({"ema_bias": "MIXED", "structure": "LH_LL"}) == "SHORT"
    assert hunter_candidate_direction({"ema_bias": "MIXED", "swept_low": True}) == "LONG"
    assert hunter_candidate_direction({"ema_bias": "MIXED"}) is None


def test_triage_context_carries_alignment_rule():
    from app.core.pipeline import _btc_alignment_triage_context

    ctx = _btc_alignment_triage_context({"overall_bias": "BEARISH"}, "BEARISH_ALIGNED", "SOFT")
    assert ctx["btc_htf_ema_bias"] == "BEARISH_ALIGNED"
    assert "DITOLAK" in ctx["alignment_rule"] and "SHORT" in ctx["alignment_rule"]
    neutral = _btc_alignment_triage_context(None, "FLAT_RANGING", "SOFT")
    assert "netral" in neutral["alignment_rule"] and "DITOLAK" not in neutral["alignment_rule"]
    assert "DITOLAK" in _btc_alignment_triage_context(None, "MIXED", "STRICT")["alignment_rule"]
    assert _btc_alignment_triage_context(None, "BEARISH_ALIGNED", "OFF") is None


# ---------------- P4 ----------------
def _candles(start: int, rows: list[tuple[float, float, float]]):
    return [{"time": start + i * 300, "open": c, "high": h, "low": l, "close": c} for i, (h, l, c) in enumerate(rows)]


def _setup(**kw):
    t0 = datetime(2026, 12, 5, 0, 0, 0)
    base = {"decision": "LONG", "entry_type": "LIMIT", "entry_price": 100.0, "stop_loss": 98.0,
            "take_profit": 106.0, "created_at": t0, "expires_at": t0 + timedelta(hours=12)}
    base.update(kw)
    return base


T0 = calendar.timegm(datetime(2026, 12, 5).timetuple())  # naive created_at is treated as UTC


def test_replay_tp_sl_nofill_and_cap():
    # fill at bar 1, reaches +2R at bar 2, TP(3R) at bar 3
    kl = _candles(T0, [(101.0, 100.5, 100.8), (100.6, 99.9, 100.2), (104.1, 100.1, 104.0), (106.5, 103.0, 106.0)])
    assert replay_setup(_setup(), kl)["outcome"] == "TP"
    assert replay_setup(_setup(), kl)["r"] == pytest.approx(3.0)
    capped = replay_setup(_setup(), kl, tp_rr_cap=2.0)
    assert capped["outcome"] == "TP" and capped["r"] == pytest.approx(2.0)

    sl_kl = _candles(T0, [(100.5, 99.5, 100.0), (100.2, 97.5, 98.0)])
    assert replay_setup(_setup(), sl_kl)["outcome"] == "SL"

    nofill = _candles(T0, [(102.0, 100.5, 101.0)] * 5)
    assert replay_setup(_setup(), nofill)["outcome"] == "NO_FILL"
    assert replay_setup(_setup(entry_type="MARKET", entry_price=101.0, stop_loss=99.0, take_profit=107.0), nofill)["filled"]
    assert replay_setup(_setup(), [])["outcome"] == "NO_DATA"


def test_replay_summary_and_alignment():
    res = [
        {"outcome": "TP", "r": 2.0, "filled": True},
        {"outcome": "SL", "r": -1.0, "filled": True},
        {"outcome": "NO_FILL", "r": 0.0, "filled": False},
    ]
    s = summarize(res)
    assert s["filled"] == 2 and s["win_pct"] == 50.0 and s["pf"] == 2.0 and s["sum_r"] == 1.0
    snap = {"market_context": {"btc": {"htf": {"ema_bias": "BEARISH_ALIGNED"}}}}
    assert setup_btc_alignment(snap, "SHORT") == "ALIGNED"
    assert setup_btc_alignment("{}", "SHORT") == "UNKNOWN"


# ---------------- settings API ----------------
def test_scanner_settings_api_persists_alignment_and_tp_cap(api_client):
    resp = api_client.post(
        "/api/scanner/settings",
        json={"btc_alignment_mode": "STRICT", "btc_alignment_neutral_min_confidence": 90, "tp_max_rr": 1.5},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["btc_alignment_mode"] == "STRICT"
    assert body["btc_alignment_neutral_min_confidence"] == 90
    assert body["tp_max_rr"] == 1.5
    bad = api_client.post("/api/scanner/settings", json={"btc_alignment_mode": "YOLO"})
    assert bad.status_code == 422
