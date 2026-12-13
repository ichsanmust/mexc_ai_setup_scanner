"""Deterministic Risk & Math Guard validating AI trading setups."""

from datetime import timedelta
import math
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..config import STRATEGY_MIN_RR, settings
from ..models import Strategy, TradeSetup, utcnow
from ..schemas import AISetupDecision
from ..scanner.features import btc_alignment_for
from .btc_regime import is_regime_fresh, regime_gate
from .market_mover import detect_btc_intraday_reversal
from .runtime_settings import resolve_runtime_settings


_PLACEHOLDER_INVALIDATIONS = {
    "",
    "null",
    "none",
    "none.",
    "n/a",
    "n/a.",
    "na",
    "nil",
    "-",
    "tidak ada",
    "tidak ada.",
    "undefined",
}


def _build_fallback_invalidation(decision: str, stop_loss: float, ltf_interval: str = "") -> str:
    """Build a concrete invalidation condition when the LLM outputs a blank/null placeholder."""
    tf_str = f" {ltf_interval}" if ltf_interval else ""
    sl_str = f"{stop_loss:.8f}".rstrip("0").rstrip(".")
    if decision == "LONG":
        return (
            f"Setup batal jika candle{tf_str} close menembus di bawah Stop Loss ({sl_str}) "
            f"atau struktur bullish patah sebelum entry tersentuh."
        )
    return (
        f"Setup batal jika candle{tf_str} close menembus di atas Stop Loss ({sl_str}) "
        f"atau struktur bearish patah sebelum entry tersentuh."
    )


def _clear_execution_levels(decision: AISetupDecision) -> AISetupDecision:
    """Return copy of decision normalized to NO_TRADE with null price levels."""
    return decision.model_copy(
        update={
            "decision": "NO_TRADE",
            "entry_type": "NONE",
            "entry_price": None,
            "stop_loss": None,
            "take_profit": None,
            "risk_reward_ratio": None,
        }
    )


def _auto_pad_sl_around_sr(
    decision: str,
    entry: float,
    sl: float,
    atr14: float,
    snap_ltf: dict,
    snap_htf: dict,
    buffer_atr: float,
) -> tuple[float, bool, float]:
    """Conditionally nudge SL past nearby S/R or swing wicks when SL sits in the wick-hunt zone.

    If SL already has >= buffer_atr * atr14 clearance beyond all nearby structural levels,
    it is left completely untouched. Returns (adjusted_sl, was_padded, anchor_level).
    """
    if buffer_atr <= 0 or atr14 <= 0:
        return sl, False, 0.0

    buf = buffer_atr * atr14
    look_beyond = 0.5 * atr14
    max_nudge = max(0.8, buffer_atr * 1.5) * atr14

    recent_candles = snap_ltf.get("recent_candles") or []
    recent_tail = recent_candles[-3:] if isinstance(recent_candles, list) else []

    raw_levels: list[object] = []
    if decision == "SHORT":
        raw_levels.extend([
            snap_ltf.get("nearest_resistance"),
            snap_ltf.get("recent_swing_high"),
            snap_ltf.get("prior_swing_high"),
            snap_ltf.get("pdh"),
            snap_htf.get("nearest_resistance"),
        ])
        for c in recent_tail:
            if isinstance(c, dict):
                raw_levels.append(c.get("high"))

        threatened: list[float] = []
        for raw in raw_levels:
            if raw is None:
                continue
            try:
                lvl = float(raw)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(lvl) or lvl <= entry:
                continue
            # SL sits inside or too close above this resistance/high (vulnerable to wick sweep)
            if sl < lvl + buf and lvl <= sl + look_beyond:
                threatened.append(lvl)

        if not threatened:
            return sl, False, 0.0

        anchor = max(threatened)
        target_sl = min(anchor + buf, sl + max_nudge)
        # Keep within validator's 5.0x ATR upper bound
        target_sl = min(target_sl, entry + 4.95 * atr14)
        target_sl = round(target_sl, 8)
        if target_sl > sl:
            return target_sl, True, anchor
        return sl, False, 0.0

    if decision == "LONG":
        raw_levels.extend([
            snap_ltf.get("nearest_support"),
            snap_ltf.get("recent_swing_low"),
            snap_ltf.get("prior_swing_low"),
            snap_ltf.get("pdl"),
            snap_htf.get("nearest_support"),
        ])
        for c in recent_tail:
            if isinstance(c, dict):
                raw_levels.append(c.get("low"))

        threatened = []
        for raw in raw_levels:
            if raw is None:
                continue
            try:
                lvl = float(raw)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(lvl) or lvl <= 0 or lvl >= entry:
                continue
            # SL sits inside or too close below this support/low (vulnerable to wick sweep)
            if sl > lvl - buf and lvl >= sl - look_beyond:
                threatened.append(lvl)

        if not threatened:
            return sl, False, 0.0

        anchor = min(threatened)
        target_sl = max(1e-8, anchor - buf, sl - max_nudge)
        # Keep within validator's 5.0x ATR upper bound
        target_sl = max(target_sl, max(1e-8, entry - 4.95 * atr14))
        target_sl = round(target_sl, 8)
        if target_sl < sl:
            return target_sl, True, anchor
        return sl, False, 0.0

    return sl, False, 0.0


