"""BTC_USDT Market Mover scanner and strategy/settings advisor."""

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import AppSetting, Strategy
from ..scanner.features import filter_closed_candles, summarize_timeframe
from ..scanner.mexc_public import MexcPublicClient
from .runtime_settings import resolve_runtime_settings

log = logging.getLogger(__name__)

BTC_SYMBOL = "BTC_USDT"
LATEST_BTC_MOVER_KEY = "latest_btc_market_mover"

# Timeframe pairs per trading style: Scalp, Intraday (Harian), Swing (Beberapa Hari)
BTC_STYLE_PROFILES: dict[str, dict[str, str]] = {
    "SCALP": {
        "label": "Scalp (1–6 Jam)",
        "htf": "Min30",
        "ltf": "Min5",
    },
    "INTRADAY": {
        "label": "Intraday / Harian (4–24 Jam)",
        "htf": "Min60",
        "ltf": "Min15",
    },
    "SWING": {
        "label": "Swing (1–5 Hari)",
        "htf": "Hour4",
        "ltf": "Min60",
    },
}

BTC_SCAN_INTERVALS: list[tuple[str, int]] = [
    ("Min5", 250),
    ("Min15", 250),
    ("Min30", 250),
    ("Min60", 250),
    ("Hour4", 220),
    ("Day1", 120),
]


def _classify_volatility(atr_pct: float, interval: str) -> str:
    """Classify BTC volatility state normalized to the timeframe."""
    if interval == "Min5":
        low, elevated, extreme = 0.14, 0.55, 0.95
    elif interval == "Min15":
        low, elevated, extreme = 0.22, 0.95, 1.50
    elif interval == "Min30":
        low, elevated, extreme = 0.32, 1.25, 2.00
    elif interval == "Min60":
        low, elevated, extreme = 0.45, 1.75, 2.80
    else:
        low, elevated, extreme = 0.90, 3.20, 5.00

    if atr_pct < low:
        return "LOW"
    if atr_pct >= extreme:
        return "EXTREME"
    if atr_pct >= elevated:
        return "ELEVATED"
    return "NORMAL"


def _compact_tf(summary: dict[str, Any]) -> dict[str, Any]:
    """Extract compact technical metrics from a timeframe summary."""
    return {
        "interval": summary["interval"],
        "close": summary["close"],
        "ema_bias": summary["ema_bias"],
        "ema21_slope_pct": summary["ema21_slope_pct"],
        "ema50_slope_pct": summary["ema50_slope_pct"],
        "rsi14": summary["rsi14"],
        "dss": summary["dss"],
        "dss_signal": summary["dss_signal"],
        "atr_pct": summary["atr_pct"],
        "volume_ratio": summary["volume_ratio"],
        "compression_ratio": summary["compression_ratio"],
        "structure_bias": summary["structure_bias"],
        "nearest_support": summary["nearest_support"],
        "nearest_resistance": summary["nearest_resistance"],
        "dist_to_support_pct": summary["dist_to_support_pct"],
        "dist_to_resistance_pct": summary["dist_to_resistance_pct"],
    }


