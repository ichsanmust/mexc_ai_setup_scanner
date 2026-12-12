"""Tests for BTC_USDT Market Mover scanner, strategy advisor, and API endpoints."""

from fastapi.testclient import TestClient
import pytest

from app.core.market_mover import (
    BTC_SCAN_INTERVALS,
    analyze_btc_market_mover,
    build_btc_context_summary,
    build_btc_strategy_advisor,
)
from app.core.runtime_settings import resolve_runtime_settings
from app.models import Strategy
from app.scanner.mexc_public import INTERVAL_SECONDS_MAP
from app.web.dashboard import app


def _make_trend_candles(
    n: int = 80,
    interval: str = "Min15",
    start_price: float = 90000.0,
    step: float = 120.0,
) -> list[dict]:
    step_sec = INTERVAL_SECONDS_MAP.get(interval, 900)
    out = []
    price = start_price
    for i in range(n):
        c = price + step
        hi = max(price, c) + abs(step) * 0.4 + 40.0
        lo = min(price, c) - abs(step) * 0.4 - 40.0
        out.append(
            {
                "time": 1_700_000_000 + i * step_sec,
                "open": price,
                "high": hi,
                "low": lo,
                "close": c,
                "volume": 1200.0 + (i % 5) * 100.0,
            }
        )
        price = c
    return out


def _make_ranging_candles(
    n: int = 80,
    interval: str = "Min15",
    mid_price: float = 95000.0,
    amp: float = 150.0,
) -> list[dict]:
    step_sec = INTERVAL_SECONDS_MAP.get(interval, 900)
    out = []
    for i in range(n):
        offset = amp if (i % 2 == 0) else -amp
        o = mid_price - offset * 0.3
        c = mid_price + offset * 0.3
        out.append(
            {
                "time": 1_700_000_000 + i * step_sec,
                "open": o,
                "high": mid_price + amp,
                "low": mid_price - amp,
                "close": c,
                "volume": 1000.0,
            }
        )
    return out


def test_analyze_btc_market_mover_uptrend_and_advisor(db_session):
    db, _, _ = db_session
    candles_by_iv = {iv: _make_trend_candles(90, interval=iv, step=150.0) for iv, _ in BTC_SCAN_INTERVALS}
    ticker = {
        "lastPrice": 103500.0,
        "riseFallRate": 0.032,
        "amount24": 1_500_000_000.0,
        "fundingRate": 0.0001,
    }

    analysis = analyze_btc_market_mover(candles_by_iv, ticker=ticker, now_ts=1_700_000_000 + 95 * 86400)
    assert analysis["symbol"] == "BTC_USDT"
    assert analysis["overall_regime"] == "TRENDING_UP"
    assert analysis["overall_bias"] == "BULLISH"
    assert set(analysis["styles"].keys()) == {"SCALP", "INTRADAY", "SWING"}
    assert analysis["styles"]["INTRADAY"]["available"] is True

    rt_cfg = resolve_runtime_settings(db)
    strats = db.query(Strategy).order_by(Strategy.id.asc()).all()
    advisor = build_btc_strategy_advisor(analysis, rt_cfg, strats)
    fits = {s["name"]: s for s in advisor["strategies"]}

    # Read-only router outlook: no settings patch is produced any more
    assert "suggested_settings" not in advisor and "patch_payload" not in str(advisor)
    assert advisor["uses_router"] is True
    assert advisor["conclusion"] and "TRENDING_UP" in advisor["headline"]
    if fits["TREND_PULLBACK"]["active"]:
        assert fits["TREND_PULLBACK"]["fit"] == "COCOK"
        assert "TREND_PULLBACK" in advisor["router_strategies"]
    # Router OFF strategies are never presented as router picks
    assert fits["MEAN_REVERSION_SCALP"]["fit"] in {"NON_ROUTER", "NONAKTIF"}
    assert "MEAN_REVERSION_SCALP" not in advisor["router_strategies"]


