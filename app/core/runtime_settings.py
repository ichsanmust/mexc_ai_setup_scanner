"""Centralized MySQL-backed runtime settings resolver with .env/code defaults fallback."""

from typing import Any, Optional

from sqlalchemy.orm import Session

from ..config import STRATEGY_MIN_RR, settings
from ..models import AppSetting, Strategy
from .secrets_crypto import decrypt_secret

RUNTIME_SETTING_KEYS = [
    "llm_timeout_seconds",
    "llm_max_concurrency",
    "llm_max_tokens",
    "mexc_base_url",
    "mexc_proxy_url",
    "mexc_max_concurrency",
    "mexc_api_key",
    "mexc_api_secret",
    "mexc_private_enabled",
    "mexc_trading_enabled",
    "mexc_max_risk_usdt",
    "mexc_max_margin_usdt",
    "mexc_max_leverage",
    "auto_scan_enabled",
    "pair_selection_mode",
    "selected_pairs",
    "top_n_pairs",
    "scan_interval_minutes",
    "tracker_mode",
    "tracker_interval_seconds",
    "invalidation_check_enabled",
    "invalidation_check_interval_seconds",
    "active_strategies",
    "min_24h_quote_volume",
    "max_24h_quote_volume",
    "min_atr_pct",
    "max_atr_pct",
    "min_confidence",
    "risk_profile",
    "sl_cooldown_minutes",
    "sl_sr_buffer_atr",
    "max_active_same_direction",
    "ai_critic_enabled",
    "ai_critic_mode",
    "btc_reversal_guard_enabled",
    "btc_reversal_pct_threshold",
    "btc_reversal_gate_pct_threshold",
    "btc_reversal_alert_ttl_minutes",
    "btc_reversal_cooldown_minutes",
    "btc_mover_auto_interval_minutes",
    "btc_radar_poll_seconds",
    "btc_alignment_mode",
    "btc_alignment_neutral_min_confidence",
    "btc_filter_source",
    "btc_playbook_detector_enabled",
    "tp_max_rr",
    "auto_pair_min_volume",
    "auto_use_ai_ranking",
    "autopilot_pool_size",
    "autopilot_max_picks",
    "autopilot_auto_adapt_btc",
    "autopilot_event_radar_enabled",
    "manual_ai_routing",
    "autopilot_triage_model_id",
    "event_radar_poll_seconds",
    "event_price_burst_pct",
    "event_oi_spike_pct",
    "event_btc_shock_pct",
    "event_cooldown_minutes",
    "event_max_pairs_per_trigger",
    "telegram_enabled",
    "telegram_bot_token",
    "telegram_chat_id",
    "telegram_notify_new_setup",
    "telegram_notify_entry_hit",
    "telegram_notify_tp50_bep",
    "telegram_notify_tp_sl",
    "quiet_market_mode_enabled",
]

# --- Mode Market Sepi / Weekend -------------------------------------------------------------
# Checkbox `quiet_market_mode_enabled` TIDAK menimpa nilai setting yang tersimpan. Saat aktif,
# preset di bawah dipasang sebagai lapisan sementara di atas setting user setiap kali runtime
# settings di-resolve (scan, radar, validator). Begitu checkbox dimatikan, semua nilai otomatis
# kembali ke setting user. Setiap nilai hanya MELONGGARKAN: bila setting user sudah lebih longgar,
# nilai user yang dipakai (min/max).
# SWING_CONTRARIAN_SQUEEZE sengaja tidak dimasukkan: replay 4-12 Des 2026 = 0 TP dari 11 trade terisi.
QUIET_MARKET_ROUTER_STRATEGIES: tuple[str, ...] = ("MEAN_REVERSION_SCALP",)
QUIET_MARKET_LOOSEN_DOWN: dict[str, float] = {
    "auto_pair_min_volume": 500_000.0,  # pool pair: $2M -> $500K
    "min_atr_pct": 0.10,  # pre-filter ATR% LTF: 0.25 -> 0.10
    "min_confidence": 70,  # ambang confidence AI: 75 -> 70
    "event_price_burst_pct": 0.5,  # radar price burst: 1.2% -> 0.5%
    "event_oi_spike_pct": 0.7,  # radar OI spike: 1.5% -> 0.7%
    "event_btc_shock_pct": 0.5,  # radar BTC shock: 0.8% -> 0.5%
}
QUIET_MARKET_LOOSEN_UP: dict[str, float] = {
    "autopilot_pool_size": 60,  # sapuan Stage-1: 40 -> 60 pair
    "autopilot_max_picks": 12,  # analisa mendalam: 8 -> 12 pair
}
QUIET_MARKET_AUTO_MIN_RANGE_PCT = 0.5  # filter range 24h pool pair: 1.5% -> 0.5%
QUIET_MARKET_MIN_RR_RELAX = 0.2  # R:R minimal strategi dikurangi 0.2 (lantai 1.3)
QUIET_MARKET_MIN_RR_FLOOR = 1.3