def detect_btc_intraday_reversal(
    btc_ltf: dict[str, Any] | None,
    btc_htf: dict[str, Any] | None = None,
    *,
    live_price: Optional[float] = None,
    pct_threshold: float = 1.0,
) -> dict[str, Any]:
    """Detect sharp BTC intraday reversal / impulse (UP or DOWN) from LTF (15m) + live price.

    Pure deterministic math (0 LLM tokens). Used by:
    - Background BTC Reversal Radar (Telegram + dashboard banner)
    - Invalidation checker (both Auto & AI context)
    - Validator BTC Intraday Gate (prevents new trend/pullback setups against a live BTC flip)
    """
    thr = max(0.3, min(5.0, float(pct_threshold or 1.0)))
    if not isinstance(btc_ltf, dict) or not btc_ltf:
        return {
            "direction": None,
            "move_pct": 0.0,
            "return_1h_pct": 0.0,
            "btc_price": 0.0,
            "ltf_ema_bias": "",
            "ltf_slope_pct": 0.0,
            "htf_ema_bias": "",
            "reason": "",
        }

    ltf_close = float(btc_ltf.get("close") or 0.0)
    ref_price = float(live_price) if (live_price is not None and float(live_price) > 0) else ltf_close
    return_1h_pct = float(btc_ltf.get("return_1h_pct") or 0.0)
    live_bar_pct = ((ref_price - ltf_close) / ltf_close * 100.0) if (ltf_close > 0 and ref_price > 0) else 0.0
    eff_move_pct = live_bar_pct if abs(live_bar_pct) > abs(return_1h_pct) else return_1h_pct

    ltf_ema_bias = str(btc_ltf.get("ema_bias") or "").strip().upper()
    ltf_slope = float(btc_ltf.get("ema21_slope_pct") or 0.0)
    ltf_ema50 = float(btc_ltf.get("ema50") or 0.0)
    ltf_vol_ratio = float(btc_ltf.get("volume_ratio") or 0.0)
    htf_ema_bias = str((btc_htf or {}).get("ema_bias") or "").strip().upper()

    direction: Optional[str] = None
    trigger_type: Optional[str] = None
    reasons: list[str] = []

    if eff_move_pct >= thr:
        direction = "UP"
        trigger_type = "IMPULSE"
        reasons.append(
            f"lonjakan cepat {eff_move_pct:+.2f}% (>= +{thr:g}%, 1H {return_1h_pct:+.2f}%, vol {ltf_vol_ratio:.2f}x)"
        )
    elif (
        ltf_ema_bias == "BULLISH_ALIGNED"
        and ltf_slope >= 0.08
        and (ltf_ema50 <= 0 or ref_price > ltf_ema50)
        and (eff_move_pct >= thr * 0.5 or ltf_vol_ratio >= 1.3)
    ):
        direction = "UP"
        trigger_type = "STRUCTURE"
        sub_trig = (
            f"gerak {eff_move_pct:+.2f}% >= +{thr * 0.5:.2f}%"
            if eff_move_pct >= thr * 0.5
            else f"vol {ltf_vol_ratio:.2f}x >= 1.3x"
        )
        reasons.append(
            f"struktur 15m BULLISH_ALIGNED (slope {ltf_slope:+.2f}%, {sub_trig}, 1H {return_1h_pct:+.2f}%)"
        )
    elif eff_move_pct <= -thr:
        direction = "DOWN"
        trigger_type = "IMPULSE"
        reasons.append(
            f"penurunan cepat {eff_move_pct:+.2f}% (<= -{thr:g}%, 1H {return_1h_pct:+.2f}%, vol {ltf_vol_ratio:.2f}x)"
        )
    elif (
        ltf_ema_bias == "BEARISH_ALIGNED"
        and ltf_slope <= -0.08
        and (ltf_ema50 <= 0 or ref_price < ltf_ema50)
        and (eff_move_pct <= -thr * 0.5 or ltf_vol_ratio >= 1.3)
    ):
        direction = "DOWN"
        trigger_type = "STRUCTURE"
        sub_trig = (
            f"gerak {eff_move_pct:+.2f}% <= -{thr * 0.5:.2f}%"
            if eff_move_pct <= -thr * 0.5
            else f"vol {ltf_vol_ratio:.2f}x >= 1.3x"
        )
        reasons.append(
            f"struktur 15m BEARISH_ALIGNED (slope {ltf_slope:+.2f}%, {sub_trig}, 1H {return_1h_pct:+.2f}%)"
        )

    return {
        "direction": direction,
        "trigger_type": trigger_type,
        "pct_threshold": round(thr, 2),
        "move_pct": round(eff_move_pct, 2),
        "return_1h_pct": round(return_1h_pct, 2),
        "live_bar_pct": round(live_bar_pct, 2),
        "btc_price": round(ref_price, 2),
        "ltf_ema_bias": ltf_ema_bias,
        "ltf_slope_pct": round(ltf_slope, 3),
        "ltf_ema50": round(ltf_ema50, 2),
        "ltf_vol_ratio": round(ltf_vol_ratio, 2),
        "htf_ema_bias": htf_ema_bias,
        "reason": "; ".join(reasons),
    }


