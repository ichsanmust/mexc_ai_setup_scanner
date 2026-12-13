"""Deterministic technical indicators, S/R structure detection, and pre-filter."""

from datetime import datetime, timezone
import time
from typing import Any, Optional

import numpy as np
import pandas as pd

from ..config import settings
from .mexc_public import INTERVAL_SECONDS_MAP


def compute_indicators_df(candles: list[dict[str, Any]]) -> pd.DataFrame:
    """Compute deterministic EMA 21/50/200, RSI 14, ATR 14, and Volume MA20."""
    df = pd.DataFrame(candles)
    if df.empty:
        return df

    df = df.sort_values("time").reset_index(drop=True)
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float)

    df["ema21"] = close.ewm(span=21, adjust=False).mean()
    df["ema50"] = close.ewm(span=50, adjust=False).mean()
    df["ema200"] = close.ewm(span=200, adjust=False).mean()

    # Wilder RSI 14
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # Handle zero-loss (all gains) and zero-gain (all losses) edge cases cleanly
    rsi = rsi.where(avg_loss != 0.0, 100.0)
    rsi = rsi.where(~((avg_gain == 0.0) & (avg_loss == 0.0)), 50.0)
    df["rsi14"] = rsi.fillna(50.0)

    # Wilder ATR 14
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    df["atr14"] = tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().bfill()

    # Wilder ADX 14 (+DI / -DI / ADX)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0.0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0.0), 0.0)
    atr_safe = df["atr14"].replace(0.0, np.nan)
    plus_di = 100.0 * (plus_dm.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean() / atr_safe)
    minus_di = 100.0 * (minus_dm.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean() / atr_safe)
    di_sum = (plus_di + minus_di).replace(0.0, np.nan)
    dx = (100.0 * (plus_di - minus_di).abs() / di_sum).fillna(0.0)
    df["plus_di14"] = plus_di.fillna(0.0).clip(0.0, 100.0)
    df["minus_di14"] = minus_di.fillna(0.0).clip(0.0, 100.0)
    df["adx14"] = dx.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean().fillna(0.0).clip(0.0, 100.0)

    # Choppiness Index 14 (>61.8 choppy/ranging, <38.2 strong trend)
    tr_sum14 = tr.rolling(window=14, min_periods=14).sum()
    hh14 = high.rolling(window=14, min_periods=14).max()
    ll14 = low.rolling(window=14, min_periods=14).min()
    hl_span14 = (hh14 - ll14).replace(0.0, np.nan)
    chop_ratio = (tr_sum14 / hl_span14).clip(lower=1.0)
    df["chop14"] = (100.0 * np.log10(chop_ratio) / np.log10(14.0)).fillna(50.0).clip(0.0, 100.0)

    df["vol_ma20"] = volume.rolling(window=20, min_periods=1).mean()
    df["volume_ratio"] = volume / df["vol_ma20"].replace(0.0, np.nan)
    df["volume_ratio"] = df["volume_ratio"].fillna(1.0)

    # DSS Bressert (Double Smoothed Stochastic: Stoch 10, EMA 9, Signal 5)
    pds = 10
    slw = 9
    trig = 5
    low_min = low.rolling(window=pds, min_periods=1).min()
    high_max = high.rolling(window=pds, min_periods=1).max()
    denom1 = (high_max - low_min).replace(0.0, np.nan)
    x_pre1 = (((close - low_min) / denom1) * 100.0).fillna(50.0)
    x_dss = x_pre1.ewm(span=slw, adjust=False).mean()

    x_low = x_dss.rolling(window=pds, min_periods=1).min()
    x_high = x_dss.rolling(window=pds, min_periods=1).max()
    denom2 = (x_high - x_low).replace(0.0, np.nan)
    x_pre2 = (((x_dss - x_low) / denom2) * 100.0).fillna(50.0)
    df["dss"] = x_pre2.ewm(span=slw, adjust=False).mean().clip(0.0, 100.0)
    df["dss_signal"] = df["dss"].ewm(span=trig, adjust=False).mean().clip(0.0, 100.0)
    return df


def _cluster_sr_zones(
    pts: list[tuple[int, float]],
    tolerance: float,
    total_bars: int,
) -> list[dict[str, Any]]:
    """Cluster nearby pivot points within `tolerance` into S/R zones with touch counts."""
    if not pts:
        return []
    ordered = sorted(pts, key=lambda x: x[1])
    clusters: list[list[tuple[int, float]]] = []
    for idx, price in ordered:
        if not clusters:
            clusters.append([(idx, price)])
            continue
        cur = clusters[-1]
        cur_mean = sum(p for _, p in cur) / len(cur)
        if abs(price - cur_mean) <= tolerance:
            cur.append((idx, price))
        else:
            clusters.append([(idx, price)])
    zones: list[dict[str, Any]] = []
    for cl in clusters:
        avg_price = sum(p for _, p in cl) / len(cl)
        last_idx = max(i for i, _ in cl)
        zones.append(
            {
                "price": round(avg_price, 8),
                "touches": len(cl),
                "last_bars_ago": (total_bars - 1) - last_idx,
            }
        )
    return zones