BTC_ALIGNMENT_MODES = {"OFF", "SOFT", "STRICT"}
BTC_FILTER_SOURCES = {"LEGACY", "REGIME"}
AI_CRITIC_MODES = {"ADVISORY", "BLOCK"}
# Mode yang bisa dipilih user (UI/API): AI Hunter + Autopilot (+ Hybrid Event Radar) atau Pilih Pair Manual.
PAIR_SELECTION_MODES = {"AI_AUTOPILOT", "CUSTOM"}
# TOP_N tetap ada sebagai mode internal (CLI `--scan-once --top-n` & test), tidak bisa dipilih dari UI/API.
INTERNAL_PAIR_SELECTION_MODES = {"TOP_N"}
# Nilai lama di DB (sebelum Des 2026) dipetakan ke AI_AUTOPILOT. AI_EVENT_DRIVEN = Autopilot + Hybrid Radar.
LEGACY_PAIR_SELECTION_MODES = {"TOP_N", "AUTO", "AI_EVENT_DRIVEN"}
TRACKER_MODES = {"LIVE", "INTERVAL"}


def _parse_int(raw: Optional[str], default: int, min_val: int, max_val: int) -> int:
    try:
        val = int(str(raw).strip()) if raw is not None and str(raw).strip() != "" else default
    except (ValueError, TypeError):
        val = default
    return max(min_val, min(max_val, val))


def _parse_float(raw: Optional[str], default: float, min_val: float, max_val: float) -> float:
    try:
        val = float(str(raw).strip()) if raw is not None and str(raw).strip() != "" else default
    except (ValueError, TypeError):
        val = default
    return max(min_val, min(max_val, val))


def _parse_bool(raw: Optional[str], default: bool) -> bool:
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "auto"}


def _parse_strategies(raw: Optional[str], default_list: list[str]) -> list[str]:
    if raw is None or not str(raw).strip():
        return default_list
    items = [s.strip().upper() for s in str(raw).split(",") if s.strip()]
    valid = [s for s in items if s in STRATEGY_MIN_RR]
    return valid or default_list


def _parse_risk_profile(raw: Optional[str], default: str = "CONSERVATIVE") -> str:
    val = str(raw or "").strip().upper()
    if val in {"CONSERVATIVE", "MODERATE", "AGGRESSIVE"}:
        return val
    d = str(default or "CONSERVATIVE").strip().upper()
    return d if d in {"CONSERVATIVE", "MODERATE", "AGGRESSIVE"} else "CONSERVATIVE"


def _parse_pair_selection_mode(raw: Optional[str], default: str = "AI_AUTOPILOT") -> str:
    val = str(raw or "").strip().upper()
    if val in PAIR_SELECTION_MODES:
        return val
    if val in LEGACY_PAIR_SELECTION_MODES:
        return "AI_AUTOPILOT"
    d = str(default or "AI_AUTOPILOT").strip().upper()
    return d if d in PAIR_SELECTION_MODES | INTERNAL_PAIR_SELECTION_MODES else "AI_AUTOPILOT"


def is_event_radar_active(rt_cfg: dict[str, Any]) -> bool:
    """Event Radar hanya berjalan sebagai Hybrid di atas AI Hunter + Autopilot."""
    return rt_cfg.get("pair_selection_mode") == "AI_AUTOPILOT" and bool(
        rt_cfg.get("autopilot_event_radar_enabled", False)
    )