def _evaluate_style(
    style_key: str,
    label: str,
    htf_sum: dict[str, Any] | None,
    ltf_sum: dict[str, Any] | None,
) -> dict[str, Any]:
    """Determine regime, bias, volatility, and Indonesian summary for one trading style."""
    primary = htf_sum or ltf_sum
    exec_tf = ltf_sum or htf_sum
    if not primary or not exec_tf:
        return {
            "style": style_key,
            "label": label,
            "available": False,
            "regime": "UNKNOWN",
            "bias": "NEUTRAL",
            "volatility_state": "NORMAL",
            "htf": None,
            "ltf": None,
            "summary": "Data candle BTC_USDT belum mencukupi untuk timeframe ini.",
        }

    vol_state = _classify_volatility(float(exec_tf["atr_pct"]), exec_tf["interval"])
    htf_ema = primary["ema_bias"]
    htf_struct = primary["structure_bias"]
    htf_slope = float(primary["ema21_slope_pct"])
    ltf_ema = exec_tf["ema_bias"]
    ltf_slope = float(exec_tf["ema21_slope_pct"])
    ltf_rsi = float(exec_tf["rsi14"])
    comp = float(exec_tf["compression_ratio"])

    bull_score = 0
    bear_score = 0
    if htf_ema == "BULLISH_ALIGNED":
        bull_score += 2
    elif htf_ema == "BEARISH_ALIGNED":
        bear_score += 2
    if htf_struct in {"HH_HL", "BULLISH"}:
        bull_score += 1
    elif htf_struct in {"LH_LL", "BEARISH"}:
        bear_score += 1
    if htf_slope > 0.08:
        bull_score += 1
    elif htf_slope < -0.08:
        bear_score += 1
    if ltf_ema == "BULLISH_ALIGNED" or ltf_slope > 0.06:
        bull_score += 1
    elif ltf_ema == "BEARISH_ALIGNED" or ltf_slope < -0.06:
        bear_score += 1

    if vol_state == "EXTREME":
        regime = "HIGH_VOLATILITY"
        bias = "BULLISH" if bull_score > bear_score + 1 else ("BEARISH" if bear_score > bull_score + 1 else "NEUTRAL")
    elif htf_ema == "FLAT_RANGING" or (abs(htf_slope) < 0.05 and abs(ltf_slope) < 0.05):
        regime = "RANGING"
        bias = "NEUTRAL"
    elif bull_score >= 3 and bull_score > bear_score + 1:
        regime = "TRENDING_UP"
        bias = "BULLISH"
    elif bear_score >= 3 and bear_score > bull_score + 1:
        regime = "TRENDING_DOWN"
        bias = "BEARISH"
    else:
        regime = "MIXED"
        bias = "BULLISH" if bull_score > bear_score else ("BEARISH" if bear_score > bull_score else "NEUTRAL")

    if regime == "TRENDING_UP":
        summary = (
            f"BTC tren naik pada {primary['interval']}/{exec_tf['interval']} "
            f"(EMA {htf_ema}, RSI {ltf_rsi:.1f}). Fokus setup searah tren / pullback LONG."
        )
    elif regime == "TRENDING_DOWN":
        summary = (
            f"BTC tren turun pada {primary['interval']}/{exec_tf['interval']} "
            f"(EMA {htf_ema}, RSI {ltf_rsi:.1f}). Waspadai LONG altcoin; utamakan pullback SHORT."
        )
    elif regime == "HIGH_VOLATILITY":
        summary = (
            f"Volatilitas BTC ekstrem (ATR {exec_tf['atr_pct']:.2f}% di {exec_tf['interval']}). "
            "Risiko sweep/whipsaw tinggi — perketat filter & hindari entry agresif."
        )
    elif regime == "RANGING":
        squeeze_note = " Ada kompresi range (potensi breakout)." if comp <= 0.48 else ""
        summary = (
            f"BTC bergerak sideways/ranging (slope {htf_slope:+.2f}%, RSI {ltf_rsi:.1f})."
            f"{squeeze_note} Harga cenderung bolak-balik di antara S/R; breakout baru valid setelah keluar range."
        )
    else:
        summary = (
            f"Struktur BTC transisi/mixed ({htf_ema} vs {ltf_ema}, RSI {ltf_rsi:.1f}). "
            "Pilih setup dengan konfirmasi volume & R:R ketat."
        )

    return {
        "style": style_key,
        "label": label,
        "available": True,
        "regime": regime,
        "bias": bias,
        "volatility_state": vol_state,
        "htf": _compact_tf(primary),
        "ltf": _compact_tf(exec_tf),
        "summary": summary,
    }