def detect_swings_and_sr(
    df: pd.DataFrame,
    pivot_radius: int = 3,
    lookback_bars: int = 100,
) -> dict[str, Any]:
    """Identify swing pivots, S/R levels, market structure (HH/HL/LH/LL), and sweep flags."""
    sub = df.tail(lookback_bars).reset_index(drop=True)
    current_close = float(sub["close"].iloc[-1])
    highs = sub["high"].to_numpy(dtype=float)
    lows = sub["low"].to_numpy(dtype=float)
    closes = sub["close"].to_numpy(dtype=float)

    pivot_high_pts: list[tuple[int, float]] = []
    pivot_low_pts: list[tuple[int, float]] = []

    n = len(sub)
    for i in range(pivot_radius, max(pivot_radius, n - pivot_radius)):
        window_h = highs[i - pivot_radius : i + pivot_radius + 1]
        window_l = lows[i - pivot_radius : i + pivot_radius + 1]
        if highs[i] == np.max(window_h):
            pivot_high_pts.append((i, float(highs[i])))
        if lows[i] == np.min(window_l):
            pivot_low_pts.append((i, float(lows[i])))

    pivot_highs = [p for _, p in pivot_high_pts]
    pivot_lows = [p for _, p in pivot_low_pts]

    recent_swing_high = pivot_highs[-1] if pivot_highs else float(np.max(highs[-min(20, n) :]))
    recent_swing_low = pivot_lows[-1] if pivot_lows else float(np.min(lows[-min(20, n) :]))

    # Prior swings strictly before the last 3 bars (so sweep detection doesn't confuse the sweep bar itself)
    prior_highs = [p for idx, p in pivot_high_pts if idx < max(0, n - 3)]
    prior_lows = [p for idx, p in pivot_low_pts if idx < max(0, n - 3)]
    prior_swing_high = round(prior_highs[-1], 8) if prior_highs else None
    prior_swing_low = round(prior_lows[-1], 8) if prior_lows else None

    tail_start = max(0, n - 3)
    swept_prior_low = bool(
        prior_swing_low is not None
        and any(lows[k] < prior_swing_low and closes[k] > prior_swing_low for k in range(tail_start, n))
    )
    swept_prior_high = bool(
        prior_swing_high is not None
        and any(highs[k] > prior_swing_high and closes[k] < prior_swing_high for k in range(tail_start, n))
    )

    if len(pivot_highs) >= 2 and len(pivot_lows) >= 2:
        if pivot_highs[-1] > pivot_highs[-2] and pivot_lows[-1] > pivot_lows[-2]:
            structure_bias = "HH_HL"
        elif pivot_highs[-1] < pivot_highs[-2] and pivot_lows[-1] < pivot_lows[-2]:
            structure_bias = "LH_LL"
        else:
            structure_bias = "MIXED_RANGE"
    else:
        structure_bias = "INSUFFICIENT"

    supports_below = [lvl for lvl in pivot_lows if lvl < current_close]
    resistances_above = [lvl for lvl in pivot_highs if lvl > current_close]

    support_is_fallback = not bool(supports_below)
    resistance_is_fallback = not bool(resistances_above)
    nearest_support = max(supports_below) if supports_below else float(np.min(lows))
    nearest_resistance = min(resistances_above) if resistances_above else float(np.max(highs))

    atr_last = float(sub["atr14"].iloc[-1]) if "atr14" in sub.columns and not sub.empty else 0.0
    cluster_tol = max(0.4 * atr_last, current_close * 0.0025, 1e-12)
    sup_zones_all = [
        z for z in _cluster_sr_zones(pivot_low_pts, cluster_tol, n) if z["price"] < current_close
    ]
    res_zones_all = [
        z for z in _cluster_sr_zones(pivot_high_pts, cluster_tol, n) if z["price"] > current_close
    ]
    sup_zones = sorted(sup_zones_all, key=lambda z: current_close - z["price"])[:3]
    res_zones = sorted(res_zones_all, key=lambda z: z["price"] - current_close)[:3]
    nearest_support_touches = sup_zones[0]["touches"] if sup_zones else 0
    nearest_resistance_touches = res_zones[0]["touches"] if res_zones else 0

    return {
        "recent_swing_high": round(recent_swing_high, 8),
        "recent_swing_low": round(recent_swing_low, 8),
        "prior_swing_high": prior_swing_high,
        "prior_swing_low": prior_swing_low,
        "swept_prior_high": swept_prior_high,
        "swept_prior_low": swept_prior_low,
        "structure_bias": structure_bias,
        "nearest_support": round(nearest_support, 8),
        "nearest_resistance": round(nearest_resistance, 8),
        "nearest_support_touches": nearest_support_touches,
        "nearest_resistance_touches": nearest_resistance_touches,
        "support_zones": sup_zones,
        "resistance_zones": res_zones,
        "support_is_fallback": support_is_fallback,
        "resistance_is_fallback": resistance_is_fallback,
        "pivot_highs_recent": [
            {"price": round(p, 8), "bars_ago": (n - 1) - idx} for idx, p in pivot_high_pts[-4:]
        ],
        "pivot_lows_recent": [
            {"price": round(p, 8), "bars_ago": (n - 1) - idx} for idx, p in pivot_low_pts[-4:]
        ],
    }


def _candle_metrics(row: pd.Series) -> dict[str, Any]:
    """Summarize body, wick proportions, volume, and direction of a single candle."""
    o = float(row["open"])
    h = float(row["high"])
    l = float(row["low"])
    c = float(row["close"])
    v = float(row.get("volume", 0.0))
    full_range = max(h - l, 1e-12)
    body = abs(c - o)
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l
    is_bullish = c >= o
    return {
        "open": round(o, 8),
        "high": round(h, 8),
        "low": round(l, 8),
        "close": round(c, 8),
        "volume": round(v, 4),
        "is_bullish": is_bullish,
        "direction": "BULLISH" if is_bullish else "BEARISH",
        "body_pct": round((body / full_range) * 100.0, 2),
        "upper_wick_pct": round((upper_wick / full_range) * 100.0, 2),
        "lower_wick_pct": round((lower_wick / full_range) * 100.0, 2),
    }


