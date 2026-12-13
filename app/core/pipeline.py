"""End-to-end market scanning, AI evaluation, validation, and persistence pipeline."""

import asyncio
from datetime import timedelta
from decimal import Decimal
import hashlib
import inspect
import logging
import math
import time
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from ..ai.analyzer import (
    ANALYZER_PROMPT_VERSION,
    analyze_market_snapshot,
    critique_trade_setup,
    load_strategy_prompts_map,
    resolve_active_llm_config,
    resolve_llm_config_for_model,
    triage_and_route_pairs_with_ai,
)
from ..config import STRATEGY_MIN_RR, settings
from ..database import SessionLocal
from ..models import ScanEvaluation, ScanRun, Strategy, TradeSetup, utcnow
from ..scanner.features import (
    fallback_route_hunter_candidates,
    prefilter_and_build_snapshot,
    prescreen_for_strategy,
    apply_btc_alignment_to_hunter,
    score_hunter_candidate,
    summarize_orderbook,
    summarize_timeframe,
)
from ..scanner.mexc_public import INTERVAL_SECONDS_MAP, MexcPublicClient
from ..web.ws_manager import ws_manager
from .market_mover import (
    analyze_btc_market_mover,
    build_btc_context_summary,
)
from .runtime_settings import is_quiet_market_active, resolve_runtime_settings
from .agent_activity import emit_agent_event
from .telegram_notifier import notify_new_setup, schedule_telegram_notification
from .btc_regime import load_latest_regime, record_gate_shadow
from .validator import ACTIVE_SETUP_STATUSES, validate_and_guard_setup

log = logging.getLogger(__name__)


def _resolve_strategy_profiles(
    db: Session,
    strategies: list[str],
) -> dict[str, dict[str, Any]]:
    """Resolve effective HTF/LTF/kline_limit/expiry_hours per active strategy.

    Every active strategy uses its own suggested_htf/suggested_ltf/suggested_kline_limit/
    suggested_expiry_hours from the strategies table (falling back to code defaults only if null).
    """
    rows = db.query(Strategy).filter(Strategy.name.in_([s.strip().upper() for s in strategies])).all()
    rows_by_name = {r.name.strip().upper(): r for r in rows}

    profiles: dict[str, dict[str, Any]] = {}
    for strat in strategies:
        key = strat.strip().upper()
        row = rows_by_name.get(key)
        profiles[strat] = {
            "htf": (row.suggested_htf if row and row.suggested_htf else settings.htf_interval),
            "ltf": (row.suggested_ltf if row and row.suggested_ltf else settings.ltf_interval),
            "kline_limit": int(
                row.suggested_kline_limit if row and row.suggested_kline_limit else settings.kline_limit
            ),
            "expiry_hours": int(
                row.suggested_expiry_hours if row and row.suggested_expiry_hours else settings.setup_expiry_hours
            ),
            "min_rr": float(row.min_rr) if (row is not None and row.min_rr is not None) else STRATEGY_MIN_RR.get(key, 1.5),
            "trade_style": (
                str(row.trade_style).strip().upper()
                if (row is not None and row.trade_style)
                else ("SCALP" if "SCALP" in key else "INTRADAY")
            ),
            "router_enabled": bool(row.router_enabled) if (row is not None and row.router_enabled is not None) else True,
        }
    return profiles