def test_analyze_btc_market_mover_ranging_router_outlook(db_session):
    db, _, _ = db_session
    candles_by_iv = {iv: _make_ranging_candles(90, interval=iv) for iv, _ in BTC_SCAN_INTERVALS}
    ticker = {
        "lastPrice": 95020.0,
        "riseFallRate": 0.001,
        "amount24": 900_000_000.0,
        "fundingRate": 0.00005,
    }

    analysis = analyze_btc_market_mover(candles_by_iv, ticker=ticker, now_ts=1_700_000_000 + 95 * 86400)
    assert analysis["overall_regime"] == "RANGING"
    assert analysis["overall_bias"] == "NEUTRAL"

    rt_cfg = resolve_runtime_settings(db)
    strats = db.query(Strategy).order_by(Strategy.id.asc()).all()
    rt_cfg["active_strategies"] = [s.name for s in strats]
    advisor = build_btc_strategy_advisor(analysis, rt_cfg, strats)
    fits = {s["name"]: s["fit"] for s in advisor["strategies"]}

    # Ranging BTC no longer pushes reversal strategies into the router
    assert fits["TREND_PULLBACK"] == "JARANG"
    assert fits["MEAN_REVERSION_SCALP"] == "NON_ROUTER"
    assert "MEAN_REVERSION_SCALP" not in advisor["router_strategies"]
    assert "ranging" in advisor["headline"].lower()

    # Fact-only summary for the AI: no strategy recommendations leak into triage context
    summary = build_btc_context_summary(analysis)
    assert set(summary) == {"last_price", "change_24h_pct", "overall_regime", "overall_bias", "volatility_state", "headline"}
    assert "MEAN_REVERSION" not in summary["headline"].upper()


def test_btc_advisor_manual_without_routing_reports_all_strategies(db_session):
    db, _, _ = db_session
    candles_by_iv = {iv: _make_ranging_candles(90, interval=iv) for iv, _ in BTC_SCAN_INTERVALS}
    analysis = analyze_btc_market_mover(candles_by_iv, ticker=None, now_ts=1_700_000_000 + 95 * 86400)
    strats = db.query(Strategy).order_by(Strategy.id.asc()).all()
    rt_cfg = resolve_runtime_settings(db)
    rt_cfg.update({"pair_selection_mode": "CUSTOM", "manual_ai_routing": False, "selected_pairs": ["ETH_USDT"]})
    advisor = build_btc_strategy_advisor(analysis, rt_cfg, strats)
    assert advisor["uses_router"] is False
    assert "Routing AI OFF" in advisor["mode_label"]


def test_btc_market_mover_api_scan_returns_router_outlook(api_client, monkeypatch):
    from app.core import market_mover as mm_mod

    async def fake_get_all_tickers(self):
        return {
            "BTC_USDT": {
                "symbol": "BTC_USDT",
                "lastPrice": 102000.0,
                "riseFallRate": 0.025,
                "amount24": 1_200_000_000.0,
                "fundingRate": 0.0001,
            }
        }

    async def fake_get_kline(self, symbol, interval="Min15", limit=250, start_ts=None, end_ts=None):
        return _make_trend_candles(90, interval=interval, step=140.0)

    monkeypatch.setattr(mm_mod.MexcPublicClient, "get_all_tickers", fake_get_all_tickers)
    monkeypatch.setattr(mm_mod.MexcPublicClient, "get_kline", fake_get_kline)

    client = api_client

    # Before any scan
    r0 = client.get("/api/market-mover/btc")
    assert r0.status_code == 200
    assert r0.json()["has_data"] is False

    # Trigger live BTC_USDT scan
    r1 = client.post("/api/market-mover/btc/scan")
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["has_data"] is True
    report = body1["report"]
    assert report["btc"]["symbol"] == "BTC_USDT"
    assert report["btc"]["overall_regime"] == "TRENDING_UP"

    assert "suggested_settings" not in report["advisor"]
    assert report["advisor"]["headline"]
    settings_before = client.get("/api/scanner/settings").json()

    # Re-fetch cached BTC report: outlook refreshed, scanner settings untouched (read-only)
    r2 = client.get("/api/market-mover/btc")
    assert r2.status_code == 200
    assert r2.json()["has_data"] is True
    assert r2.json()["report"]["advisor"]["strategies"]
    assert client.get("/api/scanner/settings").json() == settings_before