# Setup statuses that block a new setup on the same symbol (duplicate / conflict guard).
# Strategi breakout: dikecualikan dari filter DSS F2 (diganti guard RSI exhaustion).
BREAKOUT_STRATEGIES = {"BREAKOUT_MOMENTUM", "INTRADAY_BREAKOUT_RETEST"}
ACTIVE_SETUP_STATUSES: tuple[str, ...] = ("OPEN", "ENTRY_HIT", "MANUAL_TAKEN", "EXTENDED")


def legacy_btc_f4_check(strat_key: str, decision: str, snap_btc: Optional[dict]) -> tuple[bool, str]:
    """F4: strategi scalp dilarang melawan BTC bila HTF & LTF BTC sama-sama aligned berlawanan."""
    if strat_key not in {"SCALP_LIQUIDITY_SWEEP_REVERSAL", "MEAN_REVERSION_SCALP"} or not isinstance(snap_btc, dict):
        return True, ""
    btc_htf_bias = str((snap_btc.get("htf") or {}).get("ema_bias") or "").strip().upper()
    btc_ltf_bias = str((snap_btc.get("ltf") or {}).get("ema_bias") or "").strip().upper()
    if decision == "LONG" and btc_htf_bias == "BEARISH_ALIGNED" and btc_ltf_bias == "BEARISH_ALIGNED":
        return False, f"Hard filter BTC: {strat_key} melarang LONG saat BTC HTF & LTF BEARISH_ALIGNED"
    if decision == "SHORT" and btc_htf_bias == "BULLISH_ALIGNED" and btc_ltf_bias == "BULLISH_ALIGNED":
        return False, f"Hard filter BTC: {strat_key} melarang SHORT saat BTC HTF & LTF BULLISH_ALIGNED"
    return True, ""


def legacy_btc_f6_check(
    decision: str,
    symbol: Optional[str],
    confidence: int,
    snap_btc: Optional[dict],
    align_mode: str,
    neutral_min_conf: int,
) -> tuple[bool, str]:
    """F6: Filter Searah BTC (HTF ema_bias) dengan mode SOFT/STRICT/OFF."""
    btc_htf_bias_now = (snap_btc.get("htf") or {}).get("ema_bias") if isinstance(snap_btc, dict) else None
    if align_mode not in {"SOFT", "STRICT"} or not btc_htf_bias_now or (symbol or "").strip().upper() == "BTC_USDT":
        return True, ""
    alignment = btc_alignment_for(decision, btc_htf_bias_now)
    if alignment == "AGAINST":
        return False, f"BTC Alignment Gate ({align_mode}): {decision} melawan BTC HTF {btc_htf_bias_now}"
    if alignment == "NEUTRAL":
        if align_mode == "STRICT":
            return False, f"BTC Alignment Gate (STRICT): BTC HTF {btc_htf_bias_now} belum searah {decision}"
        if confidence < neutral_min_conf:
            return (
                False,
                f"BTC Alignment Gate (SOFT): BTC HTF {btc_htf_bias_now} netral, confidence {confidence} < {neutral_min_conf}",
            )
    return True, ""