def _router_strategies(
    strategies: list[str],
    profiles: dict[str, dict[str, Any]],
    rt_cfg: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Strategi yang boleh dipilih Router AI (Autopilot / Hybrid Radar / Pair Manual + Routing).

    Jika semua strategi aktif dikecualikan dari router, pakai semua agar scan tidak kosong.
    Mode Market Sepi aktif: strategi range/squeeze (`quiet_router_strategies`) ikut boleh dirouting.
    """
    quiet_extra = {
        str(x).strip().upper() for x in ((rt_cfg or {}).get("quiet_router_strategies") or [])
    } if (rt_cfg or {}).get("quiet_market_mode_active") else set()
    allowed = [
        s
        for s in strategies
        if (profiles.get(s) or {}).get("router_enabled", True) or s.strip().upper() in quiet_extra
    ]
    return allowed or list(strategies)


def resolve_scanner_settings(db: Session) -> dict[str, Any]:
    """Backward-compatible wrapper returning runtime settings from MySQL."""
    return resolve_runtime_settings(db)


def _summarize_btc_tf(candles: list[dict[str, Any]], interval: str) -> dict[str, Any] | None:
    """Compact BTC market context summary for a single timeframe."""
    if len(candles) < 30:
        return None
    s = summarize_timeframe(candles, interval)
    return {
        "interval": s["interval"],
        "close": s["close"],
        "ema_bias": s["ema_bias"],
        "ema21_slope_pct": s["ema21_slope_pct"],
        "rsi14": s["rsi14"],
        "adx14": s["adx14"],
        "structure_bias": s["structure_bias"],
        "return_1h_pct": s["return_1h_pct"],
        "return_4h_pct": s["return_4h_pct"],
    }


_MACRO_TF_MAP: dict[str, str] = {
    "Min30": "Hour4",
    "Min60": "Hour4",
    "Hour4": "Day1",
}


def _summarize_macro_tf(candles: list[dict[str, Any]], interval: str) -> dict[str, Any] | None:
    """Compact 3rd-timeframe Macro summary (4H / 1D) so AI avoids entering into major S/R."""
    if len(candles) < 30:
        return None
    s = summarize_timeframe(candles, interval)
    return {
        "interval": s["interval"],
        "close": s["close"],
        "ema_bias": s["ema_bias"],
        "ema200": s["ema200"],
        "dist_to_ema200_pct": s["dist_to_ema200_pct"],
        "adx14": s["adx14"],
        "structure_bias": s["structure_bias"],
        "nearest_support": s["nearest_support"],
        "nearest_resistance": s["nearest_resistance"],
        "dist_to_support_pct": s["dist_to_support_pct"],
        "dist_to_resistance_pct": s["dist_to_resistance_pct"],
    }


def _btc_hunt_htf_bias(btc_candles_by_iv: dict[str, list[dict[str, Any]]], profiles: dict[str, dict[str, Any]]) -> str | None:
    """BTC HTF ema_bias used to re-rank Stage-1 candidates (Min60 preferred = most strategies' HTF)."""
    order = ["Min60"] + [str((p or {}).get("htf") or "") for p in profiles.values()]
    for iv in order:
        candles = btc_candles_by_iv.get(iv) if iv else None
        if candles and len(candles) >= 60:
            try:
                return summarize_timeframe(candles, iv).get("ema_bias")
            except Exception:
                return None
    return None


def _btc_alignment_triage_context(
    base: dict[str, Any] | None,
    btc_htf_bias: str | None,
    mode: str,
) -> dict[str, Any] | None:
    """Add the BTC alignment rule to the triage BTC context so routing favors regime-aligned bias."""
    ctx = dict(base or {})
    if mode in {"SOFT", "STRICT"} and btc_htf_bias:
        ctx["btc_htf_ema_bias"] = btc_htf_bias
        if btc_htf_bias in {"BULLISH_ALIGNED", "BEARISH_ALIGNED"}:
            side = "LONG" if btc_htf_bias == "BULLISH_ALIGNED" else "SHORT"
            ctx["alignment_rule"] = (
                f"Mode {mode}: BTC HTF {btc_htf_bias} -> hanya bias {side} yang lolos validator; "
                f"setup berlawanan akan DITOLAK. Prioritaskan pair dengan bias {side}."
            )
        elif mode == "STRICT":
            ctx["alignment_rule"] = (
                f"Mode STRICT: BTC HTF netral ({btc_htf_bias}) -> semua setup akan DITOLAK sampai BTC searah."
            )
        else:
            ctx["alignment_rule"] = (
                f"Mode SOFT: BTC HTF netral ({btc_htf_bias}) -> hanya setup sangat kuat (confidence tinggi) yang lolos; "
                "prioritaskan pair dengan struktur paling bersih & RS kuat."
            )
    return ctx or None


def _scale_atr_bounds(min_atr_pct: float, max_atr_pct: float, ltf_interval: str) -> tuple[float, float]:
    """Scale Min15-baseline ATR% bounds to the strategy's actual LTF interval via sqrt(time)."""
    ltf_sec = INTERVAL_SECONDS_MAP.get(ltf_interval, 900)
    scale = math.sqrt(max(60, ltf_sec) / 900.0)
    return round(min_atr_pct * scale, 4), round(max_atr_pct * scale, 4)


class ScanPipeline:
    """Thread/async-safe orchestrator for scanning MEXC Futures setups."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.is_running: bool = False
        self.current_run_id: Optional[int] = None
        self._active_task: Optional[asyncio.Task[Any]] = None
        self._cancel_requested: bool = False
        self.last_run_summary: Optional[dict[str, Any]] = None
        self.current_progress: Optional[dict[str, Any]] = None
        self._oi_history: dict[str, tuple[float, float]] = {}
        # (SYMBOL, STRATEGY) -> (ltf_interval, candle_bucket) of the last NO_TRADE answer (routed modes)
        self._no_trade_memo: dict[tuple[str, str], tuple[str, int]] = {}

    def _compute_and_record_oi_delta(
        self,
        symbol: str,
        hold_vol: float,
        now_s: float | None = None,
    ) -> dict[str, Any] | None:
        """Compute % Open Interest change since the previous scan cycle (1m–6h window)."""
        if hold_vol <= 0:
            return None
        ts = float(now_s if now_s is not None else time.time())
        prev = self._oi_history.get(symbol)
        self._oi_history[symbol] = (ts, hold_vol)
        if prev is None:
            return None
        prev_ts, prev_oi = prev
        elapsed = ts - prev_ts
        if prev_oi <= 0 or elapsed < 60.0 or elapsed > 21600.0:
            return None
        return {
            "oi_delta_pct": round((hold_vol - prev_oi) / prev_oi * 100.0, 3),
            "oi_delta_minutes": round(elapsed / 60.0, 1),
        }

    @staticmethod
    def _ltf_candle_bucket(ltf_interval: str, now_s: float | None = None) -> int:
        """Index of the currently forming candle for an interval (changes exactly when a candle closes)."""
        step = max(60, int(INTERVAL_SECONDS_MAP.get(ltf_interval, 900)))
        ts = float(now_s if now_s is not None else time.time())
        return int(ts // step)

    def _prune_no_trade_memo(self, now_s: float | None = None) -> None:
        """Drop memo entries whose LTF candle has already closed."""
        stale = [
            key
            for key, (iv, bucket) in self._no_trade_memo.items()
            if self._ltf_candle_bucket(iv, now_s) != bucket
        ]
        for key in stale:
            del self._no_trade_memo[key]

    def request_stop(self, run_id: Optional[int] = None) -> bool:
        """Request cancellation of the currently running scan task."""
        if not self.is_running or self._active_task is None:
            return False
        if run_id is not None and self.current_run_id != run_id:
            return False
        self._cancel_requested = True
        self._active_task.cancel()
        return True

    def _set_progress(
        self,
        scan_run_id: int,
        stage: str,
        stage_label: str,
        percent: int,
        detail: str = "",
        done: int = 0,
        total: int = 0,
        current_symbol: Optional[str] = None,
    ) -> None:
        self.current_progress = {
            "scan_run_id": scan_run_id,
            "stage": stage,
            "stage_label": stage_label,
            "percent": max(0, min(100, int(percent))),
            "detail": detail,
            "done": done,
            "total": total,
            "current_symbol": current_symbol,
        }
        ws_manager.broadcast_from_sync(
            "scan_progress",
            {
                "is_running": self.is_running,
                "current_run_id": self.current_run_id,
                "progress": dict(self.current_progress),
            },
        )
        # Mirror scan progress to Live AI Office (works for BOTH Manual Scan and Auto Scan)
        st_u = str(stage or "").upper()
        sym_txt = str(current_symbol or "").strip().upper()
        if st_u in ("AI_ANALYSIS", "ANALYZING", "ANALYZING_AI") or "AI" in st_u:
            emit_agent_event(
                "analyzer",
                "WORKING",
                stage_label or f"Analisa {sym_txt or 'pair'}",
                symbol=sym_txt,
                detail=detail or (f"{done}/{total}" if total else ""),
                log_event=bool(sym_txt or done in (0, total)),
            )
        elif st_u == "SAVING":
            emit_agent_event("autopilot", "IDLE", "Standby — menunggu jadwal scan", log_event=False)
            emit_agent_event(
                "analyzer",
                "SUCCESS",
                stage_label or "Scan selesai",
                detail=detail,
            )
        else:
            handoff = "analyzer" if ("TRIAGE" in st_u or "ROUTE" in st_u) else None
            emit_agent_event(
                "autopilot",
                "WORKING",
                stage_label or "Screening pair...",
                symbol=sym_txt,
                detail=detail,
                handoff_to=handoff,
                handoff_label="Kandidat AI" if handoff else "",
                log_event=True,
            )

    async def run_once(
        self,
        strategies: Optional[list[str]] = None,
        top_n: Optional[int] = None,
        event_pairs: Optional[list[dict[str, Any]]] = None,
        event_meta: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Execute a complete scan cycle safely under an async lock."""
        if self._lock.locked():
            return {"status": "SKIPPED", "message": "Scan is already in progress"}

        async with self._lock:
            self.is_running = True
            self._cancel_requested = False
            self._active_task = asyncio.current_task()
            db = SessionLocal()
            scan_run: Optional[ScanRun] = None
            rt_cfg: dict[str, Any] = {}
            try:
                rt_cfg = resolve_runtime_settings(db)
                target_strategies = strategies or rt_cfg["active_strategies"]
                llm_cfg = resolve_active_llm_config(db)
                effective_top_n = top_n or rt_cfg["top_n_pairs"]
                strategy_profiles = _resolve_strategy_profiles(db, list(target_strategies))

                settings_snapshot = {
                    "scan_mode": rt_cfg["scan_mode"],
                    "pair_selection_mode": rt_cfg["pair_selection_mode"],
                    "quiet_market_mode": is_quiet_market_active(rt_cfg),
                    "quiet_market_overrides": rt_cfg.get("quiet_market_overrides") or {},
                    "selected_pairs": list(rt_cfg["selected_pairs"]),
                    "active_strategies": list(target_strategies),
                    "strategy_timeframes": strategy_profiles,
                    "top_n_pairs": effective_top_n,
                    "scan_interval_minutes": rt_cfg["scan_interval_minutes"],
                    "tracker_interval_seconds": rt_cfg["tracker_interval_seconds"],
                    "min_24h_quote_volume": rt_cfg["min_24h_quote_volume"],
                    "max_24h_quote_volume": rt_cfg["max_24h_quote_volume"],
                    "auto_pair_min_volume": rt_cfg["auto_pair_min_volume"],
                    "autopilot_pool_size": rt_cfg.get("autopilot_pool_size", settings.autopilot_pool_size),
                    "autopilot_max_picks": rt_cfg.get("autopilot_max_picks", settings.autopilot_max_picks),
                    "autopilot_auto_adapt_btc": rt_cfg.get("autopilot_auto_adapt_btc", settings.autopilot_auto_adapt_btc),
                    "autopilot_triage_model_id": rt_cfg.get("autopilot_triage_model_id", ""),
                    "min_atr_pct": rt_cfg["min_atr_pct"],
                    "max_atr_pct": rt_cfg["max_atr_pct"],
                    "min_confidence": rt_cfg["min_confidence"],
                    "risk_profile": rt_cfg["risk_profile"],
                    "sl_cooldown_minutes": rt_cfg["sl_cooldown_minutes"],
                    "max_active_same_direction": rt_cfg["max_active_same_direction"],
                    "ai_critic_enabled": rt_cfg["ai_critic_enabled"],
                    "ai_critic_mode": rt_cfg.get("ai_critic_mode", settings.ai_critic_mode),
                    "prescreen_enabled": bool(settings.prescreen_enabled),
                    "mexc_base_url": rt_cfg["mexc_base_url"],
                    "llm_provider": llm_cfg["provider"],
                    "llm_model": llm_cfg["model_id"],
                    "llm_timeout_seconds": rt_cfg["llm_timeout_seconds"],
                    "llm_max_concurrency": rt_cfg["llm_max_concurrency"],
                    "llm_max_tokens": rt_cfg["llm_max_tokens"],
                }

                scan_run = ScanRun(
                    strategy=",".join(target_strategies)[:80],
                    llm_provider=llm_cfg["provider"],
                    llm_model=llm_cfg["model_id"],
                    settings_snapshot=settings_snapshot,
                    status="RUNNING",
                    started_at=utcnow(),
                )
                db.add(scan_run)
                db.commit()
                db.refresh(scan_run)
                self.current_run_id = scan_run.id
                await ws_manager.broadcast(
                    "scan_status",
                    {
                        "is_running": True,
                        "scan_run_id": scan_run.id,
                        "status": "RUNNING",
                        "setups_created_count": 0,
                        "error_message": None,
                    },
                )
                self._set_progress(
                    scan_run.id,
                    stage="FETCH_PAIRS",
                    stage_label="Mengambil daftar pair MEXC",
                    percent=5,
                    detail="Menghubungi API publik MEXC Futures...",
                )

                summary = await self._execute_cycle(
                    db=db,
                    scan_run=scan_run,
                    strategies=target_strategies,
                    top_n=effective_top_n,
                    llm_cfg=llm_cfg,
                    rt_cfg=rt_cfg,
                    strategy_profiles=strategy_profiles,
                    event_pairs=event_pairs,
                    event_meta=event_meta,
                )
                scan_run.status = "COMPLETED"
                scan_run.finished_at = utcnow()
                db.commit()
                self.last_run_summary = summary
                await ws_manager.broadcast(
                    "scan_status",
                    {
                        "is_running": False,
                        "scan_run_id": scan_run.id,
                        "status": "COMPLETED",
                        "setups_created_count": int(scan_run.setups_created_count or 0),
                        "error_message": None,
                    },
                )
                return summary
            except asyncio.CancelledError:
                run_id = scan_run.id if scan_run is not None else None
                log.warning("Scan cycle #%s cancelled.", run_id)
                db.rollback()
                if scan_run is not None:
                    scan_run = db.get(ScanRun, scan_run.id) or scan_run
                    scan_run.status = "CANCELLED"
                    scan_run.error_message = "Scan dihentikan oleh user."
                    scan_run.finished_at = utcnow()
                    db.commit()
                summary = {
                    "scan_run_id": run_id,
                    "status": "CANCELLED",
                    "error": None,
                }
                self.last_run_summary = summary
                await ws_manager.broadcast(
                    "scan_status",
                    {
                        "is_running": False,
                        "scan_run_id": run_id,
                        "status": "CANCELLED",
                        "setups_created_count": int(scan_run.setups_created_count or 0) if scan_run is not None else 0,
                        "error_message": scan_run.error_message if scan_run is not None else "Scan dihentikan oleh user.",
                    },
                )
                emit_agent_event("autopilot", "WARNING", "Scan dihentikan manual", symbol="", detail="Dihentikan oleh user")
                emit_agent_event("analyzer", "IDLE", "Standby — scan dihentikan", symbol="", log_event=False)
                if self._cancel_requested:
                    return summary
                raise
            except httpx.ConnectError as exc:
                run_id = scan_run.id if scan_run is not None else None
                mexc_base_url = rt_cfg.get("mexc_base_url", settings.mexc_base_url)
                msg = (
                    f"Koneksi ke MEXC ({mexc_base_url}) gagal: {exc}. "
                    "Pastikan jaringan/VPN dapat mengakses endpoint MEXC atau atur MEXC Proxy URL di Settings."
                )
                log.error("Scan cycle #%s failed: %s", run_id, msg)
                if scan_run is not None:
                    scan_run.status = "FAILED"
                    scan_run.error_message = msg[:2000]
                    scan_run.finished_at = utcnow()
                    db.commit()
                summary = {
                    "scan_run_id": run_id,
                    "status": "FAILED",
                    "error": msg,
                }
                self.last_run_summary = summary
                await ws_manager.broadcast(
                    "scan_status",
                    {
                        "is_running": False,
                        "scan_run_id": run_id,
                        "status": "FAILED",
                        "setups_created_count": int(scan_run.setups_created_count or 0) if scan_run is not None else 0,
                        "error_message": msg[:2000],
                    },
                )
                return summary
            except Exception as exc:
                run_id = scan_run.id if scan_run is not None else None
                log.exception("Scan cycle #%s failed: %s", run_id, exc)
                db.rollback()
                if scan_run is not None:
                    scan_run = db.get(ScanRun, scan_run.id) or scan_run
                    scan_run.status = "FAILED"
                    scan_run.error_message = str(exc)[:2000]
                    scan_run.finished_at = utcnow()
                    db.commit()
                summary = {
                    "scan_run_id": run_id,
                    "status": "FAILED",
                    "error": str(exc),
                }
                self.last_run_summary = summary
                await ws_manager.broadcast(
                    "scan_status",
                    {
                        "is_running": False,
                        "scan_run_id": run_id,
                        "status": "FAILED",
                        "setups_created_count": int(scan_run.setups_created_count or 0) if scan_run is not None else 0,
                        "error_message": str(exc)[:2000],
                    },
                )
                return summary
            finally:
                was_cancelled = self._cancel_requested
                self.is_running = False
                self.current_run_id = None
                self._active_task = None
                self._cancel_requested = False
                self.current_progress = None
                if not was_cancelled:
                    from .agent_activity import agent_hub

                    for aid in ("autopilot", "analyzer"):
                        cur = next((a for a in agent_hub.snapshot()["agents"] if a["id"] == aid), None)
                        if cur and cur.get("state") == "WORKING":
                            emit_agent_event(aid, "IDLE", "Standby", symbol="", log_event=False)
                db.close()

    async def _execute_cycle(
        self,
        db: Session,
        scan_run: ScanRun,
        strategies: list[str],
        top_n: int,
        llm_cfg: dict[str, str],
        rt_cfg: dict[str, Any],
        strategy_profiles: dict[str, dict[str, Any]] | None = None,
        event_pairs: Optional[list[dict[str, Any]]] = None,
        event_meta: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Run one scan cycle as a streaming pipeline.

        Producers fetch klines and run prefilter + deterministic prescreen per pair; every
        surviving (snapshot, strategy) task is pushed to an asyncio.Queue immediately, and
        `llm_max_concurrency` AI workers consume it without waiting for the remaining pairs.
        """
        cycle_start = time.perf_counter()
        timings: dict[str, float] = {}
        warnings: list[str] = []

        if not llm_cfg.get("api_key"):
            raise RuntimeError(
                f"LLM API key untuk provider '{llm_cfg['provider']}' kosong. Silakan atur di AI Models & Settings."
            )
        if not strategies:
            raise RuntimeError("Tidak ada strategi aktif. Aktifkan minimal 1 strategi di menu Settings.")

        profiles = strategy_profiles or _resolve_strategy_profiles(db, strategies)

        # Deduplicate required kline intervals (with max needed kline_limit) across active strategies
        interval_limits: dict[str, int] = {}
        for strat in strategies:
            prof = profiles.get(strat) or {
                "htf": settings.htf_interval,
                "ltf": settings.ltf_interval,
                "kline_limit": settings.kline_limit,
            }
            for iv in (prof["htf"], prof["ltf"]):
                interval_limits[iv] = max(interval_limits.get(iv, 0), int(prof["kline_limit"]))
            macro_iv = _MACRO_TF_MAP.get(prof["htf"])
            if macro_iv:
                interval_limits[macro_iv] = max(interval_limits.get(macro_iv, 0), 120)
        unique_intervals = list(interval_limits.items())

        invalid_custom: list[dict[str, str]] = []
        routed_strategies_by_symbol: dict[str, list[str]] = {}
        event_triggers_by_symbol: dict[str, list[str]] = {}
        autopilot_record: dict[str, Any] | None = None
        event_radar_record: dict[str, Any] | None = None
        btc_candles_by_iv: dict[str, list[dict[str, Any]]] = {}
        btc_market_mover_summary: dict[str, Any] | None = None
        btc_already_fetched = False
        # OI delta computed once per symbol in Stage-1 (routed modes). Stage-3 must reuse it:
        # re-computing seconds later would hit the <60s window and silently return None.
        stage1_oi_by_symbol: dict[str, dict[str, Any] | None] = {}

        async with MexcPublicClient(
            base_url=rt_cfg["mexc_base_url"],
            proxy_url=rt_cfg["mexc_proxy_url"],
            max_concurrency=rt_cfg["mexc_max_concurrency"],
        ) as mexc:
            # ---- Stage 1: pair selection (Hybrid Radar trigger, AI_AUTOPILOT, CUSTOM; TOP_N = internal CLI/test) ----
            t = time.perf_counter()
            if event_pairs is not None:
                # --- Hybrid Event Radar trigger: analyze only anomaly-triggered pairs with 1 best strategy/pair ---
                max_event_pairs = max(1, min(15, int(rt_cfg.get("event_max_pairs_per_trigger", settings.event_max_pairs_per_trigger))))
                trigger_source = "AUTO_RADAR"
                btc_shock_info = (event_meta or {}).get("btc_shock")
                triggered_pairs = list(event_pairs)[:max_event_pairs]
                total_contracts = int((event_meta or {}).get("total_contracts") or len(triggered_pairs))

                if not triggered_pairs:
                    raise ValueError("AI Event Radar tidak menemukan pair aktif yang memenuhi batas likuiditas saat ini.")

                for tp_item in triggered_pairs:
                    event_triggers_by_symbol[tp_item["symbol"]] = list(tp_item.get("triggers") or [])

                # Fetch live BTC context upfront
                stage1_iv = "Min15"
                stage1_limit = 120
                btc_req_intervals = dict(interval_limits)
                btc_req_intervals[stage1_iv] = max(btc_req_intervals.get(stage1_iv, 0), stage1_limit)
                btc_iv_items = list(btc_req_intervals.items())
                try:
                    btc_fetched = await asyncio.gather(
                        *(mexc.get_kline("BTC_USDT", interval=iv, limit=lim) for iv, lim in btc_iv_items)
                    )
                    btc_candles_by_iv = {iv: candles for (iv, _), candles in zip(btc_iv_items, btc_fetched)}
                    btc_already_fetched = True
                except Exception as exc:
                    log.debug("Event Radar could not fetch BTC_USDT context klines: %s", exc)

                btc_return_1h_ev: float | None = None
                if btc_candles_by_iv.get(stage1_iv) and len(btc_candles_by_iv[stage1_iv]) >= 35:
                    try:
                        btc_return_1h_ev = summarize_timeframe(btc_candles_by_iv[stage1_iv], stage1_iv).get("return_1h_pct")
                    except Exception:
                        btc_return_1h_ev = None

                db_strats_ev = db.query(Strategy).order_by(Strategy.id.asc()).all()
                if btc_candles_by_iv:
                    try:
                        btc_analysis = analyze_btc_market_mover(btc_candles_by_iv, ticker=None)
                        btc_market_mover_summary = build_btc_context_summary(btc_analysis)
                    except Exception as exc:
                        log.debug("Event Radar could not compute BTC Market Mover summary: %s", exc)

                # Score triggered pairs on Min15 and route each to 1 best strategy
                self._set_progress(
                    scan_run.id,
                    stage="EVENT_RADAR_ROUTE",
                    stage_label=f"AI Event Radar: routing {len(triggered_pairs)} pair terpicu",
                    percent=20,
                    detail=", ".join(p["symbol"] for p in triggered_pairs),
                )

                async def _score_ev_pair(pair_item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
                    p_sym = pair_item["symbol"]
                    try:
                        if p_sym == "BTC_USDT" and btc_candles_by_iv.get(stage1_iv):
                            s1_candles = btc_candles_by_iv[stage1_iv]
                        else:
                            s1_candles = await mexc.get_kline(p_sym, interval=stage1_iv, limit=stage1_limit)
                        if not s1_candles or len(s1_candles) < 35:
                            return None
                        s1_sum = summarize_timeframe(s1_candles, stage1_iv)
                        oi_info = self._compute_and_record_oi_delta(
                            p_sym, float((pair_item.get("ticker") or {}).get("holdVol") or 0.0)
                        )
                        stage1_oi_by_symbol[p_sym] = oi_info
                        _, _, compact = score_hunter_candidate(
                            p_sym,
                            s1_sum,
                            pair_item.get("ticker") or {},
                            rule_score=float(pair_item.get("anomaly_score") or pair_item.get("auto_score") or 50.0),
                            btc_return_1h=btc_return_1h_ev,
                            oi_delta_pct=(
                                pair_item.get("oi_chg_pct")
                                if pair_item.get("oi_chg_pct") is not None
                                else (oi_info.get("oi_delta_pct") if isinstance(oi_info, dict) else None)
                            ),
                            quiet=is_quiet_market_active(rt_cfg),
                        )
                        compact["radar_triggers"] = list(pair_item.get("triggers") or [])
                        return pair_item, compact
                    except Exception as exc:
                        log.debug("Event Radar Stage-1 skipped %s: %s", p_sym, exc)
                        return None

                ev_scored_raw = await asyncio.gather(*(_score_ev_pair(p) for p in triggered_pairs))
                ev_scored = [item for item in ev_scored_raw if item is not None]
                ev_align_mode = str(rt_cfg.get("btc_alignment_mode") or "SOFT").strip().upper()
                ev_btc_bias = _btc_hunt_htf_bias(btc_candles_by_iv, profiles)
                for _, comp in ev_scored:
                    apply_btc_alignment_to_hunter(comp, ev_btc_bias, ev_align_mode)
                ev_scored.sort(key=lambda x: float(x[1].get("hunter_score") or 0.0), reverse=True)
                ev_profiles = [c for _, c in ev_scored]

                triage_llm_cfg = resolve_llm_config_for_model(db, rt_cfg.get("autopilot_triage_model_id"))
                strat_desc_map = {r.name.strip().upper(): (r.description or "") for r in db_strats_ev}
                strategy_catalog = [
                    {
                        "name": s,
                        "trade_style": profiles.get(s, {}).get("trade_style", "INTRADAY"),
                        "htf": profiles.get(s, {}).get("htf", settings.htf_interval),
                        "ltf": profiles.get(s, {}).get("ltf", settings.ltf_interval),
                        "description": strat_desc_map.get(s.strip().upper(), ""),
                    }
                    for s in _router_strategies(strategies, profiles, rt_cfg)
                ]
                ev_triage_used_ai = False
                ev_triage_error: str | None = None
                ev_routes: list[dict[str, str]] = []
                if ev_profiles:
                    if len(strategies) == 1:
                        ev_routes = [
                            {
                                "symbol": c["symbol"],
                                "strategy": strategies[0],
                                "bias": "SHORT" if c.get("ema_bias") == "BEARISH_ALIGNED" else "LONG",
                                "reason": "1 strategi aktif",
                            }
                            for c in ev_profiles
                        ]
                    else:
                        try:
                            ev_routes, _ = await triage_and_route_pairs_with_ai(
                                ev_profiles,
                                strategies=strategy_catalog,
                                max_picks=len(ev_profiles),
                                llm_config=triage_llm_cfg,
                                btc_context=_btc_alignment_triage_context(
                                    btc_market_mover_summary, ev_btc_bias, ev_align_mode
                                ),
                                risk_profile=rt_cfg["risk_profile"],
                                timeout_seconds=rt_cfg["llm_timeout_seconds"],
                                max_tokens=rt_cfg["llm_max_tokens"],
                            )
                            ev_triage_used_ai = True
                        except Exception as exc:
                            log.warning("Event Radar AI routing failed on scan #%s: %s", scan_run.id, exc)
                            ev_triage_error = str(exc)[:300]
                            ev_routes = fallback_route_hunter_candidates(
                                ev_profiles, _router_strategies(strategies, profiles, rt_cfg), len(ev_profiles)
                            )

                ev_pair_by_sym = {p["symbol"]: p for p, _ in ev_scored}
                top_pairs = []
                ev_route_records: list[dict[str, Any]] = []
                for r in ev_routes:
                    sym = r["symbol"]
                    if sym not in ev_pair_by_sym:
                        continue
                    p_copy = dict(ev_pair_by_sym[sym])
                    p_copy["routed_strategy"] = r["strategy"]
                    p_copy["ai_reason"] = r.get("reason") or ""
                    top_pairs.append(p_copy)
                    routed_strategies_by_symbol[sym] = [r["strategy"]]
                    ev_route_records.append(
                        {
                            "symbol": sym,
                            "strategy": r["strategy"],
                            "bias": r.get("bias") or "NEUTRAL",
                            "reason": r.get("reason") or "",
                            "triggers": event_triggers_by_symbol.get(sym, []),
                            "anomaly_score": p_copy.get("anomaly_score"),
                        }
                    )

                event_radar_record = {
                    "trigger_source": trigger_source,
                    "btc_shock": btc_shock_info,
                    "triggered_count": len(triggered_pairs),
                    "routed_count": len(ev_route_records),
                    "triage_used_ai": ev_triage_used_ai,
                    "triage_error": ev_triage_error,
                    "triage_model": triage_llm_cfg["model_id"],
                    "routes": ev_route_records,
                }
                scan_run.settings_snapshot = {
                    **(scan_run.settings_snapshot or {}),
                    "event_radar": event_radar_record,
                }
                log.info(
                    "AI Event Radar scan #%s (%s): triggered=%s -> routed=%s",
                    scan_run.id,
                    trigger_source,
                    [p["symbol"] for p in triggered_pairs],
                    [(r["symbol"], r["strategy"]) for r in ev_route_records],
                )
            elif rt_cfg.get("pair_selection_mode") == "CUSTOM" and not rt_cfg.get("manual_ai_routing", True):
                # Pair Manual tanpa routing: setiap pair x setiap strategi aktif (NO_TRADE memo tetap berlaku)
                selected_syms = rt_cfg.get("selected_pairs") or []
                if not selected_syms:
                    raise ValueError("Mode Custom Pairs aktif, tetapi belum ada pair yang dipilih di Settings.")
                total_contracts, top_pairs, invalid_custom = await mexc.get_selected_pairs(selected_syms)
                if invalid_custom:
                    names = ", ".join(i["symbol"] for i in invalid_custom)
                    warnings.append(f"Pair custom dilewati (tidak valid/tidak aktif): {names}")
                    log.warning("Custom pairs skipped on scan #%s: %s", scan_run.id, invalid_custom)
                if not top_pairs:
                    raise ValueError(
                        "Semua pair custom tidak valid atau tidak aktif di MEXC: "
                        + ", ".join(i["symbol"] for i in invalid_custom)
                    )
            elif rt_cfg.get("pair_selection_mode") in {"AI_AUTOPILOT", "CUSTOM"}:
                # --- AI Hunter (Wide Net) + AI Autopilot (Regime-Aware Strategy Router) ---
                # Pair Manual + Routing AI memakai jalur yang sama, tapi pool = pair pilihan user (bukan sapuan market).
                is_manual_routing = rt_cfg.get("pair_selection_mode") == "CUSTOM"
                pool_size = max(10, min(100, int(rt_cfg.get("autopilot_pool_size", settings.autopilot_pool_size))))
                max_picks = max(1, min(30, int(rt_cfg.get("autopilot_max_picks", settings.autopilot_max_picks))))
                auto_adapt_btc = bool(rt_cfg.get("autopilot_auto_adapt_btc", True))
                stage1_iv = "Min15"
                stage1_limit = 120

                # 1A. Fetch live BTC context upfront so Stage-1 has RS vs BTC and Stage-2 has BTC regime
                self._set_progress(
                    scan_run.id,
                    stage="BTC_CONTEXT",
                    stage_label="AI Autopilot: membaca regime BTC_USDT live",
                    percent=8,
                    detail="Mengambil kline BTC_USDT untuk konteks & relative strength...",
                )
                btc_req_intervals = dict(interval_limits)
                btc_req_intervals[stage1_iv] = max(btc_req_intervals.get(stage1_iv, 0), stage1_limit)
                btc_iv_items = list(btc_req_intervals.items())
                try:
                    btc_fetched = await asyncio.gather(
                        *(mexc.get_kline("BTC_USDT", interval=iv, limit=lim) for iv, lim in btc_iv_items)
                    )
                    btc_candles_by_iv = {iv: candles for (iv, _), candles in zip(btc_iv_items, btc_fetched)}
                    btc_already_fetched = True
                except Exception as exc:
                    log.debug("AI Autopilot could not fetch BTC_USDT context klines: %s", exc)

                btc_return_1h: float | None = None
                if btc_candles_by_iv.get(stage1_iv) and len(btc_candles_by_iv[stage1_iv]) >= 35:
                    try:
                        btc_s1 = summarize_timeframe(btc_candles_by_iv[stage1_iv], stage1_iv)
                        btc_return_1h = btc_s1.get("return_1h_pct")
                    except Exception:
                        btc_return_1h = None

                db_strats_all = db.query(Strategy).order_by(Strategy.id.asc()).all()
                if btc_candles_by_iv:
                    try:
                        btc_analysis = analyze_btc_market_mover(btc_candles_by_iv, ticker=None)
                        btc_market_mover_summary = build_btc_context_summary(btc_analysis)
                    except Exception as exc:
                        log.debug("AI Autopilot could not compute BTC Market Mover summary: %s", exc)

                # 1B. Stage-1 Wide-Net: fetch liquid pool and run fast 1-TF technical scoring (0 LLM tokens)
                self._set_progress(
                    scan_run.id,
                    stage="HUNTER_STAGE1",
                    stage_label=(
                        f"Pair Manual Stage-1: skor {len(rt_cfg.get('selected_pairs') or [])} pair pilihan ({stage1_iv})"
                        if is_manual_routing
                        else f"AI Hunter Stage-1: sapu {pool_size} pair ({stage1_iv})"
                    ),
                    percent=14,
                    detail="Menghitung skor teknikal cepat (0 token AI)...",
                )
                if is_manual_routing:
                    selected_syms = rt_cfg.get("selected_pairs") or []
                    if not selected_syms:
                        raise ValueError("Mode Pilih Pair Manual aktif, tetapi belum ada pair yang dipilih di Settings.")
                    total_contracts, pool_pairs, invalid_custom = await mexc.get_selected_pairs(selected_syms)
                    if invalid_custom:
                        names = ", ".join(i["symbol"] for i in invalid_custom)
                        warnings.append(f"Pair custom dilewati (tidak valid/tidak aktif): {names}")
                        log.warning("Custom pairs skipped on scan #%s: %s", scan_run.id, invalid_custom)
                    if not pool_pairs:
                        raise ValueError(
                            "Semua pair custom tidak valid atau tidak aktif di MEXC: "
                            + ", ".join(i["symbol"] for i in invalid_custom)
                        )
                    pool_size = len(pool_pairs)
                    # Semua pair pilihan user boleh dirouting (maks 30); triage boleh melewati pair tanpa setup cocok.
                    max_picks = min(30, len(pool_pairs))
                else:
                    # Mode Market Sepi: filter range 24h & bobot skor pool dilonggarkan (jalur normal tidak berubah).
                    quiet_pool_kwargs: dict[str, Any] = (
                        {"min_range_pct": rt_cfg.get("quiet_auto_min_range_pct"), "quiet": True}
                        if is_quiet_market_active(rt_cfg)
                        else {}
                    )
                    total_contracts, pool_pairs = await mexc.get_auto_pairs(
                        top_n=pool_size,
                        min_quote_volume=rt_cfg["auto_pair_min_volume"],
                        **quiet_pool_kwargs,
                    )
                    if not pool_pairs:
                        raise ValueError(
                            "Mode AI Hunter + Autopilot tidak menemukan pair yang memenuhi batas likuiditas saat ini."
                        )

                async def _score_one_stage1(pair_item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
                    p_sym = pair_item["symbol"]
                    try:
                        if p_sym == "BTC_USDT" and btc_candles_by_iv.get(stage1_iv):
                            s1_candles = btc_candles_by_iv[stage1_iv]
                        else:
                            s1_candles = await mexc.get_kline(p_sym, interval=stage1_iv, limit=stage1_limit)
                        if not s1_candles or len(s1_candles) < 35:
                            return None
                        s1_sum = summarize_timeframe(s1_candles, stage1_iv)
                        oi_info = self._compute_and_record_oi_delta(
                            p_sym, float((pair_item.get("ticker") or {}).get("holdVol") or 0.0)
                        )
                        stage1_oi_by_symbol[p_sym] = oi_info
                        _, _, compact = score_hunter_candidate(
                            p_sym,
                            s1_sum,
                            pair_item.get("ticker") or {},
                            rule_score=float(pair_item.get("auto_score") or 0.0),
                            btc_return_1h=btc_return_1h,
                            oi_delta_pct=(oi_info.get("oi_delta_pct") if isinstance(oi_info, dict) else None),
                            quiet=is_quiet_market_active(rt_cfg),
                        )
                        return pair_item, compact
                    except Exception as exc:
                        log.debug("AI Hunter Stage-1 skipped %s: %s", p_sym, exc)
                        return None

                s1_results = await asyncio.gather(*(_score_one_stage1(p) for p in pool_pairs))
                scored_pairs: list[tuple[dict[str, Any], dict[str, Any]]] = [
                    item for item in s1_results if item is not None
                ]
                align_mode = str(rt_cfg.get("btc_alignment_mode") or "SOFT").strip().upper()
                btc_hunt_bias = _btc_hunt_htf_bias(btc_candles_by_iv, profiles)
                for _, comp in scored_pairs:
                    apply_btc_alignment_to_hunter(comp, btc_hunt_bias, align_mode)
                scored_pairs.sort(key=lambda x: float(x[1].get("hunter_score") or 0.0), reverse=True)
                triage_pool = scored_pairs[: (min(30, len(scored_pairs)) if is_manual_routing else min(25, len(scored_pairs)))]
                triage_profiles = [c for _, c in triage_pool]

                # 1C. Stage-2 AI Batch Triage & Strategy Router (1 single compact LLM call)
                triage_llm_cfg = resolve_llm_config_for_model(db, rt_cfg.get("autopilot_triage_model_id"))
                self._set_progress(
                    scan_run.id,
                    stage="AUTOPILOT_TRIAGE",
                    stage_label=f"AI Autopilot Stage-2: triage & routing ({len(triage_profiles)} kandidat)",
                    percent=28,
                    detail=f"Memetakan Top {max_picks} pair ke strategi terbaik via {triage_llm_cfg['model_id']}...",
                )
                strat_desc_map = {r.name.strip().upper(): (r.description or "") for r in db_strats_all}
                strategy_catalog = [
                    {
                        "name": s,
                        "trade_style": profiles.get(s, {}).get("trade_style", "INTRADAY"),
                        "htf": profiles.get(s, {}).get("htf", settings.htf_interval),
                        "ltf": profiles.get(s, {}).get("ltf", settings.ltf_interval),
                        "description": strat_desc_map.get(s.strip().upper(), ""),
                    }
                    for s in _router_strategies(strategies, profiles, rt_cfg)
                ]
                triage_used_ai = False
                triage_error: str | None = None
                routes: list[dict[str, str]] = []
                if triage_profiles:
                    try:
                        routes, _raw_triage = await triage_and_route_pairs_with_ai(
                            triage_profiles,
                            strategies=strategy_catalog,
                            max_picks=max_picks,
                            llm_config=triage_llm_cfg,
                            btc_context=_btc_alignment_triage_context(
                                btc_market_mover_summary if auto_adapt_btc else None,
                                btc_hunt_bias,
                                align_mode,
                            ),
                            risk_profile=rt_cfg["risk_profile"],
                            timeout_seconds=rt_cfg["llm_timeout_seconds"],
                            max_tokens=rt_cfg["llm_max_tokens"],
                        )
                        triage_used_ai = True
                    except Exception as exc:
                        log.warning("AI Autopilot triage failed on scan #%s, using deterministic router: %s", scan_run.id, exc)
                        triage_error = str(exc)[:300]
                        warnings.append(f"Triage AI Autopilot gagal ({triage_error[:140]}); memakai router aturan otomatis.")
                        routes = fallback_route_hunter_candidates(
                            triage_profiles, _router_strategies(strategies, profiles, rt_cfg), max_picks
                        )

                pair_by_sym = {p["symbol"]: p for p, _ in scored_pairs}
                score_by_sym = {c["symbol"]: c for _, c in scored_pairs}
                top_pairs = []
                route_records: list[dict[str, Any]] = []
                for r in routes:
                    sym = r["symbol"]
                    if sym not in pair_by_sym:
                        continue
                    p_copy = dict(pair_by_sym[sym])
                    p_copy["ai_reason"] = r.get("reason") or ""
                    p_copy["routed_strategy"] = r["strategy"]
                    p_copy["routed_bias"] = r.get("bias") or "NEUTRAL"
                    top_pairs.append(p_copy)
                    routed_strategies_by_symbol[sym] = [r["strategy"]]
                    route_records.append({
                        "symbol": sym,
                        "strategy": r["strategy"],
                        "bias": r.get("bias") or "NEUTRAL",
                        "reason": r.get("reason") or "",
                        "hunter_score": (score_by_sym.get(sym) or {}).get("hunter_score"),
                        "tags": (score_by_sym.get(sym) or {}).get("tags") or [],
                    })

                if is_manual_routing:
                    # Catat pair manual yang tidak dipilih triage agar user tahu kenapa pair itu tidak dianalisa
                    routed_syms = {r["symbol"] for r in route_records}
                    for p_item in pool_pairs:
                        p_sym = p_item["symbol"]
                        if p_sym in routed_syms:
                            continue
                        comp = score_by_sym.get(p_sym)
                        reason = (
                            "[MANUAL ROUTER] Triage tidak menemukan strategi yang cocok saat ini"
                            + (f" (hunter score {comp.get('hunter_score')}, BTC {comp.get('btc_alignment', '-')})" if comp else " (data candle Min15 kurang)")
                        )
                        db.add(
                            ScanEvaluation(
                                scan_run_id=scan_run.id,
                                symbol=p_sym,
                                strategy_used="ROUTER",
                                raw_decision="SKIPPED",
                                rejection_reason=reason[:255],
                                confidence=None,
                            )
                        )

                naive_calls = len(pool_pairs) * len(strategies)
                routed_calls = len(route_records) + (1 if triage_used_ai else 0)
                autopilot_record = {
                    "source": "MANUAL_PAIRS" if is_manual_routing else "HUNTER_POOL",
                    "pool_requested": pool_size,
                    "pool_fetched": len(pool_pairs),
                    "stage1_scored": len(scored_pairs),
                    "triage_candidates_sent": len(triage_profiles),
                    "max_picks": max_picks,
                    "triage_used_ai": triage_used_ai,
                    "triage_error": triage_error,
                    "triage_provider": triage_llm_cfg["provider"],
                    "triage_model": triage_llm_cfg["model_id"],
                    "deep_model": llm_cfg["model_id"],
                    "btc_auto_adapt": auto_adapt_btc,
                    "btc_regime": (btc_market_mover_summary or {}).get("overall_regime"),
                    "btc_bias": (btc_market_mover_summary or {}).get("overall_bias"),
                    "btc_alignment_mode": align_mode,
                    "btc_htf_bias": btc_hunt_bias,
                    "routes": route_records,
                    "estimated_calls_saved": max(0, naive_calls - routed_calls),
                }
                scan_run.settings_snapshot = {
                    **(scan_run.settings_snapshot or {}),
                    "ai_autopilot": autopilot_record,
                }
                log.info(
                    "AI Autopilot scan #%s: pool=%s -> scored=%s -> routed=%s (triage_ai=%s, model=%s, est_saved=%s calls)",
                    scan_run.id,
                    len(pool_pairs),
                    len(scored_pairs),
                    len(route_records),
                    triage_used_ai,
                    triage_llm_cfg["model_id"],
                    autopilot_record["estimated_calls_saved"],
                )
            else:
                get_top_kwargs: dict[str, Any] = {
                    "top_n": top_n,
                    "min_quote_volume": rt_cfg["min_24h_quote_volume"],
                }
                if "max_quote_volume" in inspect.signature(mexc.get_top_pairs).parameters:
                    get_top_kwargs["max_quote_volume"] = rt_cfg["max_24h_quote_volume"]
                total_contracts, top_pairs = await mexc.get_top_pairs(**get_top_kwargs)
            timings["fetch_pairs_s"] = round(time.perf_counter() - t, 3)

            scan_run.total_contracts = total_contracts
            scan_run.top_pairs_count = len(top_pairs)
            db.commit()

            # ---- Stage 2: BTC_USDT market context (fetched once, reused if BTC is also in top pairs) ----
            t = time.perf_counter()
            if not btc_already_fetched:
                btc_ticker: dict[str, Any] | None = None
                for pair in top_pairs:
                    if pair.get("symbol") == "BTC_USDT":
                        btc_ticker = pair.get("ticker")
                        break
                self._set_progress(
                    scan_run.id,
                    stage="BTC_CONTEXT",
                    stage_label="Menganalisis konteks BTC_USDT",
                    percent=10,
                    detail="Membaca struktur HTF/LTF BTC_USDT...",
                )
                try:
                    btc_fetched = await asyncio.gather(
                        *(mexc.get_kline("BTC_USDT", interval=iv, limit=lim) for iv, lim in unique_intervals)
                    )
                    btc_candles_by_iv = {iv: candles for (iv, _), candles in zip(unique_intervals, btc_fetched)}
                except Exception as exc:
                    log.debug("Could not fetch BTC_USDT context klines: %s", exc)

                if btc_candles_by_iv:
                    try:
                        btc_analysis = analyze_btc_market_mover(btc_candles_by_iv, ticker=btc_ticker)
                        btc_market_mover_summary = build_btc_context_summary(btc_analysis)
                    except Exception as exc:
                        log.debug("Could not compute BTC Market Mover summary: %s", exc)
            timings["btc_context_s"] = round(time.perf_counter() - t, 3)

            # ---- Stage 3: streaming fetch -> prefilter -> prescreen -> AI ----
            total_pairs_n = len(top_pairs)
            queue: asyncio.Queue[Optional[tuple[dict[str, Any], str]]] = asyncio.Queue()
            prompt_map = load_strategy_prompts_map(db, strategies)
            # BTC Desk B1: snapshot Regime Engine terbaru (dibaca sekali per scan). Hanya dipakai validator bila
            # `btc_filter_source` = REGIME, dan selalu dicatat sebagai pembanding bayangan. Tidak masuk prompt AI.
            try:
                btc_regime_snap = load_latest_regime(db)
            except Exception as exc:
                log.debug("Could not load BTC regime snapshot: %s", exc)
                btc_regime_snap = None
            prompt_versions = {
                k: hashlib.sha256(f"{v}\n::{ANALYZER_PROMPT_VERSION}".encode("utf-8")).hexdigest()[:8]
                for k, v in prompt_map.items()
            }
            ai_params = inspect.signature(analyze_market_snapshot).parameters
            accepts_system_prompt = "system_prompt" in ai_params
            accepts_max_tokens = "max_tokens" in ai_params
            accepts_min_conf = "min_confidence" in ai_params
            accepts_risk_profile = "risk_profile" in ai_params
            accepts_client = "client" in ai_params

            kline_done = 0
            enqueued = 0
            ai_done = 0
            prefilter_cpu_s = 0.0
            save_cpu_s = 0.0
            prescreen_skipped = 0
            ai_analyzed_count = 0
            setups_created = 0
            uncommitted = 0
            ai_errors: list[str] = []
            passed_symbols: set[str] = set()
            snapshot_cache: dict[tuple[str, str, str, bool], tuple[bool, str, dict[str, Any] | None]] = {}
            prefilter_params = inspect.signature(prefilter_and_build_snapshot).parameters
            prefilter_accepts_is_scalp = "is_scalp" in prefilter_params
            prefilter_accepts_oi_delta = "oi_delta" in prefilter_params
            btc_context_cache: dict[tuple[str, str], dict[str, Any] | None] = {}
            depth_cache: dict[str, dict[str, Any] | None] = {}
            commit_batch_size = 10
            no_trade_memo_skipped = 0
            active_setup_skipped = 0
            # NO_TRADE memo: routed modes + Pair Manual (pasangan symbol+strategi yang sama, candle LTF belum close)
            memo_active = bool(getattr(settings, "no_trade_memo_enabled", True)) and (
                bool(routed_strategies_by_symbol) or rt_cfg.get("pair_selection_mode") == "CUSTOM"
            )
            memo_bucket_by_key: dict[tuple[str, str], tuple[str, int]] = {}
            if memo_active:
                self._prune_no_trade_memo()
            # Pre-LLM skip: an active setup on the same symbol+strategy guarantees the validator rejects
            # any LONG/SHORT (same side = duplicate, opposite side = conflict), so don't spend tokens on it.
            active_setup_by_key: dict[tuple[str, str], int] = {}
            stage3_syms = [p["symbol"] for p in top_pairs]
            if stage3_syms:
                for a_id, a_sym, a_strat in (
                    db.query(TradeSetup.id, TradeSetup.symbol, TradeSetup.strategy_used)
                    .filter(
                        TradeSetup.symbol.in_(stage3_syms),
                        TradeSetup.status.in_(ACTIVE_SETUP_STATUSES),
                    )
                    .all()
                ):
                    active_setup_by_key.setdefault((a_sym, (a_strat or "").strip().upper()), a_id)
            self._set_progress(
                scan_run.id,
                stage="FETCH_KLINES",
                stage_label="Fetch klines, pre-filter & prescreen (streaming ke AI)",
                percent=12,
                detail=f"0/{total_pairs_n} pair",
                done=0,
                total=total_pairs_n,
            )

            def persist_ai_result(
                snap: dict[str, Any],
                strat: str,
                decision: Any,
                err: Optional[Exception],
                critic_result: Optional[dict[str, Any]] = None,
            ) -> None:
                """Validate one AI result and stage it in the DB (sync, no awaits => safe on shared session)."""
                nonlocal ai_analyzed_count, setups_created, uncommitted
                sym = snap["symbol"]
                if err is not None or decision is None:
                    err_str = (str(err).strip() or type(err).__name__) if err is not None else "Empty AI decision"
                    ai_errors.append(f"{sym} ({strat}): {err_str}")
                    db.add(
                        ScanEvaluation(
                            scan_run_id=scan_run.id,
                            symbol=sym,
                            strategy_used=strat,
                            raw_decision="ERROR",
                            rejection_reason=err_str[:255],
                            confidence=None,
                        )
                    )
                else:
                    ai_analyzed_count += 1
                    is_valid, normalized, reason = validate_and_guard_setup(
                        decision,
                        db=db,
                        min_confidence=rt_cfg["min_confidence"],
                        snapshot=snap,
                        risk_profile=rt_cfg["risk_profile"],
                        min_rr_override=profiles.get(strat, {}).get("min_rr"),
                        btc_regime=btc_regime_snap,
                    )
                    if (
                        is_valid
                        and critic_result
                        and critic_result.get("verdict") == "REJECT"
                        and critic_result.get("mode") == "BLOCK"
                    ):
                        is_valid = False
                        flags_txt = "; ".join(critic_result.get("risk_flags") or [])
                        critic_reason = critic_result.get("reason") or flags_txt or "Ditolak oleh AI Critic"
                        reason = f"[AI CRITIC] {critic_reason}"
                    try:
                        record_gate_shadow(
                            db,
                            scan_run_id=scan_run.id,
                            symbol=sym,
                            strategy=strat,
                            decision=decision.decision,
                            confidence=int(decision.confidence or 0),
                            snap_btc=((snap or {}).get("market_context") or {}).get("btc"),
                            regime_snap=btc_regime_snap,
                            rt_cfg=rt_cfg,
                            final_valid=is_valid,
                            final_reason=reason,
                        )
                    except Exception as exc:
                        log.debug("BTC gate shadow log skipped for %s: %s", sym, exc)
                    if not is_valid:
                        db.add(
                            ScanEvaluation(
                                scan_run_id=scan_run.id,
                                symbol=sym,
                                strategy_used=strat,
                                raw_decision=decision.decision,
                                rejection_reason=reason[:255],
                                confidence=decision.confidence,
                            )
                        )
                    else:
                        now = utcnow()
                        strat_expiry_hours = profiles.get(strat, {}).get("expiry_hours", settings.setup_expiry_hours)
                        ai_payload_dict: dict[str, Any] = {
                            **normalized.model_dump(),
                            "prompt_version": prompt_versions.get(strat.strip().upper()),
                        }
                        if critic_result is not None:
                            ai_payload_dict["ai_critic"] = critic_result
                        ai_payload_dict["scan_profile"] = "QUIET" if is_quiet_market_active(rt_cfg) else "NORMAL"
                        new_setup = TradeSetup(
                            scan_run_id=scan_run.id,
                            symbol=normalized.symbol,
                            strategy_used=normalized.strategy_used,
                            decision=normalized.decision,
                            market_regime=normalized.market_regime,
                            entry_type=normalized.entry_type,
                            entry_price=Decimal(f"{normalized.entry_price:.8f}"),
                            stop_loss=Decimal(f"{normalized.stop_loss:.8f}"),
                            take_profit=Decimal(f"{normalized.take_profit:.8f}"),
                            risk_reward_ratio=Decimal(f"{normalized.risk_reward_ratio:.4f}"),
                            confidence=normalized.confidence,
                            llm_provider=llm_cfg["provider"],
                            llm_model=llm_cfg["model_id"],
                            invalidation_reason=normalized.invalidation_reason,
                            invalidation_price=(
                                Decimal(f"{normalized.invalidation_price:.8f}")
                                if normalized.invalidation_price is not None and normalized.invalidation_price > 0
                                else None
                            ),
                            rationale=normalized.rationale,
                            status="OPEN",
                            status_history=[
                                {
                                    "at": now.isoformat(),
                                    "event": "CREATED",
                                    "status": "OPEN",
                                    "price": float(normalized.entry_price),
                                    "stop_loss": float(normalized.stop_loss),
                                    "take_profit": float(normalized.take_profit),
                                    "note": (
                                        f"Setup dibuat oleh sistem (AI {normalized.entry_type}) — "
                                        f"Entry: {float(normalized.entry_price):g}, "
                                        f"SL: {float(normalized.stop_loss):g}, "
                                        f"TP: {float(normalized.take_profit):g}"
                                    ),
                                }
                            ],
                            expires_at=now + timedelta(hours=int(strat_expiry_hours)),
                            features_snapshot=snap,
                            ai_payload=ai_payload_dict,
                        )
                        db.add(new_setup)
                        # Flush so the duplicate/conflict guard sees this setup for later results.
                        db.flush()
                        setups_created += 1
                        ticker_info = snap.get("ticker") if isinstance(snap, dict) else {}
                        cur_px = None
                        spread_pct = None
                        if isinstance(ticker_info, dict):
                            lp = ticker_info.get("lastPrice") or snap.get("current_price")
                            if lp is not None:
                                cur_px = float(lp)
                            bid1 = ticker_info.get("bid1")
                            ask1 = ticker_info.get("ask1")
                            if bid1 and ask1 and float(bid1) > 0:
                                spread_pct = ((float(ask1) - float(bid1)) / float(bid1)) * 100.0
                        created_ref = (new_setup, cur_px, spread_pct)
                        ws_manager.broadcast_from_sync(
                            "setup_created",
                            {
                                "scan_run_id": scan_run.id,
                                "symbol": normalized.symbol or snap.get("symbol"),
                                "strategy": strat,
                                "decision": normalized.decision,
                            },
                        )
                        created_sym = str(normalized.symbol or snap.get("symbol") or "")
                        emit_agent_event(
                            "analyzer",
                            "SUCCESS",
                            f"Setup {normalized.decision} {created_sym} ({normalized.confidence}%)",
                            symbol=created_sym,
                            detail=f"{normalized.strategy_used or strat} • R:R {float(normalized.risk_reward_ratio):.2f}",
                            handoff_to="entry_agent",
                            handoff_label=f"Setup {normalized.decision}",
                        )
                        schedule_telegram_notification(
                            notify_new_setup(
                                rt_cfg,
                                {
                                    "symbol": normalized.symbol or snap.get("symbol"),
                                    "strategy_used": normalized.strategy_used or strat,
                                    "decision": normalized.decision,
                                    "entry_type": normalized.entry_type,
                                    "entry_price": float(normalized.entry_price),
                                    "stop_loss": float(normalized.stop_loss),
                                    "take_profit": float(normalized.take_profit),
                                    "risk_reward_ratio": float(normalized.risk_reward_ratio),
                                    "confidence": normalized.confidence,
                                    "rationale": normalized.rationale,
                                    "pair_selection_mode": rt_cfg.get("pair_selection_mode"),
                                    "quiet_market_mode": is_quiet_market_active(rt_cfg),
                                    "ai_critic": critic_result,
                                    "event_triggers": event_triggers_by_symbol.get(
                                        normalized.symbol or snap.get("symbol") or "", []
                                    ),
                                },
                            )
                        )

                if memo_active:
                    memo_key = (sym, strat.strip().upper())
                    if (
                        err is None
                        and decision is not None
                        and decision.decision == "NO_TRADE"
                        and memo_key in memo_bucket_by_key
                    ):
                        self._no_trade_memo[memo_key] = memo_bucket_by_key[memo_key]
                    else:
                        self._no_trade_memo.pop(memo_key, None)

                uncommitted += 1
                if uncommitted >= commit_batch_size:
                    db.commit()
                    uncommitted = 0
                return locals().get("created_ref")

            async def run_one_ai(snap: dict[str, Any], strat: str) -> None:
                nonlocal ai_done, save_cpu_s
                critic_result: Optional[dict[str, Any]] = None
                try:
                    kwargs: dict[str, Any] = {
                        "snapshot": snap,
                        "strategy": strat,
                        "llm_config": llm_cfg,
                        "timeout_seconds": rt_cfg["llm_timeout_seconds"],
                    }
                    if accepts_client:
                        kwargs["client"] = llm_client
                    if accepts_max_tokens:
                        kwargs["max_tokens"] = rt_cfg["llm_max_tokens"]
                    if accepts_min_conf:
                        kwargs["min_confidence"] = rt_cfg["min_confidence"]
                    if accepts_risk_profile:
                        kwargs["risk_profile"] = rt_cfg["risk_profile"]
                    if accepts_system_prompt:
                        kwargs["system_prompt"] = prompt_map.get(strat.strip().upper())
                    decision, _raw_resp = await analyze_market_snapshot(**kwargs)
                    ai_exc: Optional[Exception] = None
                    if (
                        rt_cfg.get("ai_critic_enabled")
                        and decision is not None
                        and decision.decision in ("LONG", "SHORT")
                        and decision.confidence >= rt_cfg["min_confidence"]
                    ):
                        # Critic runs only on setups the deterministic validator would keep, and judges the
                        # FINAL levels (TP cap / SL buffer applied). DB-dependent checks happen at persist time.
                        pre_ok, pre_norm, _pre_reason = validate_and_guard_setup(
                            decision,
                            min_confidence=rt_cfg["min_confidence"],
                            snapshot=snap,
                            risk_profile=rt_cfg["risk_profile"],
                            min_rr_override=profiles.get(strat, {}).get("min_rr"),
                            runtime_cfg=rt_cfg,
                            btc_regime=btc_regime_snap,
                        )
                        if pre_ok:
                            critic_result = await critique_trade_setup(
                                snap,
                                pre_norm,
                                llm_cfg,
                                client=llm_client,
                                timeout_seconds=rt_cfg["llm_timeout_seconds"],
                                max_tokens=rt_cfg["llm_max_tokens"],
                                risk_profile=rt_cfg["risk_profile"],
                            )
                            critic_result["mode"] = rt_cfg.get("ai_critic_mode", settings.ai_critic_mode)
                except Exception as exc:
                    decision, ai_exc = None, exc

                t_save0 = time.perf_counter()
                created_ref = None
                try:
                    created_ref = persist_ai_result(snap, strat, decision, ai_exc, critic_result=critic_result)
                except Exception as exc:
                    # A DB/validation failure on one result must not kill the worker or lose other results.
                    log.exception("Failed persisting AI result %s (%s): %s", snap.get("symbol"), strat, exc)
                    db.rollback()
                    ai_errors.append(f"{snap.get('symbol')} ({strat}): gagal menyimpan hasil: {exc}")
                finally:
                    save_cpu_s += time.perf_counter() - t_save0
                    ai_done += 1
                    pct = 50 + int((ai_done / max(1, enqueued)) * 42) if enqueued else 50
                    self._set_progress(
                        scan_run.id,
                        stage="AI_ANALYSIS",
                        stage_label="Analisis setup oleh AI",
                        percent=min(92, pct),
                        detail=f"{ai_done}/{enqueued} selesai ({snap.get('symbol')} • {strat})",
                        done=ai_done,
                        total=enqueued,
                        current_symbol=snap.get("symbol"),
                    )
                if created_ref is not None:
                    created_setup, cur_px, spread_pct = created_ref
                    try:
                        from ..automation.entry_agent import approve_and_route_setup

                        await approve_and_route_setup(
                            db,
                            created_setup,
                            current_price=cur_px,
                            spread_pct=spread_pct,
                            client=llm_client,
                        )
                    except Exception as auto_exc:
                        log.warning(
                            "Automation approve_and_route_setup failed for %s: %s",
                            created_setup.symbol,
                            auto_exc,
                        )

            async def ai_worker() -> None:
                while True:
                    item = await queue.get()
                    try:
                        if item is None:
                            return
                        await run_one_ai(*item)
                    finally:
                        queue.task_done()

            async def fetch_and_screen_pair(pair: dict[str, Any]) -> None:
                nonlocal kline_done, enqueued, prefilter_cpu_s, prescreen_skipped, no_trade_memo_skipped, active_setup_skipped
                sym = pair["symbol"]
                pair_strategies = routed_strategies_by_symbol.get(sym) or strategies
                if routed_strategies_by_symbol:
                    pair_iv_limits: dict[str, int] = {}
                    for p_strat in pair_strategies:
                        p_prof = profiles.get(p_strat) or {
                            "htf": settings.htf_interval,
                            "ltf": settings.ltf_interval,
                            "kline_limit": settings.kline_limit,
                        }
                        for iv in (p_prof["htf"], p_prof["ltf"]):
                            pair_iv_limits[iv] = max(pair_iv_limits.get(iv, 0), int(p_prof["kline_limit"]))
                        m_iv = _MACRO_TF_MAP.get(p_prof["htf"])
                        if m_iv:
                            pair_iv_limits[m_iv] = max(pair_iv_limits.get(m_iv, 0), 120)
                    pair_intervals = list(pair_iv_limits.items())
                else:
                    pair_intervals = unique_intervals

                try:
                    if sym == "BTC_USDT" and btc_candles_by_iv:
                        candles_by_iv = btc_candles_by_iv
                    else:
                        fetched = await asyncio.gather(
                            *(mexc.get_kline(sym, interval=iv, limit=lim) for iv, lim in pair_intervals)
                        )
                        candles_by_iv = {iv: c for (iv, _), c in zip(pair_intervals, fetched)}
                except Exception as exc:
                    log.warning("Failed fetching kline pair %s: %s", sym, exc)
                    kline_done += 1
                    return

                kline_done += 1
                self._set_progress(
                    scan_run.id,
                    stage="FETCH_KLINES",
                    stage_label="Fetch klines, pre-filter & prescreen (streaming ke AI)",
                    percent=12 + int((kline_done / max(1, total_pairs_n)) * 30),
                    detail=f"{kline_done}/{total_pairs_n} pair ({sym}) • antre AI: {enqueued}",
                    done=kline_done,
                    total=total_pairs_n,
                    current_symbol=sym,
                )

                t0 = time.perf_counter()
                if sym in stage1_oi_by_symbol:
                    oi_delta_info = stage1_oi_by_symbol[sym]
                else:
                    oi_delta_info = self._compute_and_record_oi_delta(
                        sym, float((pair.get("ticker") or {}).get("holdVol") or 0.0)
                    )
                for strat in pair_strategies:
                    prof = profiles[strat]
                    strat_key = (sym, strat.strip().upper())
                    active_id = active_setup_by_key.get(strat_key)
                    if active_id is not None:
                        active_setup_skipped += 1
                        db.add(
                            ScanEvaluation(
                                scan_run_id=scan_run.id,
                                symbol=sym,
                                strategy_used=strat,
                                raw_decision="SKIPPED",
                                rejection_reason=(
                                    f"[ACTIVE SETUP] Setup aktif #{active_id} untuk {sym} ({strat}) masih berjalan"
                                )[:255],
                                confidence=None,
                            )
                        )
                        continue
                    if memo_active:
                        cur_bucket = (prof["ltf"], self._ltf_candle_bucket(prof["ltf"]))
                        if self._no_trade_memo.get(strat_key) == cur_bucket:
                            no_trade_memo_skipped += 1
                            db.add(
                                ScanEvaluation(
                                    scan_run_id=scan_run.id,
                                    symbol=sym,
                                    strategy_used=strat,
                                    raw_decision="SKIPPED",
                                    rejection_reason=(
                                        f"[NO_TRADE MEMO] Candle {prof['ltf']} belum close sejak analisa NO_TRADE terakhir"
                                    )[:255],
                                    confidence=None,
                                )
                            )
                            continue
                        memo_bucket_by_key[strat_key] = cur_bucket
                    tf_key = (prof["htf"], prof["ltf"])
                    if tf_key not in btc_context_cache:
                        btc_htf = _summarize_btc_tf(btc_candles_by_iv.get(prof["htf"], []), prof["htf"])
                        btc_ltf = _summarize_btc_tf(btc_candles_by_iv.get(prof["ltf"], []), prof["ltf"])
                        btc_context_cache[tf_key] = (
                            {"btc": {"htf": btc_htf, "ltf": btc_ltf}} if (btc_htf or btc_ltf) else None
                        )
                    strat_is_scalp = (
                        str(prof.get("trade_style") or "").upper() == "SCALP"
                        or "SCALP" in strat.upper()
                        or INTERVAL_SECONDS_MAP.get(prof["ltf"], 900) <= 300
                    )
                    cache_key = (sym, prof["htf"], prof["ltf"], strat_is_scalp)
                    if cache_key not in snapshot_cache:
                        eff_min_atr, eff_max_atr = _scale_atr_bounds(
                            rt_cfg["min_atr_pct"], rt_cfg["max_atr_pct"], prof["ltf"]
                        )
                        pf_kwargs: dict[str, Any] = {
                            "symbol": sym,
                            "ticker": pair["ticker"],
                            "htf_candles": candles_by_iv.get(prof["htf"], []),
                            "ltf_candles": candles_by_iv.get(prof["ltf"], []),
                            "min_atr_pct": eff_min_atr,
                            "max_atr_pct": eff_max_atr,
                            "htf_interval": prof["htf"],
                            "ltf_interval": prof["ltf"],
                            "contract": pair.get("contract"),
                            "market_context": btc_context_cache[tf_key],
                        }
                        if prefilter_accepts_is_scalp:
                            pf_kwargs["is_scalp"] = strat_is_scalp
                        if prefilter_accepts_oi_delta and oi_delta_info is not None:
                            pf_kwargs["oi_delta"] = oi_delta_info
                        ok, reason, snap = prefilter_and_build_snapshot(**pf_kwargs)
                        snapshot_cache[cache_key] = (ok, reason, snap)
                        if not ok:
                            db.add(
                                ScanEvaluation(
                                    scan_run_id=scan_run.id,
                                    symbol=sym,
                                    strategy_used="PREFILTER",
                                    raw_decision="SKIPPED",
                                    rejection_reason=f"[{prof['htf']}/{prof['ltf']}] {reason}"[:255],
                                    confidence=None,
                                )
                            )
                    ok, _, snap = snapshot_cache[cache_key]
                    if not ok or snap is None:
                        continue
                    passed_symbols.add(sym)

                    macro_iv = _MACRO_TF_MAP.get(prof["htf"])
                    if macro_iv and "macro_tf" not in snap:
                        macro_sum = _summarize_macro_tf(candles_by_iv.get(macro_iv, []), macro_iv)
                        if macro_sum is not None:
                            snap["macro_tf"] = macro_sum

                    if settings.prescreen_enabled:
                        pass_ps, ps_reason = prescreen_for_strategy(
                            strat, snap["htf_1h"], snap["ltf_15m"], rt_cfg["risk_profile"]
                        )
                        if not pass_ps:
                            prescreen_skipped += 1
                            db.add(
                                ScanEvaluation(
                                    scan_run_id=scan_run.id,
                                    symbol=sym,
                                    strategy_used=strat,
                                    raw_decision="SKIPPED",
                                    rejection_reason=f"[PRESCREEN] {ps_reason}"[:255],
                                    confidence=None,
                                )
                            )
                            continue

                    # Fetch orderbook depth once per surviving symbol (best-effort, non-blocking on error)
                    if sym not in depth_cache:
                        raw_depth = await mexc.get_depth(sym, limit=20)
                        last_p = float((pair.get("ticker") or {}).get("lastPrice") or 0.0)
                        depth_cache[sym] = summarize_orderbook(raw_depth, last_price=last_p)
                    if depth_cache[sym] is not None and "orderbook" not in snap:
                        snap["orderbook"] = depth_cache[sym]

                    enqueued += 1
                    queue.put_nowait((snap, strat))
                prefilter_cpu_s += time.perf_counter() - t0

            n_workers = max(1, int(rt_cfg["llm_max_concurrency"]))
            t_stream = time.perf_counter()
            eff_timeout = rt_cfg["llm_timeout_seconds"]
            async with httpx.AsyncClient(timeout=httpx.Timeout(eff_timeout)) as llm_client:
                workers = [asyncio.create_task(ai_worker()) for _ in range(n_workers)]
                producer_results = await asyncio.gather(
                    *(fetch_and_screen_pair(p) for p in top_pairs),
                    return_exceptions=True,
                )
                for res in producer_results:
                    if isinstance(res, Exception):
                        log.warning("Pair producer error: %s", res)
                t_producers_done = time.perf_counter()
                timings["fetch_prefilter_s"] = round(t_producers_done - t_stream, 3)

                for _ in workers:
                    queue.put_nowait(None)
                await asyncio.gather(*workers)
                
            # Final commit for remaining buffered items
            db.commit()
            
            # Time AI kept running after the last pair was fetched (the non-overlapped tail)
            timings["ai_tail_s"] = round(time.perf_counter() - t_producers_done, 3)
            timings["stream_total_s"] = round(time.perf_counter() - t_stream, 3)
            timings["prefilter_cpu_s"] = round(prefilter_cpu_s, 3)
            timings["save_s"] = round(save_cpu_s, 3)
            timings["save_cpu_s"] = round(save_cpu_s, 3)
            timings["ai_workers"] = n_workers

        if enqueued == 0 and not passed_symbols:
            log.info("Scan #%s: no pair passed prefilter", scan_run.id)

        # ---- Stage 4: results were validated & persisted incrementally by the AI workers ----
        self._set_progress(
            scan_run.id,
            stage="SAVING",
            stage_label="Finalisasi hasil scan",
            percent=95,
            detail=f"{ai_analyzed_count} hasil AI tersimpan, {setups_created} setup dibuat",
        )

        timings["total_s"] = round(time.perf_counter() - cycle_start, 3)
        log.info("Scan #%s stage timings: %s", scan_run.id, timings)

        scan_run.ai_analyzed_count = ai_analyzed_count
        scan_run.setups_created_count = setups_created
        if enqueued and ai_analyzed_count == 0 and ai_errors:
            raise RuntimeError(f"Semua panggilan AI gagal ({len(ai_errors)}/{enqueued}). Contoh: {ai_errors[0]}")
        if ai_errors:
            warnings.append(f"Sebagian AI gagal ({len(ai_errors)}/{enqueued}): {ai_errors[0]}")
        scan_run.error_message = " | ".join(warnings)[:2000] if warnings else None

        snap_copy = dict(scan_run.settings_snapshot or {})
        snap_copy["stage_timings"] = timings
        snap_copy["prescreen_skipped"] = prescreen_skipped
        snap_copy["no_trade_memo_skipped"] = no_trade_memo_skipped
        snap_copy["active_setup_skipped"] = active_setup_skipped
        snap_copy["invalid_custom_pairs"] = invalid_custom
        scan_run.settings_snapshot = snap_copy
        db.commit()

        return {
            "scan_run_id": scan_run.id,
            "status": "COMPLETED",
            "llm_provider": llm_cfg["provider"],
            "llm_model": llm_cfg["model_id"],
            "total_contracts": total_contracts,
            "top_pairs": len(top_pairs),
            "prefiltered_pairs": len(passed_symbols),
            "prescreen_skipped": prescreen_skipped,
            "no_trade_memo_skipped": no_trade_memo_skipped,
            "active_setup_skipped": active_setup_skipped,
            "ai_analyzed": ai_analyzed_count,
            "ai_errors": len(ai_errors),
            "setups_created": setups_created,
            "invalid_custom_pairs": [i["symbol"] for i in invalid_custom],
            "stage_timings": timings,
            "warning": scan_run.error_message,
            "btc_market_mover": btc_market_mover_summary,
            "ai_autopilot": autopilot_record,
            "event_radar": event_radar_record,
        }


scan_pipeline = ScanPipeline()