def test_evaluate_style_recognizes_hh_hl_and_lh_ll_structure():
    from app.core.market_mover import _evaluate_style

    base_tf = {
        "interval": "Min60",
        "close": 95000.0,
        "ema_bias": "MIXED",
        "ema21_slope_pct": 0.12,
        "ema50_slope_pct": 0.04,
        "rsi14": 58.0,
        "dss": 60.0,
        "dss_signal": 55.0,
        "atr_pct": 0.6,
        "volume_ratio": 1.1,
        "compression_ratio": 0.6,
        "structure_bias": "HH_HL",
        "nearest_support": 94000.0,
        "nearest_resistance": 96000.0,
        "dist_to_support_pct": 1.05,
        "dist_to_resistance_pct": 1.05,
    }
    ltf_tf = {**base_tf, "interval": "Min15", "ema21_slope_pct": 0.08, "atr_pct": 0.35}
    res_up = _evaluate_style("INTRADAY", "Intraday", base_tf, ltf_tf)
    # bull_score = 1 (HH_HL) + 1 (htf_slope) + 1 (ltf_slope) = 3 -> TRENDING_UP
    assert res_up["regime"] == "TRENDING_UP"
    assert res_up["bias"] == "BULLISH"

    bear_htf = {**base_tf, "structure_bias": "LH_LL", "ema21_slope_pct": -0.12}
    bear_ltf = {**ltf_tf, "structure_bias": "LH_LL", "ema21_slope_pct": -0.08}
    res_dn = _evaluate_style("INTRADAY", "Intraday", bear_htf, bear_ltf)
    assert res_dn["regime"] == "TRENDING_DOWN"
    assert res_dn["bias"] == "BEARISH"


def test_detect_btc_intraday_reversal_impulse_and_structure():
    from app.core.market_mover import detect_btc_intraday_reversal

    # 1. Strong upward impulse (+1.4% in 1h) -> UP
    rev_up = detect_btc_intraday_reversal(
        {"close": 44000.0, "return_1h_pct": 1.4, "ema_bias": "MIXED", "ema21_slope_pct": 0.05},
        {"ema_bias": "BEARISH_ALIGNED"},
        pct_threshold=1.0,
    )
    assert rev_up["direction"] == "UP"
    assert rev_up["move_pct"] == 1.4

    # 2. Strong live bar surge (+1.2% above last 15m close) -> UP even before candle close
    rev_live = detect_btc_intraday_reversal(
        {"close": 43000.0, "return_1h_pct": 0.2, "ema_bias": "BEARISH_ALIGNED", "ema21_slope_pct": -0.02},
        live_price=43550.0,
        pct_threshold=1.0,
    )
    assert rev_live["direction"] == "UP"
    assert rev_live["move_pct"] > 1.2

    # 3. 15m bearish structure flip with volume -> DOWN
    rev_dn = detect_btc_intraday_reversal(
        {
            "close": 45000.0,
            "ema50": 45200.0,
            "return_1h_pct": -0.6,
            "ema_bias": "BEARISH_ALIGNED",
            "ema21_slope_pct": -0.12,
            "volume_ratio": 1.5,
        },
        pct_threshold=1.0,
    )
    assert rev_dn["direction"] == "DOWN"

    # 4. Quiet ranging market -> None
    rev_none = detect_btc_intraday_reversal(
        {"close": 44000.0, "return_1h_pct": 0.15, "ema_bias": "FLAT_RANGING", "ema21_slope_pct": 0.01},
        pct_threshold=1.0,
    )
    assert rev_none["direction"] is None