def validate_and_guard_setup(
    ai_decision: AISetupDecision,
    db: Optional[Session] = None,
    min_confidence: Optional[int] = None,
    snapshot: Optional[dict] = None,
    risk_profile: Optional[str] = None,
    min_rr_override: Optional[float] = None,
    sl_sr_buffer_atr_override: Optional[float] = None,
    runtime_cfg: Optional[dict] = None,
    btc_regime: Optional[dict] = None,
) -> tuple[bool, AISetupDecision, str]:
    """Validate confidence, price geometry, ATR/direction bounds, R:R ratio, and OPEN conflicts.

    `runtime_cfg` (an already-resolved runtime settings dict) lets callers run the stateless checks and
    normalization with live settings but without a DB session (no OPEN-conflict / cooldown / concurrency checks).
    """
    if runtime_cfg is not None:
        rt_cfg = runtime_cfg
    else:
        rt_cfg = resolve_runtime_settings(db) if db is not None else None
    eff_risk_profile = (
        (risk_profile or (rt_cfg["risk_profile"] if rt_cfg is not None else settings.risk_profile))
        .strip()
        .upper()
    )
    if eff_risk_profile not in {"CONSERVATIVE", "MODERATE", "AGGRESSIVE"}:
        eff_risk_profile = "CONSERVATIVE"

    if min_confidence is not None:
        conf_threshold = min_confidence
    elif rt_cfg is not None:
        conf_threshold = rt_cfg["min_confidence"]
    else:
        conf_threshold = settings.min_confidence

    if ai_decision.decision == "NO_TRADE":
        return False, _clear_execution_levels(ai_decision), "AI returned NO_TRADE"

    if ai_decision.confidence < conf_threshold:
        return (
            False,
            _clear_execution_levels(ai_decision),
            f"Confidence {ai_decision.confidence} < threshold {conf_threshold}",
        )

    entry = ai_decision.entry_price
    sl = ai_decision.stop_loss
    tp = ai_decision.take_profit

    if entry is None or sl is None or tp is None:
        return False, _clear_execution_levels(ai_decision), "Missing entry_price, stop_loss, or take_profit"

    if not (math.isfinite(entry) and math.isfinite(sl) and math.isfinite(tp)):
        return False, _clear_execution_levels(ai_decision), "Non-finite price level"

    if entry <= 0 or sl <= 0 or tp <= 0:
        return False, _clear_execution_levels(ai_decision), "Price levels must be strictly positive"

    # Snapshot-aware ATR & live price sanity checks
    snap_htf = (snapshot or {}).get("htf_1h") or {}
    snap_ltf = (snapshot or {}).get("ltf_15m") or {}
    snap_ticker = (snapshot or {}).get("market_ticker") or {}
    snap_btc = ((snapshot or {}).get("market_context") or {}).get("btc") or {}
    live_price = float(snap_ticker.get("last_price") or snap_ltf.get("close") or 0.0)
    atr14 = float(snap_ltf.get("atr14") or 0.0)
    strat_key = ai_decision.strategy_used.strip().upper()

    # Deterministic enforcement of strategy prompt hard filters (F1-F4) when snapshot data is present
    if snapshot is not None:
        htf_ema_bias = str(snap_htf.get("ema_bias") or "").strip().upper()

        # F1: HTF MIXED requires confidence > 85 (except AGGRESSIVE risk profile which explicitly allows HTF MIXED)
        if eff_risk_profile != "AGGRESSIVE" and htf_ema_bias == "MIXED" and ai_decision.confidence <= 85:
            return (
                False,
                _clear_execution_levels(ai_decision),
                f"Hard filter F1: HTF ema_bias MIXED membutuhkan confidence > 85 (aktual {ai_decision.confidence})",
            )

        # F2: LTF DSS directional filter (LONG banned when dss > 70, SHORT banned when dss < 30).
        # Breakout strategies are exempt: a real breakout naturally prints DSS > 70 (LONG) / < 30 (SHORT),
        # so they get an RSI exhaustion guard instead (LONG rsi14 > 82 / SHORT rsi14 < 18 is rejected).
        ltf_dss_raw = snap_ltf.get("dss")
        if strat_key in BREAKOUT_STRATEGIES:
            ltf_rsi_raw = snap_ltf.get("rsi14")
            if ltf_rsi_raw is not None:
                ltf_rsi = float(ltf_rsi_raw)
                if ai_decision.decision == "LONG" and ltf_rsi > 82.0:
                    return (
                        False,
                        _clear_execution_levels(ai_decision),
                        f"Hard filter F2 (breakout): LONG dilarang saat LTF RSI ({ltf_rsi:.2f}) > 82 (exhaustion)",
                    )
                if ai_decision.decision == "SHORT" and ltf_rsi < 18.0:
                    return (
                        False,
                        _clear_execution_levels(ai_decision),
                        f"Hard filter F2 (breakout): SHORT dilarang saat LTF RSI ({ltf_rsi:.2f}) < 18 (exhaustion)",
                    )
        elif ltf_dss_raw is not None:
            ltf_dss = float(ltf_dss_raw)
            if ai_decision.decision == "LONG" and ltf_dss > 70.0:
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    f"Hard filter F2: LONG dilarang saat LTF DSS ({ltf_dss:.2f}) > 70",
                )
            if ai_decision.decision == "SHORT" and ltf_dss < 30.0:
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    f"Hard filter F2: SHORT dilarang saat LTF DSS ({ltf_dss:.2f}) < 30",
                )

        # F3: SCALP_LIQUIDITY_SWEEP_REVERSAL strictly forbids counter-trend HTF
        if strat_key == "SCALP_LIQUIDITY_SWEEP_REVERSAL":
            if ai_decision.decision == "LONG" and htf_ema_bias == "BEARISH_ALIGNED":
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    "Hard filter F3: SCALP_LIQUIDITY_SWEEP_REVERSAL melarang LONG melawan HTF BEARISH_ALIGNED",
                )
            if ai_decision.decision == "SHORT" and htf_ema_bias == "BULLISH_ALIGNED":
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    "Hard filter F3: SCALP_LIQUIDITY_SWEEP_REVERSAL melarang SHORT melawan HTF BULLISH_ALIGNED",
                )

        # F4 / BTC context filter for scalp strategies (SCALP_LIQUIDITY_SWEEP_REVERSAL & MEAN_REVERSION_SCALP).
        # Bila `btc_filter_source` = REGIME dan snapshot regime segar, F4 & F6 digantikan Gerbang Regime BTC (di bawah).
        btc_source = str(
            (rt_cfg.get("btc_filter_source") if rt_cfg is not None else None) or settings.btc_filter_source
        ).strip().upper()
        use_regime_gate = btc_source == "REGIME" and is_regime_fresh(btc_regime)
        if not use_regime_gate:
            f4_ok, f4_reason = legacy_btc_f4_check(strat_key, ai_decision.decision, snap_btc)
            if not f4_ok:
                return False, _clear_execution_levels(ai_decision), f4_reason

        # F5 / BTC Intraday Reversal Gate: prevent trend/pullback/breakout altcoin setups against a live BTC flip
        btc_guard_on = bool(
            rt_cfg.get("btc_reversal_guard_enabled", settings.btc_reversal_guard_enabled)
            if rt_cfg is not None
            else settings.btc_reversal_guard_enabled
        )
        if (
            btc_guard_on
            and isinstance(snap_btc, dict)
            and snap_btc.get("ltf")
            and (ai_decision.symbol or "").strip().upper() != "BTC_USDT"
            and strat_key not in {"SWING_CONTRARIAN_SQUEEZE", "SCALP_LIQUIDITY_SWEEP_REVERSAL", "MEAN_REVERSION_SCALP"}
        ):
            # Gate memakai ambang tersendiri (default 1.0%): replay 4-12 Des 2026, setup searah BTC HTF yang dibuat
            # saat BTC baru berbalik melawan (ambang 1.0%) PF 0.29-0.62 vs PF 2.31 sisanya.
            btc_thr = float(
                rt_cfg.get("btc_reversal_gate_pct_threshold", settings.btc_reversal_gate_pct_threshold)
                if rt_cfg is not None
                else settings.btc_reversal_gate_pct_threshold
            )
            btc_rev = detect_btc_intraday_reversal(
                snap_btc.get("ltf"),
                snap_btc.get("htf"),
                pct_threshold=btc_thr,
            )
            rev_dir = btc_rev.get("direction")
            if (ai_decision.decision == "SHORT" and rev_dir == "UP") or (
                ai_decision.decision == "LONG" and rev_dir == "DOWN"
            ):
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    f"BTC Intraday Gate: {strat_key} menahan {ai_decision.decision} saat BTC berbalik {rev_dir} ({btc_rev.get('reason')})",
                )

        # F6 / BTC Regime Alignment Gate (replay 4-12 Des 2026: searah BTC HTF PF 1.66 vs tidak searah PF 0.32)
        align_mode = str(
            (rt_cfg.get("btc_alignment_mode") if rt_cfg is not None else None) or settings.btc_alignment_mode
        ).strip().upper()
        neutral_min_conf = int(
            rt_cfg.get("btc_alignment_neutral_min_confidence", settings.btc_alignment_neutral_min_confidence)
            if rt_cfg is not None
            else settings.btc_alignment_neutral_min_confidence
        )
        if use_regime_gate:
            if (ai_decision.symbol or "").strip().upper() != "BTC_USDT":
                gate_ok, gate_reason = regime_gate(
                    strat_key,
                    ai_decision.decision,
                    ai_decision.confidence,
                    btc_regime,
                    mode=align_mode,
                    neutral_min_confidence=neutral_min_conf,
                )
                if not gate_ok:
                    return False, _clear_execution_levels(ai_decision), gate_reason
        else:
            f6_ok, f6_reason = legacy_btc_f6_check(
                ai_decision.decision,
                ai_decision.symbol,
                ai_decision.confidence,
                snap_btc,
                align_mode,
                neutral_min_conf,
            )
            if not f6_ok:
                return False, _clear_execution_levels(ai_decision), f6_reason

    # Cross-check AI checklist consistency when provided
    if ai_decision.checklist is not None:
        if not ai_decision.checklist.rr_ok:
            return (
                False,
                _clear_execution_levels(ai_decision),
                "Checklist inconsistent: rr_ok is false for trade setup",
            )
        if not ai_decision.checklist.trigger_candle_ok:
            return (
                False,
                _clear_execution_levels(ai_decision),
                "Checklist inconsistent: trigger_candle_ok is false for trade setup",
            )
        if snapshot is not None and ai_decision.checklist.volume_ok:
            vol_ratio = snap_ltf.get("volume_ratio")
            if vol_ratio is not None and float(vol_ratio) < 0.95:
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    f"Checklist inconsistent: volume_ok is true but LTF volume_ratio ({float(vol_ratio):.2f}) < 0.95",
                )

    if live_price > 0 and atr14 > 0:
        if ai_decision.entry_type == "MARKET":
            if abs(entry - live_price) > 0.75 * atr14:
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    f"MARKET entry ({entry}) too far from live price ({live_price}) relative to ATR ({atr14:.6g})",
                )
            # Re-anchor MARKET entry to actual live price
            entry = live_price
        elif ai_decision.entry_type == "LIMIT":
            if ai_decision.decision == "LONG":
                if entry > live_price + 0.25 * atr14:
                    return (
                        False,
                        _clear_execution_levels(ai_decision),
                        f"LIMIT LONG entry ({entry}) above live price ({live_price}) + 0.25x ATR",
                    )
                if live_price - entry > 3.5 * atr14:
                    return (
                        False,
                        _clear_execution_levels(ai_decision),
                        f"LIMIT LONG entry ({entry}) too far below live price ({live_price}) (> 3.5x ATR)",
                    )
            elif ai_decision.decision == "SHORT":
                if entry < live_price - 0.25 * atr14:
                    return (
                        False,
                        _clear_execution_levels(ai_decision),
                        f"LIMIT SHORT entry ({entry}) below live price ({live_price}) - 0.25x ATR",
                    )
                if entry - live_price > 3.5 * atr14:
                    return (
                        False,
                        _clear_execution_levels(ai_decision),
                        f"LIMIT SHORT entry ({entry}) too far above live price ({live_price}) (> 3.5x ATR)",
                    )

    if ai_decision.decision == "LONG":
        if not (sl < entry < tp):
            return (
                False,
                _clear_execution_levels(ai_decision),
                f"Invalid LONG geometry: expected SL({sl}) < Entry({entry}) < TP({tp})",
            )
    elif ai_decision.decision == "SHORT":
        if not (tp < entry < sl):
            return (
                False,
                _clear_execution_levels(ai_decision),
                f"Invalid SHORT geometry: expected TP({tp}) < Entry({entry}) < SL({sl})",
            )

    risk = abs(entry - sl)
    reward = abs(tp - entry)
    if risk <= 0:
        return False, _clear_execution_levels(ai_decision), "Zero risk distance between entry and stop_loss"

    # Guard against stale/late LIMIT setups where live_price is already >= 65% of the way to TP (or past TP)
    if ai_decision.entry_type in ("LIMIT", "NONE") and live_price > 0 and reward > 0:
        if ai_decision.decision == "LONG":
            tp_progress_pct = ((live_price - entry) / reward) * 100.0
        else:
            tp_progress_pct = ((entry - live_price) / reward) * 100.0
        if tp_progress_pct >= 65.0:
            if tp_progress_pct >= 100.0:
                return (
                    False,
                    _clear_execution_levels(ai_decision),
                    f"LIMIT {ai_decision.decision} already past TP: live price ({live_price}) passed TP ({tp}) ({tp_progress_pct:.1f}% to TP)",
                )
            return (
                False,
                _clear_execution_levels(ai_decision),
                f"LIMIT {ai_decision.decision} too close to TP: live price ({live_price}) already {tp_progress_pct:.1f}% toward TP ({tp}) (>= 65%)",
            )

    # Compute pre-pad R:R so good setups aren't rejected solely due to small wick-buffer padding
    if snapshot is not None:
        fee_buf = entry * 0.0004
        pre_pad_rr = round(max(0.0, reward - fee_buf) / (risk + fee_buf), 4)
    else:
        pre_pad_rr = round(reward / risk, 4)

    orig_sl = sl
    sl_padded = False
    sl_pad_anchor = 0.0
    if snapshot is not None and atr14 > 0:
        if sl_sr_buffer_atr_override is not None:
            eff_sl_sr_buf = max(0.0, min(2.0, float(sl_sr_buffer_atr_override)))
        elif rt_cfg is not None:
            eff_sl_sr_buf = float(rt_cfg.get("sl_sr_buffer_atr", settings.sl_sr_buffer_atr))
        else:
            eff_sl_sr_buf = float(settings.sl_sr_buffer_atr)

        sl, sl_padded, sl_pad_anchor = _auto_pad_sl_around_sr(
            decision=ai_decision.decision,
            entry=entry,
            sl=sl,
            atr14=atr14,
            snap_ltf=snap_ltf,
            snap_htf=snap_htf,
            buffer_atr=eff_sl_sr_buf,
        )
        if sl_padded:
            risk = abs(entry - sl)

    if atr14 > 0:
        sl_atr_mult = risk / atr14
        if sl_atr_mult < 0.35:
            return (
                False,
                _clear_execution_levels(ai_decision),
                f"SL too tight ({sl_atr_mult:.2f}x ATR < 0.35x ATR)",
            )
        if sl_atr_mult > 5.0:
            return (
                False,
                _clear_execution_levels(ai_decision),
                f"SL too wide ({sl_atr_mult:.2f}x ATR > 5.0x ATR)",
            )

    if snapshot is not None:
        # Deduct conservative 0.04% round-trip fee buffer when market snapshot is present
        fee_buf = entry * 0.0004
        actual_rr = round(max(0.0, reward - fee_buf) / (risk + fee_buf), 4)
    else:
        actual_rr = round(reward / risk, 4)

    if min_rr_override is not None:
        min_rr = float(min_rr_override)
    else:
        min_rr = STRATEGY_MIN_RR.get(strat_key, 1.5)
        if db is not None:
            strat_row = db.query(Strategy).filter(Strategy.name == strat_key).first()
            if strat_row is not None and strat_row.min_rr is not None:
                min_rr = float(strat_row.min_rr)
    if eff_risk_profile == "MODERATE":
        min_rr = max(1.3, round(min_rr - 0.2, 2))
    elif eff_risk_profile == "AGGRESSIVE":
        min_rr = max(1.2, round(min_rr - 0.3, 2))
    if rt_cfg is not None and rt_cfg.get("quiet_market_mode_active"):
        # Mode Market Sepi: R:R minimal dilonggarkan (biaya fee tetap dihitung di actual_rr).
        relax = float(rt_cfg.get("quiet_min_rr_relax") or 0.0)
        if relax > 0 and min_rr > 1.3:
            min_rr = max(1.3, round(min_rr - relax, 2))

    # Small grace margin when SL was auto-padded on a setup that already met min_rr beforehand
    eff_min_rr = max(1.2, round(min_rr - 0.2, 2)) if (sl_padded and pre_pad_rr >= min_rr) else min_rr
    if actual_rr < eff_min_rr:
        return (
            False,
            _clear_execution_levels(ai_decision),
            f"Calculated R:R {actual_rr:.2f} < minimum {eff_min_rr:.2f} for {ai_decision.strategy_used}",
        )

    # TP cap: pull far targets in to max(strategy min_rr, tp_max_rr) R. SL is never touched.
    tp_cap_setting = float(
        rt_cfg.get("tp_max_rr", settings.tp_max_rr) if rt_cfg is not None else settings.tp_max_rr
    )
    tp_capped = False
    orig_tp = tp
    if tp_cap_setting > 0:
        cap_rr = max(tp_cap_setting, float(min_rr))
        if actual_rr > cap_rr + 1e-6:
            fee_cap = entry * 0.0004 if snapshot is not None else 0.0
            new_reward = cap_rr * (risk + fee_cap) + fee_cap
            new_tp = entry + new_reward if ai_decision.decision == "LONG" else entry - new_reward
            if new_tp > 0:
                tp, reward, actual_rr, tp_capped = new_tp, new_reward, round(cap_rr, 4), True
                # Re-run stale-LIMIT guard against the nearer target
                if ai_decision.entry_type in ("LIMIT", "NONE") and live_price > 0:
                    prog = (
                        (live_price - entry) / reward
                        if ai_decision.decision == "LONG"
                        else (entry - live_price) / reward
                    ) * 100.0
                    if prog >= 65.0:
                        return (
                            False,
                            _clear_execution_levels(ai_decision),
                            (
                                f"LIMIT {ai_decision.decision} too close to capped TP: live price ({live_price}) "
                                f"already {prog:.1f}% toward TP ({tp:.8g}) (>= 65%)"
                            ),
                        )

    updates: dict = {"entry_price": entry, "stop_loss": sl, "risk_reward_ratio": actual_rr}
    notes: list[str] = []
    if tp_capped:
        updates["take_profit"] = tp
        orig_tp_str = f"{orig_tp:.8f}".rstrip("0").rstrip(".")
        new_tp_str = f"{tp:.8f}".rstrip("0").rstrip(".")
        notes.append(f" [TP cap {actual_rr:g}R: {orig_tp_str} -> {new_tp_str}]")
    if sl_padded:
        orig_str = f"{orig_sl:.8f}".rstrip("0").rstrip(".")
        new_str = f"{sl:.8f}".rstrip("0").rstrip(".")
        anchor_str = f"{sl_pad_anchor:.8f}".rstrip("0").rstrip(".")
        pad_note = f" [SL auto-pad +{eff_sl_sr_buf:g}x ATR: {orig_str} -> {new_str} di luar S/R {anchor_str}]"
        notes.insert(0, pad_note)
    if notes:
        updates["rationale"] = f"{(ai_decision.rationale or '').rstrip()}{''.join(notes)}".strip()
    if ai_decision.entry_type == "NONE":
        updates["entry_type"] = "LIMIT"
    raw_invalidation = (ai_decision.invalidation_reason or "").strip()
    if raw_invalidation.lower() in _PLACEHOLDER_INVALIDATIONS:
        ltf_iv = str(snap_ltf.get("interval") or "").strip()
        updates["invalidation_reason"] = _build_fallback_invalidation(ai_decision.decision, sl, ltf_iv)
    normalized = ai_decision.model_copy(update=updates)

    if db is not None:
        existing_open = (
            db.query(TradeSetup)
            .filter(
                TradeSetup.symbol == normalized.symbol,
                TradeSetup.decision == normalized.decision,
                TradeSetup.strategy_used == normalized.strategy_used,
                TradeSetup.status.in_(ACTIVE_SETUP_STATUSES),
            )
            .first()
        )
        if existing_open:
            return (
                False,
                _clear_execution_levels(normalized),
                (
                    f"Duplicate OPEN setup already exists (#{existing_open.id}) "
                    f"for {normalized.symbol} {normalized.decision} ({normalized.strategy_used})"
                ),
            )

        opposite_decision = "SHORT" if normalized.decision == "LONG" else "LONG"
        conflicting_open = (
            db.query(TradeSetup)
            .filter(
                TradeSetup.symbol == normalized.symbol,
                TradeSetup.decision == opposite_decision,
                TradeSetup.status.in_(ACTIVE_SETUP_STATUSES),
            )
            .first()
        )
        if conflicting_open:
            return (
                False,
                _clear_execution_levels(normalized),
                (
                    f"Conflicting active {opposite_decision} setup (#{conflicting_open.id}, "
                    f"{conflicting_open.strategy_used}) already exists for {normalized.symbol}"
                ),
            )

        # Post-SL cooldown guard per symbol (prevents repeated whipsaw/chop entries on the same pair)
        sl_cooldown_min = int(
            rt_cfg["sl_cooldown_minutes"] if rt_cfg is not None else settings.sl_cooldown_minutes
        )
        if sl_cooldown_min > 0:
            cutoff_dt = utcnow() - timedelta(minutes=sl_cooldown_min)
            recent_sl = (
                db.query(TradeSetup)
                .filter(
                    TradeSetup.symbol == normalized.symbol,
                    TradeSetup.status.in_(["HIT_SL", "CLOSED_MANUAL_CL"]),
                    or_(
                        TradeSetup.resolved_at >= cutoff_dt,
                        (TradeSetup.resolved_at.is_(None) & (TradeSetup.updated_at >= cutoff_dt)),
                    ),
                )
                .order_by(TradeSetup.id.desc())
                .first()
            )
            if recent_sl is not None:
                return (
                    False,
                    _clear_execution_levels(normalized),
                    (
                        f"SL cooldown active ({sl_cooldown_min}m): {normalized.symbol} baru kena "
                        f"{recent_sl.status} (#{recent_sl.id})"
                    ),
                )

        # Directional exposure / correlation guard (cap distinct active symbols in the same direction)
        max_same_dir = int(
            rt_cfg["max_active_same_direction"] if rt_cfg is not None else settings.max_active_same_direction
        )
        if max_same_dir > 0:
            active_same_dir_rows = (
                db.query(TradeSetup.symbol)
                .filter(
                    TradeSetup.decision == normalized.decision,
                    TradeSetup.symbol != normalized.symbol,
                    TradeSetup.status.in_(ACTIVE_SETUP_STATUSES),
                )
                .distinct()
                .all()
            )
            if len(active_same_dir_rows) >= max_same_dir:
                return (
                    False,
                    _clear_execution_levels(normalized),
                    (
                        f"Directional exposure cap: sudah ada {len(active_same_dir_rows)} pair aktif "
                        f"{normalized.decision} (batas {max_same_dir})"
                    ),
                )

    return True, normalized, "APPROVED"