def analyze_btc_market_mover(
    candles_by_iv: dict[str, list[dict[str, Any]]],
    ticker: dict[str, Any] | None = None,
    now_ts: int | None = None,
) -> dict[str, Any]:
    """Build deterministic multi-timeframe BTC_USDT Market Mover analysis."""
    tf_summaries: dict[str, dict[str, Any]] = {}
    for iv, candles in candles_by_iv.items():
        if not candles:
            continue
        closed, _ = filter_closed_candles(candles, iv, now_ts=now_ts)
        if len(closed) >= 35:
            tf_summaries[iv] = summarize_timeframe(candles, iv, now_ts=now_ts)

    styles: dict[str, dict[str, Any]] = {}
    for style_key, meta in BTC_STYLE_PROFILES.items():
        styles[style_key] = _evaluate_style(
            style_key=style_key,
            label=meta["label"],
            htf_sum=tf_summaries.get(meta["htf"]),
            ltf_sum=tf_summaries.get(meta["ltf"]),
        )

    intraday = styles.get("INTRADAY") or {}
    swing = styles.get("SWING") or {}
    scalp = styles.get("SCALP") or {}

    # Primary market-mover regime anchors on Intraday (Min60/Min15), falling back to Scalp or Swing
    anchor = (
        intraday
        if intraday.get("available")
        else (scalp if scalp.get("available") else swing)
    )
    overall_regime = anchor.get("regime", "UNKNOWN")
    overall_bias = anchor.get("bias", "NEUTRAL")
    volatility_state = anchor.get("volatility_state", "NORMAL")

    # If Swing & Intraday agree on direction while anchor was MIXED, elevate clarity
    if overall_regime == "MIXED" and swing.get("available") and swing.get("regime") in {"TRENDING_UP", "TRENDING_DOWN"}:
        overall_bias = swing.get("bias", overall_bias)

    t = ticker or {}
    last_price = float(t.get("lastPrice") or 0.0)
    if last_price <= 0:
        for iv in ("Min5", "Min15", "Min30", "Min60", "Hour4", "Day1"):
            if iv in tf_summaries:
                last_price = float(tf_summaries[iv]["close"])
                break

    change_24h_pct = round(float(t.get("riseFallRate") or 0.0) * 100.0, 2)
    quote_vol_24h = round(float(t.get("amount24") or 0.0), 2)
    funding_rate = float(t.get("fundingRate") or 0.0)
    funding_rate_pct = round(funding_rate * 100.0, 4)

    macro_day = _compact_tf(tf_summaries["Day1"]) if "Day1" in tf_summaries else None

    return {
        "symbol": BTC_SYMBOL,
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "last_price": round(last_price, 2) if last_price > 100 else round(last_price, 6),
        "change_24h_pct": change_24h_pct,
        "quote_volume_24h": quote_vol_24h,
        "funding_rate_pct": funding_rate_pct,
        "funding_extreme": abs(funding_rate) >= 0.0005,
        "overall_regime": overall_regime,
        "overall_bias": overall_bias,
        "volatility_state": volatility_state,
        "styles": styles,
        "macro_day1": macro_day,
    }


def _classify_strategy_bucket(strat_name: str, trade_style: str | None) -> str:
    """Map strategy name or trade_style to SCALP, TREND, or BREAKOUT bucket."""
    name_up = (strat_name or "").strip().upper()
    style_up = (trade_style or "").strip().upper()
    if "MEAN_REVERSION" in name_up or "SCALP" in name_up or style_up == "SCALP":
        return "SCALP"
    if "BREAKOUT" in name_up:
        return "BREAKOUT"
    if "TREND" in name_up or "PULLBACK" in name_up:
        return "TREND"
    if "SWING" in style_up:
        return "TREND"
    return "TREND"


def _btc_regime_headline(regime: str, vol_state: str, funding_extreme: bool, comp_ratio: float) -> str:
    """Factual BTC condition sentence (no strategy recommendation; strategy choice is the router's job)."""
    if regime in {"TRENDING_UP", "TRENDING_DOWN"}:
        side = "naik" if regime == "TRENDING_UP" else "turun"
        text = f"BTC trending {side} ({regime}) — altcoin cenderung ikut arah BTC."
    elif regime == "RANGING":
        text = "BTC ranging / sideways" + (" dengan range menyempit (potensi squeeze breakout)." if comp_ratio <= 0.48 else ".")
    elif regime == "HIGH_VOLATILITY":
        text = "BTC sangat volatil — risiko spike & stop hunt tinggi."
    else:
        text = "BTC transisi / mixed antar timeframe — arah belum jelas."
    extras = []
    if vol_state in {"ELEVATED", "EXTREME"}:
        extras.append(f"volatilitas {vol_state}")
    if funding_extreme:
        extras.append("funding ekstrem")
    if extras:
        text += f" Waspada: {', '.join(extras)}."
    return text