def _parse_btc_alignment_mode(raw: Optional[str], default: str = "SOFT") -> str:
    val = (raw if raw is not None else default or "SOFT").strip().upper()
    return val if val in BTC_ALIGNMENT_MODES else "SOFT"


def _parse_btc_filter_source(raw: Optional[str], default: str = "LEGACY") -> str:
    val = str(raw if raw is not None else default or "LEGACY").strip().upper()
    return val if val in BTC_FILTER_SOURCES else "LEGACY"


def _parse_ai_critic_mode(raw: Optional[str], default: str = "ADVISORY") -> str:
    val = str(raw if raw is not None else default or "ADVISORY").strip().upper()
    return val if val in AI_CRITIC_MODES else "ADVISORY"


def _parse_tracker_mode(raw: Optional[str], default: str = "LIVE") -> str:
    val = str(raw or "").strip().upper()
    if val in TRACKER_MODES:
        return val
    d = str(default or "LIVE").strip().upper()
    return d if d in TRACKER_MODES else "LIVE"


def parse_selected_pairs(raw: Optional[str | list[str]]) -> list[str]:
    """Normalize comma-separated or list pair symbols into deduplicated uppercase list."""
    if raw is None:
        return []
    items = raw if isinstance(raw, list) else str(raw).split(",")
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        sym = str(item or "").strip().upper()
        if sym and sym not in seen:
            seen.add(sym)
            result.append(sym)
    return result


def quiet_market_preset_info() -> dict[str, Any]:
    """Preset Mode Market Sepi untuk UI (info nilai efektif per field Settings)."""
    return {
        "loosen_down": dict(QUIET_MARKET_LOOSEN_DOWN),
        "loosen_up": dict(QUIET_MARKET_LOOSEN_UP),
        "router_strategies": list(QUIET_MARKET_ROUTER_STRATEGIES),
        "auto_min_range_pct": QUIET_MARKET_AUTO_MIN_RANGE_PCT,
        "min_rr_relax": QUIET_MARKET_MIN_RR_RELAX,
        "min_rr_floor": QUIET_MARKET_MIN_RR_FLOOR,
    }


def apply_quiet_market_overlay(
    rt: dict[str, Any], available_strategies: Optional[list[str]] = None
) -> dict[str, Any]:
    """Pasang preset Mode Market Sepi di atas runtime settings (in-place) dan kembalikan dict yang sama.

    `available_strategies` = nama strategi yang ada di DB (aktif atau tidak); strategi range/squeeze
    di QUIET_MARKET_ROUTER_STRATEGIES ikut diaktifkan untuk scan selama mode sepi menyala.
    """
    overrides: dict[str, dict[str, Any]] = {}
    for key, quiet_val in QUIET_MARKET_LOOSEN_DOWN.items():
        base = rt.get(key)
        if base is None:
            continue
        new_val = type(base)(min(base, quiet_val)) if isinstance(base, (int, float)) else base
        if new_val != base:
            overrides[key] = {"from": base, "to": new_val}
            rt[key] = new_val
    for key, quiet_val in QUIET_MARKET_LOOSEN_UP.items():
        base = rt.get(key)
        if base is None:
            continue
        new_val = type(base)(max(base, quiet_val)) if isinstance(base, (int, float)) else base
        if new_val != base:
            overrides[key] = {"from": base, "to": new_val}
            rt[key] = new_val

    active = list(rt.get("active_strategies") or [])
    known = {str(s).strip().upper() for s in (available_strategies or [])}
    added: list[str] = []
    for strat in QUIET_MARKET_ROUTER_STRATEGIES:
        if strat in known and strat not in active:
            active.append(strat)
            added.append(strat)
    if added:
        overrides["active_strategies"] = {"from": list(rt.get("active_strategies") or []), "to": list(active)}
        rt["active_strategies"] = active

    rt["quiet_market_mode_active"] = True
    rt["quiet_router_strategies"] = list(QUIET_MARKET_ROUTER_STRATEGIES)
    rt["quiet_auto_min_range_pct"] = QUIET_MARKET_AUTO_MIN_RANGE_PCT
    rt["quiet_min_rr_relax"] = QUIET_MARKET_MIN_RR_RELAX
    rt["quiet_market_overrides"] = overrides
    return rt