def filter_closed_candles(
    candles: list[dict[str, Any]],
    interval: str,
    now_ts: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Drop in-progress (unclosed) candles where time + interval_seconds > now_ts.

    Returns (closed_candles, forming_candle_metrics_or_none).
    """
    step_sec = INTERVAL_SECONDS_MAP.get(interval)
    if not candles or step_sec is None:
        return candles, None

    ref_ts = int(now_ts if now_ts is not None else time.time())
    ordered = sorted(candles, key=lambda c: int(c["time"]))
    closed = [c for c in ordered if int(c["time"]) + step_sec <= ref_ts]
    unclosed = [c for c in ordered if int(c["time"]) + step_sec > ref_ts]

    forming: dict[str, Any] | None = None
    if unclosed:
        forming = _candle_metrics(pd.Series(unclosed[-1]))
        forming["is_closed"] = False
    return closed, forming


def summarize_timeframe(
    candles: list[dict[str, Any]],
    interval: str,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Compute structured feature summary for a single timeframe using closed candles only."""
    closed_candles, forming_candle = filter_closed_candles(candles, interval, now_ts=now_ts)
    target_candles = closed_candles if closed_candles else candles
    df = compute_indicators_df(target_candles)
    last = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else last

    close = float(last["close"])
    ema21 = float(last["ema21"])
    ema50 = float(last["ema50"])
    ema200 = float(last["ema200"])
    atr14 = float(last["atr14"])
    rsi14 = float(last["rsi14"])
    prev_rsi14 = float(prev["rsi14"])

    atr_pct = (atr14 / close * 100.0) if close > 0 else 0.0
    levels = detect_swings_and_sr(df)

    if close > ema50 > ema200 and ema21 > ema50:
        ema_bias = "BULLISH_ALIGNED"
    elif close < ema50 < ema200 and ema21 < ema50:
        ema_bias = "BEARISH_ALIGNED"
    elif abs(ema21 - ema50) / max(close, 1e-12) < 0.004:
        ema_bias = "FLAT_RANGING"
    else:
        ema_bias = "MIXED"

    # Range compression check over last 12 bars vs 40 bars
    recent_12 = df.tail(12)
    recent_40 = df.tail(40)
    range_12 = float(recent_12["high"].max() - recent_12["low"].min())
    range_40 = max(float(recent_40["high"].max() - recent_40["low"].min()), 1e-12)
    compression_ratio = round(range_12 / range_40, 3)

    recent_candles = [_candle_metrics(df.iloc[idx]) for idx in range(max(0, len(df) - 3), len(df))]
    compact_candles = [
        {
            "o": round(float(df.iloc[idx]["open"]), 8),
            "h": round(float(df.iloc[idx]["high"]), 8),
            "l": round(float(df.iloc[idx]["low"]), 8),
            "c": round(float(df.iloc[idx]["close"]), 8),
            "vr": round(float(df.iloc[idx]["volume_ratio"]), 2),
        }
        for idx in range(max(0, len(df) - 15), len(df))
    ]

    dss_now = float(last["dss"])
    dss_sig_now = float(last["dss_signal"])
    prev_dss = float(prev["dss"])
    prev_dss_sig = float(prev["dss_signal"])

    slope_idx = max(0, len(df) - 6)
    ema21_prev5 = float(df.iloc[slope_idx]["ema21"])
    ema50_prev5 = float(df.iloc[slope_idx]["ema50"])
    ema21_slope_pct = round(((ema21 - ema21_prev5) / ema21_prev5 * 100.0) if ema21_prev5 else 0.0, 3)
    ema50_slope_pct = round(((ema50 - ema50_prev5) / ema50_prev5 * 100.0) if ema50_prev5 else 0.0, 3)

    adx14 = float(last["adx14"])
    plus_di14 = float(last["plus_di14"])
    minus_di14 = float(last["minus_di14"])
    chop14 = float(last["chop14"])
    if adx14 >= 25.0:
        adx_state = "STRONG_TREND"
    elif adx14 >= 18.0:
        adx_state = "WEAK_TREND"
    else:
        adx_state = "CHOPPY_NO_TREND"

    # Daily VWAP (UTC day of last closed bar) & Previous Day High / Low (PDH / PDL)
    daily_vwap: float | None = None
    dist_to_vwap_pct: float | None = None
    pdh: float | None = None
    pdl: float | None = None
    if "time" in df.columns and len(df) > 0:
        ts_arr = df["time"].astype("int64")
        day_arr = ts_arr // 86400
        cur_day = int(day_arr.iloc[-1])
        cur_day_df = df[day_arr == cur_day]
        if not cur_day_df.empty:
            tp_series = (
                cur_day_df["high"].astype(float)
                + cur_day_df["low"].astype(float)
                + cur_day_df["close"].astype(float)
            ) / 3.0
            vol_series = cur_day_df["volume"].astype(float)
            vol_sum = float(vol_series.sum())
            if vol_sum > 0:
                daily_vwap = round(float((tp_series * vol_series).sum() / vol_sum), 8)
                if daily_vwap > 0:
                    dist_to_vwap_pct = round((close - daily_vwap) / daily_vwap * 100.0, 3)
        prev_day_df = df[day_arr == (cur_day - 1)]
        if not prev_day_df.empty:
            pdh = round(float(prev_day_df["high"].astype(float).max()), 8)
            pdl = round(float(prev_day_df["low"].astype(float).min()), 8)

    # Trailing 1h & 4h returns (used for Relative Strength vs BTC)
    step_sec = INTERVAL_SECONDS_MAP.get(interval, 900)
    return_1h_pct: float | None = None
    return_4h_pct: float | None = None
    if step_sec > 0 and close > 0:
        bars_1h = max(1, round(3600 / step_sec))
        bars_4h = max(1, round(14400 / step_sec))
        if len(df) > bars_1h:
            ref_1h = float(df.iloc[-1 - bars_1h]["close"])
            if ref_1h > 0:
                return_1h_pct = round((close - ref_1h) / ref_1h * 100.0, 3)
        if len(df) > bars_4h:
            ref_4h = float(df.iloc[-1 - bars_4h]["close"])
            if ref_4h > 0:
                return_4h_pct = round((close - ref_4h) / ref_4h * 100.0, 3)

    summary = {
        "interval": interval,
        "bars_count": len(df),
        "close": round(close, 8),
        "ema21": round(ema21, 8),
        "ema50": round(ema50, 8),
        "ema200": round(ema200, 8),
        "ema_bias": ema_bias,
        "ema21_slope_pct": ema21_slope_pct,
        "ema50_slope_pct": ema50_slope_pct,
        "dist_to_ema21_pct": round(((close - ema21) / ema21 * 100.0) if ema21 else 0.0, 3),
        "dist_to_ema50_pct": round(((close - ema50) / ema50 * 100.0) if ema50 else 0.0, 3),
        "dist_to_ema200_pct": round(((close - ema200) / ema200 * 100.0) if ema200 else 0.0, 3),
        "rsi14": round(rsi14, 2),
        "prev_rsi14": round(prev_rsi14, 2),
        "adx14": round(adx14, 2),
        "plus_di14": round(plus_di14, 2),
        "minus_di14": round(minus_di14, 2),
        "adx_state": adx_state,
        "chop14": round(chop14, 2),
        "daily_vwap": daily_vwap,
        "dist_to_vwap_pct": dist_to_vwap_pct,
        "pdh": pdh,
        "pdl": pdl,
        "return_1h_pct": return_1h_pct,
        "return_4h_pct": return_4h_pct,
        "dss": round(dss_now, 2),
        "prev_dss": round(prev_dss, 2),
        "dss_signal": round(dss_sig_now, 2),
        "prev_dss_signal": round(prev_dss_sig, 2),
        "dss_cross_up": bool(prev_dss <= prev_dss_sig and dss_now > dss_sig_now),
        "dss_cross_down": bool(prev_dss >= prev_dss_sig and dss_now < dss_sig_now),
        "atr14": round(atr14, 8),
        "atr_pct": round(atr_pct, 3),
        "vol_ma20": round(float(last["vol_ma20"]), 4),
        "current_volume": round(float(last["volume"]), 4),
        "volume_ratio": round(float(last["volume_ratio"]), 3),
        "compression_ratio": compression_ratio,
        **levels,
        "dist_to_support_pct": round(((close - levels["nearest_support"]) / close * 100.0) if close else 0.0, 3),
        "dist_to_resistance_pct": round(
            ((levels["nearest_resistance"] - close) / close * 100.0) if close else 0.0, 3
        ),
        "recent_candles": recent_candles,
        "compact_candles_15": compact_candles,
    }
    if forming_candle is not None:
        summary["forming_candle"] = forming_candle
    return summary


def _build_level_candidates(
    htf_summary: dict[str, Any],
    ltf_summary: dict[str, Any],
    last_price: float,
    is_scalp: bool = False,
) -> dict[str, Any]:
    """Pre-compute deterministic SL/TP candidates and resulting R:R ratios from market_price."""
    ltf_atr = float(ltf_summary.get("atr14") or 0.0)
    htf_atr = float(htf_summary.get("atr14") or 0.0)
    ref = last_price if last_price > 0 else float(ltf_summary.get("close") or 0.0)

    # Scalp buffer: 0.8-1.2x ATR, Default/Swing: 0.5-1.0x ATR
    atr_tight = 0.8 if is_scalp else 0.5
    atr_swing = 1.2 if is_scalp else 1.0

    def _rr(entry: float, sl: float, tp: float) -> Optional[float]:
        risk = abs(entry - sl)
        if risk <= 0:
            return None
        return round(abs(tp - entry) / risk, 2)

    # Anchor SL candidates to the outermost nearby structural level (swing, nearest S/R, and recent candle wicks)
    # so the ATR buffer clears actual resistance/support instead of landing right on top of it.
    recent_candles = ltf_summary.get("recent_candles") or []
    recent_tail = recent_candles[-3:] if isinstance(recent_candles, list) else []

    long_anchor = float(ltf_summary["recent_swing_low"])
    short_anchor = float(ltf_summary["recent_swing_high"])
    if ltf_atr > 0 and ref > 0:
        max_anchor_dist = 2.5 * ltf_atr
        long_candidates_raw = [ltf_summary.get("nearest_support")]
        short_candidates_raw = [ltf_summary.get("nearest_resistance")]
        for c in recent_tail:
            if isinstance(c, dict):
                long_candidates_raw.append(c.get("low"))
                short_candidates_raw.append(c.get("high"))
        for raw_lvl in long_candidates_raw:
            if raw_lvl is None:
                continue
            lvl = float(raw_lvl)
            if 0 < lvl < ref and (ref - lvl) <= max_anchor_dist and lvl < long_anchor:
                long_anchor = lvl
        for raw_lvl in short_candidates_raw:
            if raw_lvl is None:
                continue
            lvl = float(raw_lvl)
            if lvl > ref and (lvl - ref) <= max_anchor_dist and lvl > short_anchor:
                short_anchor = lvl

    long_sl_tight = round(max(1e-8, long_anchor - atr_tight * ltf_atr), 8)
    long_sl_swing = round(max(1e-8, long_anchor - atr_swing * ltf_atr), 8)
    long_tp_1 = round(float(ltf_summary["nearest_resistance"]), 8)
    long_tp_2 = round(float(htf_summary["nearest_resistance"]), 8)
    long_tp_3 = round(ref + 3.0 * htf_atr, 8) if htf_atr > 0 else long_tp_2

    short_sl_tight = round(short_anchor + atr_tight * ltf_atr, 8)
    short_sl_swing = round(short_anchor + atr_swing * ltf_atr, 8)
    short_tp_1 = round(float(ltf_summary["nearest_support"]), 8)
    short_tp_2 = round(float(htf_summary["nearest_support"]), 8)
    short_tp_3 = round(max(1e-8, ref - 3.0 * htf_atr), 8) if htf_atr > 0 else short_tp_2

    return {
        "reference_price": round(ref, 8),
        "long": {
            "entry_limit_ema21": ltf_summary["ema21"],
            "sl_candidates": {"swing_tight": long_sl_tight, "swing_swing": long_sl_swing},
            "tp_candidates": {"ltf_res": long_tp_1, "htf_res": long_tp_2, "htf_3atr": long_tp_3},
            "rr_from_market_vs_sl": {
                "tp_ltf_res": _rr(ref, long_sl_tight, long_tp_1) if long_sl_tight < ref < long_tp_1 else None,
                "tp_htf_res": _rr(ref, long_sl_tight, long_tp_2) if long_sl_tight < ref < long_tp_2 else None,
                "tp_htf_3atr": _rr(ref, long_sl_tight, long_tp_3) if long_sl_tight < ref < long_tp_3 else None,
            },
        },
        "short": {
            "entry_limit_ema21": ltf_summary["ema21"],
            "sl_candidates": {"swing_tight": short_sl_tight, "swing_swing": short_sl_swing},
            "tp_candidates": {"ltf_sup": short_tp_1, "htf_sup": short_tp_2, "htf_3atr": short_tp_3},
            "rr_from_market_vs_sl": {
                "tp_ltf_sup": _rr(ref, short_sl_tight, short_tp_1) if short_tp_1 < ref < short_sl_tight else None,
                "tp_htf_sup": _rr(ref, short_sl_tight, short_tp_2) if short_tp_2 < ref < short_sl_tight else None,
                "tp_htf_3atr": _rr(ref, short_sl_tight, short_tp_3) if short_tp_3 < ref < short_sl_tight else None,
            },
        },
    }


def prescreen_for_strategy(
    strategy: str,
    htf_summary: dict[str, Any],
    ltf_summary: dict[str, Any],
    risk_profile: str = "CONSERVATIVE",
) -> tuple[bool, str]:
    """Deterministic fast-fail rules mirroring hard NO_TRADE conditions in each strategy prompt.

    Runs before the LLM call so obviously non-qualifying pairs don't consume tokens.
    Only rules that the prompts already treat as mandatory NO_TRADE are enforced here.
    Volume thresholds are relaxed for MODERATE/AGGRESSIVE because those risk profiles
    explicitly override secondary volume requirements in the LLM instructions.
    """
    strat = strategy.strip().upper()
    profile = (risk_profile or "CONSERVATIVE").strip().upper()
    if strat in {"TREND_PULLBACK", "SWING_TREND_PULLBACK"}:
        if htf_summary.get("ema_bias") == "FLAT_RANGING":
            return False, "HTF FLAT_RANGING: tidak ada arah tren untuk pullback"
    elif strat == "BREAKOUT_MOMENTUM":
        min_vr = {"MODERATE": 1.0, "AGGRESSIVE": 0.8}.get(profile, 1.2)
        vr = float(ltf_summary.get("volume_ratio") or 0.0)
        if vr < min_vr:
            return False, f"LTF volume_ratio {vr:.2f} < {min_vr:.2f} (syarat konfirmasi breakout)"
    elif strat == "INTRADAY_BREAKOUT_RETEST":
        min_vr = {"MODERATE": 1.0, "AGGRESSIVE": 0.85}.get(profile, 1.15)
        vr = float(ltf_summary.get("volume_ratio") or 0.0)
        if vr < min_vr:
            return False, f"LTF volume_ratio {vr:.2f} < {min_vr:.2f} (syarat konfirmasi breakout/retest)"
    elif strat == "MEAN_REVERSION_SCALP":
        vr = float(ltf_summary.get("volume_ratio") or 0.0)
        if vr >= 1.8:
            return False, f"LTF volume_ratio {vr:.2f} >= 1.80 (ekspansi bervolume, bukan kondisi range)"
    elif strat == "SCALP_LIQUIDITY_SWEEP_REVERSAL":
        min_vr = {"MODERATE": 1.1, "AGGRESSIVE": 0.9}.get(profile, 1.35)
        vr = float(ltf_summary.get("volume_ratio") or 0.0)
        if vr < min_vr:
            return False, f"LTF volume_ratio {vr:.2f} < {min_vr:.2f} (syarat konfirmasi volume liquidity sweep)"
    elif strat == "SWING_CONTRARIAN_SQUEEZE":
        min_vr = {"MODERATE": 1.0, "AGGRESSIVE": 0.85}.get(profile, 1.2)
        vr = float(ltf_summary.get("volume_ratio") or 0.0)
        if vr < min_vr:
            return False, f"LTF volume_ratio {vr:.2f} < {min_vr:.2f} (syarat konfirmasi volume reversal squeeze)"
    return True, "OK"


def build_session_context(
    now_ts: int | None = None,
    ticker: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute UTC market session and countdown to the next funding settlement."""
    ref_ts = int(now_ts if now_ts is not None else time.time())
    dt = datetime.fromtimestamp(ref_ts, tz=timezone.utc)
    hour = dt.hour
    if 0 <= hour < 7:
        session = "ASIA"
    elif 7 <= hour < 13:
        session = "LONDON"
    elif 13 <= hour < 17:
        session = "NY_OVERLAP"
    else:
        session = "NY_LATE"

    minutes_to_funding: int | None = None
    next_settle_raw = (ticker or {}).get("nextSettleTime")
    if next_settle_raw is not None:
        try:
            ns = int(next_settle_raw)
            if ns > 10_000_000_000:
                ns = ns // 1000
            if ns > ref_ts:
                minutes_to_funding = max(0, int(round((ns - ref_ts) / 60.0)))
        except (TypeError, ValueError):
            minutes_to_funding = None

    if minutes_to_funding is None:
        # Standard 8h crypto perpetual funding schedule: 00:00, 08:00, 16:00 UTC
        sec_into_cycle = ref_ts % 28800
        minutes_to_funding = max(0, int(round((28800 - sec_into_cycle) / 60.0)))

    return {
        "utc_hour": hour,
        "session": session,
        "minutes_to_funding": minutes_to_funding,
        "funding_imminent": minutes_to_funding <= 20,
    }


def summarize_orderbook(
    depth: dict[str, Any] | None,
    last_price: float = 0.0,
    top_levels: int = 10,
) -> dict[str, Any] | None:
    """Summarize MEXC orderbook depth into spread, top-N notional, and bid/ask imbalance."""
    if not isinstance(depth, dict):
        return None
    raw_bids = depth.get("bids") or []
    raw_asks = depth.get("asks") or []
    if not raw_bids or not raw_asks:
        return None

    bids: list[tuple[float, float]] = []
    asks: list[tuple[float, float]] = []
    for row in raw_bids[:top_levels]:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            p, v = float(row[0]), float(row[1])
            if p > 0 and v >= 0:
                bids.append((p, v))
    for row in raw_asks[:top_levels]:
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            p, v = float(row[0]), float(row[1])
            if p > 0 and v >= 0:
                asks.append((p, v))

    if not bids or not asks:
        return None

    best_bid = max(p for p, _ in bids)
    best_ask = min(p for p, _ in asks)
    ref_price = last_price if last_price > 0 else (best_bid + best_ask) / 2.0
    spread_pct = round((best_ask - best_bid) / ref_price * 100.0, 4) if ref_price > 0 and best_ask >= best_bid else 0.0

    bid_notional = sum(p * v for p, v in bids)
    ask_notional = sum(p * v for p, v in asks)
    total_notional = bid_notional + ask_notional
    imbalance = round((bid_notional - ask_notional) / total_notional, 3) if total_notional > 0 else 0.0
    if imbalance >= 0.2:
        book_bias = "BID_HEAVY"
    elif imbalance <= -0.2:
        book_bias = "ASK_HEAVY"
    else:
        book_bias = "BALANCED"

    return {
        "best_bid": round(best_bid, 8),
        "best_ask": round(best_ask, 8),
        "spread_pct": spread_pct,
        "bid_notional_top10": round(bid_notional, 2),
        "ask_notional_top10": round(ask_notional, 2),
        "imbalance_ratio": imbalance,
        "book_bias": book_bias,
    }


def prefilter_and_build_snapshot(
    symbol: str,
    ticker: dict[str, Any],
    htf_candles: list[dict[str, Any]],
    ltf_candles: list[dict[str, Any]],
    min_atr_pct: float | None = None,
    max_atr_pct: float | None = None,
    htf_interval: str | None = None,
    ltf_interval: str | None = None,
    min_candles: int = 60,
    now_ts: int | None = None,
    contract: dict[str, Any] | None = None,
    market_context: dict[str, Any] | None = None,
    is_scalp: bool | None = None,
    oi_delta: dict[str, Any] | None = None,
) -> tuple[bool, str, Optional[dict[str, Any]]]:
    """Run lightweight pre-filters and build structured multi-timeframe AI snapshot."""
    min_atr = settings.min_atr_pct if min_atr_pct is None else min_atr_pct
    max_atr = settings.max_atr_pct if max_atr_pct is None else max_atr_pct
    htf_iv = htf_interval or settings.htf_interval
    ltf_iv = ltf_interval or settings.ltf_interval

    htf_closed, _ = filter_closed_candles(htf_candles, htf_iv, now_ts=now_ts)
    ltf_closed, _ = filter_closed_candles(ltf_candles, ltf_iv, now_ts=now_ts)
    if len(htf_closed) < min_candles or len(ltf_closed) < min_candles:
        return False, f"Insufficient closed candles (htf={len(htf_closed)}, ltf={len(ltf_closed)})", None

    htf_summary = summarize_timeframe(htf_candles, htf_iv, now_ts=now_ts)
    ltf_summary = summarize_timeframe(ltf_candles, ltf_iv, now_ts=now_ts)

    ltf_atr_pct = ltf_summary["atr_pct"]
    if ltf_atr_pct < min_atr:
        return False, f"Low volatility pre-filter (LTF ATR% {ltf_atr_pct:.3f} < {min_atr})", None
    if ltf_atr_pct > max_atr:
        return False, f"Extreme volatility pre-filter (LTF ATR% {ltf_atr_pct:.3f} > {max_atr})", None

    vol_24h_quote = float(ticker.get("amount24") or 0.0)
    if vol_24h_quote <= 0:
        return False, "Zero 24h quote volume", None

    last_price = float(ticker.get("lastPrice") or ltf_summary["close"])
    funding_rate = float(ticker.get("fundingRate") or 0.0)
    hold_vol = float(ticker.get("holdVol") or 0.0)
    contract_size = float((contract or {}).get("contractSize") or 0.0)
    oi_usdt = round(hold_vol * contract_size * last_price, 2) if (contract_size > 0 and last_price > 0) else None
    oi_to_vol = round(oi_usdt / vol_24h_quote, 3) if (oi_usdt is not None and vol_24h_quote > 0) else None

    fair_price = float(ticker.get("fairPrice") or 0.0)
    index_price = float(ticker.get("indexPrice") or 0.0)
    mark_index_basis_pct = (
        round((fair_price - index_price) / index_price * 100.0, 4)
        if (fair_price > 0 and index_price > 0)
        else None
    )
    last_fair_diff_pct = (
        round((last_price - fair_price) / fair_price * 100.0, 4)
        if (last_price > 0 and fair_price > 0)
        else None
    )

    market_ticker: dict[str, Any] = {
        "last_price": last_price,
        "fair_price": fair_price,
        "index_price": index_price,
        "mark_index_basis_pct": mark_index_basis_pct,
        "last_fair_diff_pct": last_fair_diff_pct,
        "change_24h_pct": round(float(ticker.get("riseFallRate") or 0.0) * 100.0, 3),
        "quote_volume_24h": round(vol_24h_quote, 2),
        "funding_rate": funding_rate,
        "funding_rate_pct": round(funding_rate * 100.0, 4),
        "funding_extreme": abs(funding_rate) >= 0.0005,
        "open_interest_hold_vol": hold_vol,
        "high_24h": float(ticker.get("high24Price") or 0.0),
        "low_24h": float(ticker.get("lower24Price") or 0.0),
    }
    if oi_usdt is not None:
        market_ticker["open_interest_usdt"] = oi_usdt
        market_ticker["oi_to_volume_ratio"] = oi_to_vol
    if isinstance(oi_delta, dict):
        if oi_delta.get("oi_delta_pct") is not None:
            market_ticker["oi_delta_pct"] = oi_delta["oi_delta_pct"]
        if oi_delta.get("oi_delta_minutes") is not None:
            market_ticker["oi_delta_minutes"] = oi_delta["oi_delta_minutes"]

    snapshot: dict[str, Any] = {
        "symbol": symbol,
        "market_ticker": market_ticker,
        "session_context": build_session_context(now_ts=now_ts, ticker=ticker),
        "htf_1h": htf_summary,
        "ltf_15m": ltf_summary,
        "level_candidates": _build_level_candidates(
            htf_summary,
            ltf_summary,
            last_price,
            # Strategi scalp (baik LTF <= Min5 maupun trade_style SCALP di Min15) butuh buffer SL ATR lebih lebar.
            is_scalp=(
                bool(is_scalp)
                if is_scalp is not None
                else INTERVAL_SECONDS_MAP.get(ltf_iv, 900) <= 300
            ),
        ),
    }
    if market_context is not None:
        snapshot["market_context"] = market_context
        btc_ctx = market_context.get("btc") if isinstance(market_context, dict) else None
        if isinstance(btc_ctx, dict) and symbol.strip().upper() != "BTC_USDT":
            btc_ltf = btc_ctx.get("ltf") or {}
            btc_htf = btc_ctx.get("htf") or {}
            alt_r1 = ltf_summary.get("return_1h_pct")
            btc_r1 = btc_ltf.get("return_1h_pct")
            alt_r4 = htf_summary.get("return_4h_pct") if htf_summary.get("return_4h_pct") is not None else ltf_summary.get("return_4h_pct")
            btc_r4 = btc_htf.get("return_4h_pct") if btc_htf.get("return_4h_pct") is not None else btc_ltf.get("return_4h_pct")
            rs_1h = round(float(alt_r1) - float(btc_r1), 3) if (alt_r1 is not None and btc_r1 is not None) else None
            rs_4h = round(float(alt_r4) - float(btc_r4), 3) if (alt_r4 is not None and btc_r4 is not None) else None
            if rs_1h is not None or rs_4h is not None:
                anchor_rs = rs_4h if rs_4h is not None else rs_1h
                if anchor_rs >= 0.5:
                    rs_bias = "OUTPERFORMING"
                elif anchor_rs <= -0.5:
                    rs_bias = "UNDERPERFORMING"
                else:
                    rs_bias = "NEUTRAL"
                snapshot["relative_strength_vs_btc"] = {
                    "rs_1h_pct": rs_1h,
                    "rs_4h_pct": rs_4h,
                    "rs_bias": rs_bias,
                }
    return True, "OK", snapshot


def score_hunter_candidate(
    symbol: str,
    summary: dict[str, Any],
    ticker: dict[str, Any],
    *,
    rule_score: float = 0.0,
    btc_return_1h: float | None = None,
    oi_delta_pct: float | None = None,
    quiet: bool = False,
) -> tuple[float, list[str], dict[str, Any]]:
    """Stage-1 Wide-Net deterministic scorer for AI_AUTOPILOT (AI Hunter) mode.

    Evaluates a single fast timeframe summary (e.g., Min15) to detect actionable setup
    maturity (sweeps, volatility squeezes, clean trends near S/R, volume/RS anomalies)
    with zero LLM tokens, returning (hunter_score 0..100, tags, compact_triage_profile).
    """
    score = 25.0 + min(15.0, max(0.0, float(rule_score)) * 0.15)
    tags: list[str] = []

    ema_bias = str(summary.get("ema_bias") or "MIXED")
    structure_bias = str(summary.get("structure_bias") or "MIXED_RANGE")
    adx14 = float(summary.get("adx14") or 0.0)
    chop14 = float(summary.get("chop14") or 50.0)
    rsi14 = float(summary.get("rsi14") or 50.0)
    atr_pct = float(summary.get("atr_pct") or 0.0)
    vol_ratio = float(summary.get("volume_ratio") or 1.0)
    comp_ratio = float(summary.get("compression_ratio") or 1.0)
    swept_low = bool(summary.get("swept_prior_low"))
    swept_high = bool(summary.get("swept_prior_high"))
    dist_sup = summary.get("dist_to_support_pct")
    dist_res = summary.get("dist_to_resistance_pct")
    dist_ema21 = summary.get("dist_to_ema21_pct")
    ret_1h = summary.get("return_1h_pct")

    if swept_low or swept_high:
        score += 22.0
        tags.append("sweep_low" if swept_low else "sweep_high")

    if comp_ratio <= 0.55:
        score += 16.0
        tags.append(f"squeeze:{comp_ratio:.2f}")
    elif comp_ratio <= 0.72:
        score += 6.0

    is_aligned_trend = ema_bias in {"BULLISH_ALIGNED", "BEARISH_ALIGNED"}
    if is_aligned_trend and adx14 >= 20.0 and chop14 < 58.0:
        score += 18.0
        tags.append(f"trend:{'bull' if ema_bias == 'BULLISH_ALIGNED' else 'bear'}")
        if dist_ema21 is not None and abs(float(dist_ema21)) <= 0.8:
            score += 8.0
            tags.append("near_ema21")
    elif structure_bias in {"HH_HL", "LH_LL"} and adx14 >= 18.0:
        score += 8.0

    near_sr = False
    if dist_sup is not None and 0.0 <= float(dist_sup) <= 1.2:
        near_sr = True
        tags.append(f"near_sup:{float(dist_sup):.2f}%")
    if dist_res is not None and 0.0 <= float(dist_res) <= 1.2:
        near_sr = True
        tags.append(f"near_res:{float(dist_res):.2f}%")
    if near_sr:
        score += 12.0

    if vol_ratio >= 1.5:
        score += 12.0
        tags.append(f"vol_spike:{vol_ratio:.1f}x")
    elif vol_ratio >= 1.15:
        score += 6.0

    rs_1h: float | None = None
    if ret_1h is not None and btc_return_1h is not None and symbol.strip().upper() != "BTC_USDT":
        rs_1h = round(float(ret_1h) - float(btc_return_1h), 2)
        if abs(rs_1h) >= 0.8:
            score += 8.0
            tags.append(f"rs_1h:{rs_1h:+.1f}%")

    if oi_delta_pct is not None and oi_delta_pct >= 0.5:
        score += 6.0
        tags.append(f"oi_up:{oi_delta_pct:+.1f}%")

    if quiet:
        # Mode Market Sepi: range sideways rapi = peluang pantulan tepi box, bukan penalti.
        if chop14 >= 58.0 and adx14 < 20.0 and near_sr:
            score += 10.0
            tags.append("range_edge")
        if rs_1h is not None and abs(rs_1h) >= 0.4 and abs(rs_1h) < 0.8:
            score += 4.0
            tags.append(f"rs_1h:{rs_1h:+.1f}%")

    # Penalties for dead, choppy, or exhausted markets
    if quiet:
        if atr_pct < 0.05:
            score -= 22.0
            tags.append("dead_atr")
        elif atr_pct > 5.0:
            score -= 10.0
    elif atr_pct < 0.12:
        score -= 22.0
        tags.append("low_atr")
    elif atr_pct > 5.0:
        score -= 10.0

    if not quiet and chop14 >= 64.0 and not (swept_low or swept_high) and comp_ratio > 0.55:
        score -= 18.0
        tags.append("choppy")

    if (rsi14 >= 80.0 or rsi14 <= 20.0) and not (swept_low or swept_high):
        score -= 10.0
        tags.append("overextended")

    final_score = round(max(0.0, min(100.0, score)), 2)

    compact_profile: dict[str, Any] = {
        "symbol": symbol,
        "hunter_score": final_score,
        "rule_score": round(float(rule_score), 1),
        "tf": summary.get("interval"),
        "ema_bias": ema_bias,
        "structure": structure_bias,
        "adx14": round(adx14, 1),
        "chop14": round(chop14, 1),
        "rsi14": round(rsi14, 1),
        "atr_pct": round(atr_pct, 3),
        "vol_ratio": round(vol_ratio, 2),
        "compression": round(comp_ratio, 2),
        "swept_low": swept_low,
        "swept_high": swept_high,
        "dist_sup_pct": round(float(dist_sup), 2) if dist_sup is not None else None,
        "dist_res_pct": round(float(dist_res), 2) if dist_res is not None else None,
        "dist_ema21_pct": round(float(dist_ema21), 2) if dist_ema21 is not None else None,
        "rs_1h_pct": rs_1h,
        "funding_pct": round(float(ticker.get("fundingRate") or 0.0) * 100.0, 4),
        "oi_delta_pct": round(float(oi_delta_pct), 2) if oi_delta_pct is not None else None,
        "chg_24h_pct": round(float(ticker.get("riseFallRate") or 0.0) * 100.0, 2),
        "vol_24h_m": round(float(ticker.get("amount24") or 0.0) / 1e6, 1),
        "tags": tags[:5],
    }
    return final_score, tags, compact_profile


def btc_alignment_for(decision: str, btc_htf_ema_bias: Optional[str]) -> str:
    """Classify a LONG/SHORT direction against BTC HTF ema_bias: ALIGNED | AGAINST | NEUTRAL | UNKNOWN."""
    bias = str(btc_htf_ema_bias or "").strip().upper()
    dec = str(decision or "").strip().upper()
    if not bias or dec not in {"LONG", "SHORT"}:
        return "UNKNOWN"
    if (dec == "LONG" and bias == "BULLISH_ALIGNED") or (dec == "SHORT" and bias == "BEARISH_ALIGNED"):
        return "ALIGNED"
    if (dec == "LONG" and bias == "BEARISH_ALIGNED") or (dec == "SHORT" and bias == "BULLISH_ALIGNED"):
        return "AGAINST"
    return "NEUTRAL"


HUNTER_BTC_ALIGNED_BONUS = 10.0
HUNTER_BTC_AGAINST_PENALTY = 15.0


def hunter_candidate_direction(profile: dict[str, Any]) -> Optional[str]:
    """Best-guess trade direction of a Stage-1 candidate (LONG/SHORT) from its compact profile."""
    ema_bias = str(profile.get("ema_bias") or "")
    if ema_bias == "BULLISH_ALIGNED":
        return "LONG"
    if ema_bias == "BEARISH_ALIGNED":
        return "SHORT"
    structure = str(profile.get("structure") or "")
    if structure == "HH_HL":
        return "LONG"
    if structure == "LH_LL":
        return "SHORT"
    if profile.get("swept_low") and not profile.get("swept_high"):
        return "LONG"
    if profile.get("swept_high") and not profile.get("swept_low"):
        return "SHORT"
    return None


def apply_btc_alignment_to_hunter(
    profile: dict[str, Any],
    btc_htf_ema_bias: Optional[str],
    mode: str = "SOFT",
) -> dict[str, Any]:
    """Re-rank a Stage-1 candidate by BTC HTF regime: bonus when aligned, penalty when against (0 LLM tokens)."""
    if str(mode or "").strip().upper() not in {"SOFT", "STRICT"} or not btc_htf_ema_bias:
        return profile
    direction = hunter_candidate_direction(profile)
    alignment = btc_alignment_for(direction or "", btc_htf_ema_bias) if direction else "NEUTRAL"
    score = float(profile.get("hunter_score") or 0.0)
    if alignment == "ALIGNED":
        score += HUNTER_BTC_ALIGNED_BONUS
    elif alignment == "AGAINST":
        score -= HUNTER_BTC_AGAINST_PENALTY
    profile["hunter_score"] = round(max(0.0, min(100.0, score)), 2)
    profile["btc_alignment"] = alignment
    if direction:
        profile["dir_guess"] = direction
    return profile


def fallback_route_hunter_candidates(
    candidates: list[dict[str, Any]],
    strategies: list[str],
    max_picks: int,
) -> list[dict[str, str]]:
    """Deterministic fallback router if AI triage call fails: maps each top pair to 1 best strategy."""
    if not candidates or not strategies:
        return []
    strats_upper = [s.strip().upper() for s in strategies if s.strip()]
    if not strats_upper:
        return []

    def _find_bucket(keywords: tuple[str, ...]) -> str | None:
        for s in strats_upper:
            if any(kw in s for kw in keywords):
                return s
        return None

    scalp_strat = _find_bucket(("SCALP", "MEAN_REVERSION", "SWEEP", "REVERSAL"))
    breakout_strat = _find_bucket(("BREAKOUT", "MOMENTUM", "SQUEEZE"))
    trend_strat = _find_bucket(("TREND", "PULLBACK"))
    default_strat = trend_strat or breakout_strat or scalp_strat or strats_upper[0]

    routes: list[dict[str, str]] = []
    seen: set[str] = set()
    limit = max(1, int(max_picks))
    for c in candidates:
        sym = str(c.get("symbol") or "").strip().upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        if (c.get("swept_low") or c.get("swept_high")) and scalp_strat:
            chosen = scalp_strat
            bias = "LONG" if c.get("swept_low") else "SHORT"
            reason = "Fallback: sweep terdeteksi di LTF"
        elif (
            breakout_strat
            and (
                (float(c.get("compression") or 1.0) <= 0.55 and float(c.get("vol_ratio") or 0.0) >= 1.0)
                or float(c.get("vol_ratio") or 0.0) >= 1.5
            )
        ):
            chosen = breakout_strat
            bias = "SHORT" if c.get("ema_bias") == "BEARISH_ALIGNED" else "LONG"
            reason = "Fallback: kompresi/volume breakout"
        elif c.get("ema_bias") in {"BULLISH_ALIGNED", "BEARISH_ALIGNED"} and trend_strat:
            chosen = trend_strat
            bias = "LONG" if c.get("ema_bias") == "BULLISH_ALIGNED" else "SHORT"
            reason = "Fallback: tren EMA selaras"
        else:
            chosen = default_strat
            bias = "SHORT" if c.get("ema_bias") == "BEARISH_ALIGNED" else "LONG"
            reason = f"Fallback: hunter score {c.get('hunter_score', 0)}"
        routes.append({"symbol": sym, "strategy": chosen, "bias": bias, "reason": reason})
        if len(routes) >= limit:
            break
    return routes