def build_btc_context_summary(btc_analysis: dict[str, Any]) -> dict[str, Any]:
    """Compact, fact-only BTC Market Mover summary for scan snapshots and AI triage context."""
    ltf_intraday = ((btc_analysis.get("styles") or {}).get("INTRADAY") or {}).get("ltf") or {}
    comp_ratio = float(ltf_intraday.get("compression_ratio") or 0.6)
    return {
        "last_price": btc_analysis.get("last_price"),
        "change_24h_pct": btc_analysis.get("change_24h_pct"),
        "overall_regime": btc_analysis.get("overall_regime"),
        "overall_bias": btc_analysis.get("overall_bias"),
        "volatility_state": btc_analysis.get("volatility_state"),
        "headline": _btc_regime_headline(
            str(btc_analysis.get("overall_regime") or "UNKNOWN"),
            str(btc_analysis.get("volatility_state") or "NORMAL"),
            bool(btc_analysis.get("funding_extreme", False)),
            comp_ratio,
        ),
    }


def _router_fit(bucket: str, regime: str, comp_ratio: float, vol_ratio: float) -> tuple[str, str]:
    """Estimate how often the router will find this strategy bucket in the current BTC regime (info only)."""
    trending = regime in {"TRENDING_UP", "TRENDING_DOWN"}
    squeeze = comp_ratio <= 0.62 or vol_ratio >= 1.2
    if bucket == "TREND":
        if trending:
            return "COCOK", "Tren BTC jelas: pullback searah BTC paling sering muncul."
        if regime == "RANGING":
            return "JARANG", "BTC sideways: hanya pair dengan tren independen kuat yang lolos."
        return "SELEKTIF", "Arah BTC belum jelas: hanya struktur tren paling bersih yang lolos."
    if bucket == "BREAKOUT":
        if squeeze or (regime == "RANGING" and comp_ratio <= 0.48):
            return "COCOK", "Ada kompresi/volume: peluang breakout-retest meningkat."
        return "SELEKTIF", "Belum ada kompresi berarti: breakout hanya muncul di pair dengan volume spike."
    if regime == "RANGING":
        return "SELEKTIF", "Pola range/sweep, tapi replay lama menunjukkan hasil buruk."
    return "JARANG", "Melawan arus BTC: ditolak Filter Searah BTC."


def build_btc_strategy_advisor(
    btc_analysis: dict[str, Any],
    runtime_settings: dict[str, Any],
    db_strategies: list[Strategy] | None = None,
) -> dict[str, Any]:
    """Read-only BTC outlook for the Router AI.

    Tidak lagi menyarankan/menimpa settingan scan: pemilihan strategi per pair dilakukan Router AI
    (konteks BTC live + Filter Searah BTC di validator). Advisor hanya menjelaskan strategi mana yang
    kemungkinan sering/jarang dipilih router pada kondisi BTC saat ini.
    """
    regime = str(btc_analysis.get("overall_regime") or "UNKNOWN")
    vol_state = str(btc_analysis.get("volatility_state") or "NORMAL")
    ltf_intraday = ((btc_analysis.get("styles") or {}).get("INTRADAY") or {}).get("ltf") or {}
    comp_ratio = float(ltf_intraday.get("compression_ratio") or 0.6)
    vol_ratio = float(ltf_intraday.get("volume_ratio") or 1.0)
    headline = _btc_regime_headline(regime, vol_state, bool(btc_analysis.get("funding_extreme", False)), comp_ratio)

    active_list = [str(s).strip().upper() for s in (runtime_settings.get("active_strategies") or []) if str(s).strip()]
    mode = str(runtime_settings.get("pair_selection_mode") or "AI_AUTOPILOT").upper()
    manual_routing = bool(runtime_settings.get("manual_ai_routing", True))
    uses_router = mode != "CUSTOM" or manual_routing
    if mode == "CUSTOM":
        mode_label = f"Pair Manual ({len(runtime_settings.get('selected_pairs') or [])} pair, Routing AI {'ON' if manual_routing else 'OFF'})"
    else:
        mode_label = "AI Hunter + Autopilot" + (" + Event Radar" if runtime_settings.get("autopilot_event_radar_enabled") else "")

    strategies: list[dict[str, Any]] = []
    router_names: list[str] = []
    for row in db_strategies or []:
        s_name = row.name.strip().upper()
        active = s_name in active_list
        router_flag = getattr(row, "router_enabled", None)
        router_enabled = True if router_flag is None else bool(router_flag)
        bucket = _classify_strategy_bucket(s_name, row.trade_style)
        if not active:
            fit, note = "NONAKTIF", "Tidak dicentang di Active Strategies."
        elif not router_enabled:
            fit, note = "NON_ROUTER", "Tidak dipilih Router AI; hanya jalan di Pair Manual tanpa routing."
        else:
            fit, note = _router_fit(bucket, regime, comp_ratio, vol_ratio)
            router_names.append(s_name)
        strategies.append(
            {
                "name": s_name,
                "display_name": row.display_name,
                "trade_style": row.trade_style or bucket,
                "active": active,
                "router_enabled": router_enabled,
                "fit": fit,
                "note": note,
            }
        )

    if uses_router:
        good = [s["name"] for s in strategies if s["fit"] == "COCOK"]
        if good:
            outlook = f"Router AI kemungkinan paling sering memilih: {', '.join(good)}."
        elif router_names:
            outlook = "Kondisi BTC kurang ideal untuk strategi router: wajar jika banyak pair di-skip dan setup sedikit."
        else:
            outlook = "Tidak ada strategi aktif yang boleh dipilih Router AI; router memakai semua strategi aktif."
        conclusion = (
            f"Mode {mode_label}. Strategi untuk Router AI: {', '.join(router_names) or '-'}. "
            "Strategi dipilih otomatis per pair sesuai konteks BTC live; setup melawan BTC HTF ditolak validator. "
            + outlook
        )
    else:
        conclusion = (
            f"Mode {mode_label}: semua strategi aktif ({', '.join(active_list) or '-'}) dijalankan di setiap pair "
            "tanpa routing. Gunakan untuk riset; kondisi BTC tetap disaring Filter Searah BTC di validator."
        )

    return {
        "headline": headline,
        "uses_router": uses_router,
        "mode_label": mode_label,
        "conclusion": conclusion,
        "router_strategies": router_names,
        "strategies": strategies,
    }