def is_quiet_market_active(rt_cfg: Optional[dict[str, Any]]) -> bool:
    return bool((rt_cfg or {}).get("quiet_market_mode_active"))


def resolve_runtime_settings(
    db: Optional[Session] = None, *, apply_quiet_overlay: bool = True
) -> dict[str, Any]:
    """Resolve all scanner, MEXC API, LLM runtime, and risk-guard settings from MySQL.

    `apply_quiet_overlay=False` mengembalikan nilai setting milik user apa adanya (dipakai form
    Settings, supaya nilai preset Mode Market Sepi tidak pernah tersimpan sebagai setting user).
    """
    rt = _resolve_base_runtime_settings(db)
    if apply_quiet_overlay and rt.get("quiet_market_mode_enabled"):
        available: Optional[list[str]] = None
        if db is not None:
            available = [r.name for r in db.query(Strategy.name).all()]
        apply_quiet_market_overlay(rt, available)
    return rt


def _resolve_base_runtime_settings(db: Optional[Session] = None) -> dict[str, Any]:
    """Resolve all scanner, MEXC API, LLM runtime, and risk-guard settings from MySQL."""
    rows: dict[str, str] = {}
    if db is not None:
        db_rows = db.query(AppSetting).filter(AppSetting.key.in_(RUNTIME_SETTING_KEYS)).all()
        rows = {r.key: (r.value or "") for r in db_rows}

    auto_enabled = _parse_bool(rows.get("auto_scan_enabled"), settings.auto_start_scheduler)
    strategies: list[str]
    if db is not None:
        db_strats = db.query(Strategy).order_by(Strategy.id.asc()).all()
        if db_strats:
            strategies = [s.name for s in db_strats if s.is_active]
        else:
            strategies = _parse_strategies(rows.get("active_strategies"), settings.active_strategy_list)
    else:
        strategies = _parse_strategies(rows.get("active_strategies"), settings.active_strategy_list)
    mexc_base_url = (rows.get("mexc_base_url") or settings.mexc_base_url).strip().rstrip("/")
    mexc_proxy_url = (
        rows["mexc_proxy_url"].strip()
        if "mexc_proxy_url" in rows
        else settings.mexc_proxy_url.strip()
    )
    # MEXC Private Trading credentials & Telegram Bot Token are strictly DB-only (NO fallback to .env)
    mexc_api_key = decrypt_secret(db, rows.get("mexc_api_key"))
    mexc_api_secret = decrypt_secret(db, rows.get("mexc_api_secret"))
    telegram_bot_token = decrypt_secret(db, rows.get("telegram_bot_token"))
    mexc_private_enabled = _parse_bool(rows.get("mexc_private_enabled"), True)
    mexc_trading_enabled = _parse_bool(rows.get("mexc_trading_enabled"), False) if mexc_private_enabled else False
    mexc_max_risk_usdt = _parse_float(rows.get("mexc_max_risk_usdt"), 25.0, 1.0, 100000.0)
    mexc_max_margin_usdt = _parse_float(rows.get("mexc_max_margin_usdt"), 100.0, 1.0, 1000000.0)
    mexc_max_leverage = _parse_int(rows.get("mexc_max_leverage"), 20, 1, 200)
    return {
        "llm_timeout_seconds": _parse_int(rows.get("llm_timeout_seconds"), settings.llm_timeout_seconds, 5, 300),
        "llm_max_concurrency": _parse_int(rows.get("llm_max_concurrency"), settings.llm_max_concurrency, 1, 20),
        "llm_max_tokens": _parse_int(rows.get("llm_max_tokens"), settings.llm_max_tokens, 512, 8192),
        "mexc_base_url": mexc_base_url,
        "mexc_proxy_url": mexc_proxy_url,
        "mexc_max_concurrency": _parse_int(rows.get("mexc_max_concurrency"), settings.mexc_max_concurrency, 1, 20),
        "mexc_api_key": mexc_api_key,
        "mexc_api_secret": mexc_api_secret,
        "mexc_private_enabled": mexc_private_enabled,
        "mexc_trading_enabled": mexc_trading_enabled,
        "mexc_max_risk_usdt": mexc_max_risk_usdt,
        "mexc_max_margin_usdt": mexc_max_margin_usdt,
        "mexc_max_leverage": mexc_max_leverage,
        "auto_scan_enabled": auto_enabled,
        "scan_mode": "AUTO" if auto_enabled else "MANUAL",
        "pair_selection_mode": _parse_pair_selection_mode(
            rows.get("pair_selection_mode"), settings.pair_selection_mode
        ),
        "selected_pairs": parse_selected_pairs(
            rows.get("selected_pairs") if "selected_pairs" in rows else settings.selected_pairs
        ),
        "top_n_pairs": _parse_int(rows.get("top_n_pairs"), settings.top_n_pairs, 1, 100),
        "scan_interval_minutes": _parse_int(rows.get("scan_interval_minutes"), settings.scan_interval_minutes, 1, 1440),
        "tracker_mode": _parse_tracker_mode(rows.get("tracker_mode"), "LIVE"),
        "tracker_interval_seconds": _parse_int(
            rows.get("tracker_interval_seconds"), settings.tracker_interval_seconds, 15, 3600
        ),
        "invalidation_check_enabled": _parse_bool(
            rows.get("invalidation_check_enabled"), settings.invalidation_check_enabled
        ),
        "invalidation_check_interval_seconds": _parse_int(
            rows.get("invalidation_check_interval_seconds"),
            settings.invalidation_check_interval_seconds,
            30,
            3600,
        ),
        "active_strategies": strategies,
        "min_24h_quote_volume": _parse_float(
            rows.get("min_24h_quote_volume"), settings.min_24h_quote_volume, 0.0, 1e13
        ),
        "max_24h_quote_volume": _parse_float(
            rows.get("max_24h_quote_volume"), settings.max_24h_quote_volume, 0.0, 1e13
        ),
        "auto_pair_min_volume": _parse_float(
            rows.get("auto_pair_min_volume"), settings.auto_pair_min_volume, 0.0, 1e13
        ),
        "auto_use_ai_ranking": _parse_bool(rows.get("auto_use_ai_ranking"), settings.auto_use_ai_ranking),
        "autopilot_pool_size": _parse_int(
            rows.get("autopilot_pool_size"), settings.autopilot_pool_size, 10, 100
        ),
        "autopilot_max_picks": _parse_int(
            rows.get("autopilot_max_picks"), settings.autopilot_max_picks, 1, 30
        ),
        "autopilot_auto_adapt_btc": _parse_bool(
            rows.get("autopilot_auto_adapt_btc"), settings.autopilot_auto_adapt_btc
        ),
        "autopilot_event_radar_enabled": str(rows.get("pair_selection_mode") or "").strip().upper()
        == "AI_EVENT_DRIVEN"
        or _parse_bool(
            rows.get("autopilot_event_radar_enabled"), False
        ),
        "manual_ai_routing": _parse_bool(rows.get("manual_ai_routing"), settings.manual_ai_routing),
        "autopilot_triage_model_id": (
            rows.get("autopilot_triage_model_id")
            if "autopilot_triage_model_id" in rows
            else settings.autopilot_triage_model_id
        ).strip(),
        "event_radar_poll_seconds": _parse_int(
            rows.get("event_radar_poll_seconds"), settings.event_radar_poll_seconds, 10, 120
        ),
        "event_price_burst_pct": _parse_float(
            rows.get("event_price_burst_pct"), settings.event_price_burst_pct, 0.3, 15.0
        ),
        "event_oi_spike_pct": _parse_float(
            rows.get("event_oi_spike_pct"), settings.event_oi_spike_pct, 0.3, 25.0
        ),
        "event_btc_shock_pct": _parse_float(
            rows.get("event_btc_shock_pct"), settings.event_btc_shock_pct, 0.2, 10.0
        ),
        "event_cooldown_minutes": _parse_int(
            rows.get("event_cooldown_minutes"), settings.event_cooldown_minutes, 5, 240
        ),
        "event_max_pairs_per_trigger": _parse_int(
            rows.get("event_max_pairs_per_trigger"), settings.event_max_pairs_per_trigger, 1, 15
        ),
        "telegram_enabled": _parse_bool(rows.get("telegram_enabled"), settings.telegram_enabled),
        "telegram_bot_token": telegram_bot_token,
        "telegram_chat_id": (
            rows.get("telegram_chat_id")
            if "telegram_chat_id" in rows
            else settings.telegram_chat_id
        ).strip(),
        "telegram_notify_new_setup": _parse_bool(
            rows.get("telegram_notify_new_setup"), settings.telegram_notify_new_setup
        ),
        "telegram_notify_entry_hit": _parse_bool(
            rows.get("telegram_notify_entry_hit"), settings.telegram_notify_entry_hit
        ),
        "telegram_notify_tp50_bep": _parse_bool(
            rows.get("telegram_notify_tp50_bep"), settings.telegram_notify_tp50_bep
        ),
        "telegram_notify_tp_sl": _parse_bool(
            rows.get("telegram_notify_tp_sl"), settings.telegram_notify_tp_sl
        ),
        "min_atr_pct": _parse_float(rows.get("min_atr_pct"), settings.min_atr_pct, 0.0, 50.0),
        "max_atr_pct": _parse_float(rows.get("max_atr_pct"), settings.max_atr_pct, 0.1, 100.0),
        "min_confidence": _parse_int(rows.get("min_confidence"), settings.min_confidence, 0, 100),
        "risk_profile": _parse_risk_profile(rows.get("risk_profile"), settings.risk_profile),
        "sl_cooldown_minutes": _parse_int(
            rows.get("sl_cooldown_minutes"), settings.sl_cooldown_minutes, 0, 1440
        ),
        "sl_sr_buffer_atr": _parse_float(
            rows.get("sl_sr_buffer_atr"), settings.sl_sr_buffer_atr, 0.0, 2.0
        ),
        "max_active_same_direction": _parse_int(
            rows.get("max_active_same_direction"), settings.max_active_same_direction, 0, 50
        ),
        "ai_critic_enabled": _parse_bool(rows.get("ai_critic_enabled"), settings.ai_critic_enabled),
        "ai_critic_mode": _parse_ai_critic_mode(rows.get("ai_critic_mode"), settings.ai_critic_mode),
        "btc_reversal_guard_enabled": _parse_bool(
            rows.get("btc_reversal_guard_enabled"), settings.btc_reversal_guard_enabled
        ),
        "btc_reversal_pct_threshold": _parse_float(
            rows.get("btc_reversal_pct_threshold"), settings.btc_reversal_pct_threshold, 0.3, 5.0
        ),
        "btc_reversal_gate_pct_threshold": _parse_float(
            rows.get("btc_reversal_gate_pct_threshold"), settings.btc_reversal_gate_pct_threshold, 0.3, 5.0
        ),
        "btc_reversal_alert_ttl_minutes": _parse_int(
            rows.get("btc_reversal_alert_ttl_minutes"), settings.btc_reversal_alert_ttl_minutes, 5, 240
        ),
        "btc_reversal_cooldown_minutes": _parse_int(
            rows.get("btc_reversal_cooldown_minutes"), settings.btc_reversal_cooldown_minutes, 5, 240
        ),
        "btc_mover_auto_interval_minutes": _parse_int(
            rows.get("btc_mover_auto_interval_minutes"), settings.btc_mover_auto_interval_minutes, 0, 240
        ),
        "btc_radar_poll_seconds": _parse_int(
            rows.get("btc_radar_poll_seconds"), settings.btc_radar_poll_seconds, 15, 300
        ),
        "btc_alignment_mode": _parse_btc_alignment_mode(rows.get("btc_alignment_mode"), settings.btc_alignment_mode),
        "btc_filter_source": _parse_btc_filter_source(rows.get("btc_filter_source"), settings.btc_filter_source),
        "btc_playbook_detector_enabled": _parse_bool(
            rows.get("btc_playbook_detector_enabled"), settings.btc_playbook_detector_enabled
        ),
        "btc_alignment_neutral_min_confidence": _parse_int(
            rows.get("btc_alignment_neutral_min_confidence"),
            settings.btc_alignment_neutral_min_confidence,
            0,
            100,
        ),
        "tp_max_rr": _parse_float(rows.get("tp_max_rr"), settings.tp_max_rr, 0.0, 10.0),
        "quiet_market_mode_enabled": _parse_bool(rows.get("quiet_market_mode_enabled"), False),
        "quiet_market_mode_active": False,
    }