def save_latest_btc_market_mover(db: Session, report: dict[str, Any]) -> None:
    """Persist latest BTC Market Mover scan JSON in app_settings."""
    raw = json.dumps(report, ensure_ascii=False)
    row = db.query(AppSetting).filter(AppSetting.key == LATEST_BTC_MOVER_KEY).first()
    if row:
        row.value = raw
    else:
        db.add(
            AppSetting(
                key=LATEST_BTC_MOVER_KEY,
                value=raw,
                description="Hasil scan BTC_USDT Market Mover & outlook Router AI terbaru",
            )
        )
    db.commit()


def load_latest_btc_market_mover(db: Session) -> Optional[dict[str, Any]]:
    """Load latest persisted BTC Market Mover report and refresh the router outlook against current settings."""
    row = db.query(AppSetting).filter(AppSetting.key == LATEST_BTC_MOVER_KEY).first()
    if not row or not row.value:
        return None
    try:
        report = json.loads(row.value)
    except (ValueError, TypeError):
        return None
    if not isinstance(report, dict) or "btc" not in report:
        return None

    rt_cfg = resolve_runtime_settings(db)
    db_strats = db.query(Strategy).order_by(Strategy.id.asc()).all()
    report["advisor"] = build_btc_strategy_advisor(report["btc"], rt_cfg, db_strats)
    return report


async def scan_btc_market_mover(
    db: Session,
    rt_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fetch live BTC_USDT multi-timeframe data from MEXC and produce Market Mover + Router outlook report."""
    cfg = rt_cfg or resolve_runtime_settings(db)
    async with MexcPublicClient(
        base_url=cfg["mexc_base_url"],
        proxy_url=cfg["mexc_proxy_url"],
        max_concurrency=cfg["mexc_max_concurrency"],
    ) as mexc:
        tickers_task = mexc.get_all_tickers()
        kline_tasks = [mexc.get_kline(BTC_SYMBOL, interval=iv, limit=lim) for iv, lim in BTC_SCAN_INTERVALS]
        results = await asyncio.gather(tickers_task, *kline_tasks)

    tickers = results[0] if isinstance(results[0], dict) else {}
    btc_ticker = tickers.get(BTC_SYMBOL)
    candles_by_iv = {iv: candles for (iv, _), candles in zip(BTC_SCAN_INTERVALS, results[1:])}

    btc_analysis = analyze_btc_market_mover(candles_by_iv, ticker=btc_ticker)
    db_strats = db.query(Strategy).order_by(Strategy.id.asc()).all()
    advisor = build_btc_strategy_advisor(btc_analysis, cfg, db_strats)

    report = {
        "btc": btc_analysis,
        "advisor": advisor,
    }
    save_latest_btc_market_mover(db, report)
    return report
