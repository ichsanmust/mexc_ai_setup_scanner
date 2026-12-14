"""FastAPI dashboard application, REST APIs, and background scheduler lifespan."""

import asyncio
from contextlib import asynccontextmanager, suppress
import csv
from datetime import datetime, timedelta
from decimal import Decimal
import io
import json
import logging
import time
from typing import Any, Optional
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from sqlalchemy import asc, case, desc, func, inspect, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from ..ai.analyzer import normalize_commandcode_api_format, resolve_active_llm_config, test_llm_connection
from ..config import (
    DEFAULT_COMMANDCODE_API_FORMAT,
    DEFAULT_COMMANDCODE_BASE_URL,
    DEFAULT_OPENROUTER_BASE_URL,
    FRONTEND_DIR,
    STRATEGY_MIN_RR,
    settings,
)
from ..core.auth import (
    authenticate_user,
    create_access_token,
    decode_access_token,
    get_or_create_jwt_secret,
    resolve_user_from_bearer,
    resolve_user_from_token,
)
from ..core.agent_activity import agent_hub, emit_agent_event, iso_in_seconds
from ..core.btc_journal import run_playbook_cycle
from ..core.btc_t1_paper import paper_settings, run_paper_cycle
from ..core.btc_regime import prune_regime_snapshots, run_regime_cycle, seconds_until_next_close
from ..core.event_radar import event_radar
from ..core.invalidation_checker import check_setups_invalidation, evaluate_setup_invalidation_with_ai
from ..core.market_mover import (
    detect_btc_intraday_reversal,
    load_latest_btc_market_mover,
    scan_btc_market_mover,
)
from ..core.order_sizing import (
    compute_order_preview,
    compute_partial_close_vol,
    compute_tp50_price,
    round_price_to_step,
)
from ..core.pipeline import scan_pipeline
from ..core.runtime_settings import (
    is_event_radar_active,
    parse_selected_pairs,
    quiet_market_preset_info,
    resolve_runtime_settings,
)
from ..core.secrets_crypto import encrypt_secret
from ..core.telegram_notifier import notify_btc_reversal, notify_mexc_position_closed, test_telegram_connection
from ..core.tracker import (
    TP50_TARGET_PCT,
    check_open_setups,
    compute_mexc_position_pnl,
    ensure_created_history,
    tracker_sync_lock,
)
from ..database import Base, SessionLocal, engine, get_db
from ..models import AIModel, AppSetting, OrderExecution, ScanEvaluation, ScanRun, Strategy, TradeSetup, User, utcnow
from ..scanner.features import compute_indicators_df, summarize_timeframe
from ..scanner.mexc_private import MexcPrivateClient, MexcPrivateError, mask_api_key
from ..scanner.mexc_public import INTERVAL_SECONDS_MAP, MexcPublicClient
from ..scanner.mexc_ws_private import mexc_private_ws_client
from ..scanner.mexc_ws_public import ALLOWED_KLINE_INTERVALS, mexc_public_ws_relay
from .automation_routes import router as automation_router
from .btc_routes import router as btc_router
from .spot_routes import router as spot_router
from .ws_manager import ws_manager
from ..seed import sync_builtin_prompts
from ..schemas import (
    AIModelCreate,
    AIModelOut,
    AIModelUpdate,
    AISettingsOut,
    AISettingsUpdate,
    AITestRequest,
    AITestResponse,
    AnalyticsSummaryResponse,
    AuthUserOut,
    CandlePoint,
    ChartDataResponse,
    EMAPoint,
    LoginRequest,
    LoginResponse,
    MexcAccountOut,
    OrderExecuteRequest,
    OrderExecutionOut,
    OrderPreviewOut,
    OrderPreviewRequest,
    ScanEvaluationOut,
    ScannerSettingsOut,
    ScannerSettingsUpdate,
    ScanRunEvaluationsResponse,
    ScanRunListResponse,
    ScanRunOut,
    ScanRunsPruneRequest,
    ScanRunsPruneResponse,
    ScanTriggerRequest,
    RecentStatusChangeItem,
    SetupListResponse,
    SetupOut,
    SetupStatusUpdate,
    StrategyAnalyticsItem,
    StrategyCreate,
    StrategyOut,
    StrategyUpdate,
    TelegramTestRequest,
    TelegramTestResponse,
)
from ..seed import seed_all

log = logging.getLogger(__name__)


def _mask_api_key(key: str | None) -> str:
    """Mask sensitive API key for safe display in responses."""
    if not key:
        return ""
    clean = key.strip()
    if not clean:
        return ""
    if len(clean) <= 10:
        return "•" * len(clean)
    return f"{clean[:8]}••••••••{clean[-4:]}"


def _upsert_setting(db: Session, key: str, value: str, description: str | None = None) -> None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value, description=description))


def _build_ai_settings_out(db: Session) -> AISettingsOut:
    rows = {r.key: (r.value or "") for r in db.query(AppSetting).all()}
    resolved = resolve_active_llm_config(db)

    cmd_url = rows.get("commandcode_base_url") or DEFAULT_COMMANDCODE_BASE_URL
    cmd_fmt = normalize_commandcode_api_format(
        rows.get("commandcode_api_format") or settings.commandcode_api_format or DEFAULT_COMMANDCODE_API_FORMAT
    )
    cmd_key = rows.get("commandcode_api_key") or ""
    or_url = rows.get("openrouter_base_url") or DEFAULT_OPENROUTER_BASE_URL
    or_key = rows.get("openrouter_api_key") or ""
    custom_url = rows.get("custom_llm_base_url") or ""
    custom_key = rows.get("custom_llm_api_key") or ""

    return AISettingsOut(
        active_provider=resolved["provider"],
        active_model_id=resolved["model_id"],
        active_model_name=resolved["model_name"],
        active_base_url=resolved["base_url"],
        commandcode_base_url=cmd_url,
        commandcode_api_format=cmd_fmt,
        commandcode_api_key_masked=_mask_api_key(cmd_key),
        has_commandcode_api_key=bool(cmd_key.strip()),
        openrouter_base_url=or_url,
        openrouter_api_key_masked=_mask_api_key(or_key),
        has_openrouter_api_key=bool(or_key.strip()),
        custom_llm_base_url=custom_url,
        custom_llm_api_key_masked=_mask_api_key(custom_key),
        has_custom_llm_api_key=bool(custom_key.strip()),
    )


def _build_strategy_map(db: Session) -> dict[str, Strategy]:
    """Return active/inactive strategies keyed by uppercase name for metadata enrichment."""
    return {r.name.strip().upper(): r for r in db.query(Strategy).all()}


def _extract_run_strategy_profile(row: TradeSetup) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Return (scan_run_settings, strategy_profile_from_run_snapshot) for a setup."""
    scan_run = row.scan_run
    scan_cfg = (
        scan_run.settings_snapshot
        if (scan_run is not None and isinstance(scan_run.settings_snapshot, dict))
        else None
    )
    tf_map = scan_cfg.get("strategy_timeframes") if isinstance(scan_cfg, dict) else None
    strat_key = (row.strategy_used or "").strip().upper()
    run_strat_prof = None
    if isinstance(tf_map, dict):
        run_strat_prof = tf_map.get(row.strategy_used) or tf_map.get(strat_key)
        if run_strat_prof is None:
            for k, v in tf_map.items():
                if str(k).strip().upper() == strat_key and isinstance(v, dict):
                    run_strat_prof = v
                    break
    return scan_cfg, run_strat_prof if isinstance(run_strat_prof, dict) else None


def _setup_to_out(
    row: TradeSetup,
    live_price: float | None = None,
    strategy_map: dict[str, Strategy] | None = None,
    db: Session | None = None,
) -> SetupOut:
    strat_key = (row.strategy_used or "").strip().upper()
    strat_row = strategy_map.get(strat_key) if strategy_map is not None else None
    if strat_row is None and db is not None and strat_key:
        strat_row = db.query(Strategy).filter(Strategy.name == strat_key).first()

    scan_run = row.scan_run
    scan_cfg, run_strat_prof = _extract_run_strategy_profile(row)

    holding_period = strat_row.holding_period if strat_row and strat_row.holding_period else None
    strategy_profile = {
        "htf": (
            (run_strat_prof.get("htf") if isinstance(run_strat_prof, dict) else None)
            or (strat_row.suggested_htf if strat_row else None)
        ),
        "ltf": (
            (run_strat_prof.get("ltf") if isinstance(run_strat_prof, dict) else None)
            or (strat_row.suggested_ltf if strat_row else None)
        ),
        "kline_limit": (
            (run_strat_prof.get("kline_limit") if isinstance(run_strat_prof, dict) else None)
            or (strat_row.suggested_kline_limit if strat_row else None)
        ),
        "expiry_hours": (
            (run_strat_prof.get("expiry_hours") if isinstance(run_strat_prof, dict) else None)
            or (strat_row.suggested_expiry_hours if strat_row else None)
        ),
        "holding_period": holding_period,
        "trade_style": strat_row.trade_style if strat_row else None,
    }

    # Pnl Persentase dihitung & disimpan oleh tracker (positif = menuju TP, negatif = menuju SL)
    unrealized_pnl_pct = float(row.unrealized_pnl_pct) if row.unrealized_pnl_pct is not None else None
    latest_order = None
    if row.order_executions:
        latest_order = OrderExecutionOut.model_validate(row.order_executions[0])

    return SetupOut(
        id=row.id,
        scan_run_id=row.scan_run_id,
        symbol=row.symbol,
        strategy_used=row.strategy_used,
        decision=row.decision,
        market_regime=row.market_regime,
        entry_type=row.entry_type,
        entry_price=float(row.entry_price),
        stop_loss=float(row.stop_loss),
        take_profit=float(row.take_profit),
        risk_reward_ratio=float(row.risk_reward_ratio),
        confidence=row.confidence,
        llm_provider=row.llm_provider,
        llm_model=row.llm_model,
        invalidation_reason=row.invalidation_reason,
        invalidation_price=float(row.invalidation_price) if row.invalidation_price is not None else None,
        invalidation_status=row.invalidation_status,
        invalidation_detail=row.invalidation_detail,
        invalidation_source=row.invalidation_source,
        invalidation_checked_at=row.invalidation_checked_at,
        rationale=row.rationale,
        status=row.status,
        entry_hit_at=row.entry_hit_at,
        missed_tp_at=row.missed_tp_at,
        missed_tp_price=float(row.missed_tp_price) if row.missed_tp_price is not None else None,
        manual_action_at=row.manual_action_at,
        manual_entry_price=float(row.manual_entry_price) if row.manual_entry_price is not None else None,
        sl_bep_price=float(row.sl_bep_price) if row.sl_bep_price is not None else None,
        sl_bep_at=row.sl_bep_at,
        tp50_hit_at=row.tp50_hit_at,
        tp50_hit_price=float(row.tp50_hit_price) if row.tp50_hit_price is not None else None,
        tp50_hit_pct=row.tp50_hit_pct,
        manual_notes=row.manual_notes,
        resolved_price=float(row.resolved_price) if row.resolved_price is not None else None,
        resolved_at=row.resolved_at,
        status_history=row.status_history or [],
        expires_at=row.expires_at,
        features_snapshot=row.features_snapshot,
        ai_payload=row.ai_payload,
        created_at=row.created_at,
        updated_at=row.updated_at,
        live_price=live_price,
        unrealized_pnl_pct=unrealized_pnl_pct,
        holding_period=holding_period,
        strategy_profile=strategy_profile,
        scan_run_started_at=scan_run.started_at if scan_run is not None else None,
        scan_run_settings=scan_cfg,
        latest_order=latest_order,
    )


_last_btc_reversal_alert: Optional[dict[str, Any]] = None
_last_btc_reversal_alert_mono: float = 0.0
_last_btc_reversal_dir: Optional[str] = None
BTC_REVERSAL_ALERT_TTL_SECONDS: float = 2700.0  # 45 menit


def get_active_btc_reversal_alert(max_age_seconds: float = BTC_REVERSAL_ALERT_TTL_SECONDS) -> Optional[dict[str, Any]]:
    """Return active BTC reversal alert only if still within TTL; auto-clear stale alerts."""
    global _last_btc_reversal_alert
    if _last_btc_reversal_alert is None:
        return None
    if (time.monotonic() - _last_btc_reversal_alert_mono) > max_age_seconds:
        _last_btc_reversal_alert = None
        return None
    return _last_btc_reversal_alert


def btc_radar_poll_interval(rt_cfg: Optional[dict[str, Any]]) -> int:
    """Interval loop BTC Radar (detik) dari setting `btc_radar_poll_seconds`, dijepit 15-300 (default 60)."""
    try:
        val = int((rt_cfg or {}).get("btc_radar_poll_seconds") or 60)
    except (TypeError, ValueError):
        val = 60
    return max(15, min(300, val))


async def _btc_radar_and_mover_loop() -> None:
    """Hybrid background loop: periodic BTC Market Mover refresh + 24/7 BTC Intraday Reversal Radar (0 LLM tokens)."""
    global _last_btc_reversal_alert, _last_btc_reversal_alert_mono, _last_btc_reversal_dir
    last_mover_scan_mono = 0.0
    rt_cfg: dict[str, Any] = {}
    await asyncio.sleep(15)
    while True:
        try:
            db = SessionLocal()
            try:
                rt_cfg = resolve_runtime_settings(db)
            finally:
                db.close()

            guard_enabled = bool(rt_cfg.get("btc_reversal_guard_enabled", True))
            pct_thr = float(rt_cfg.get("btc_reversal_pct_threshold", 1.5))
            mover_interval_min = int(rt_cfg.get("btc_mover_auto_interval_minutes", 15))
            now_mono = time.monotonic()

            # 1. Periodic BTC Market Mover refresh (0 LLM tokens)
            if mover_interval_min > 0 and (
                last_mover_scan_mono == 0.0 or (now_mono - last_mover_scan_mono) >= mover_interval_min * 60
            ):
                db_m = SessionLocal()
                try:
                    await scan_btc_market_mover(db_m, rt_cfg=rt_cfg)
                    last_mover_scan_mono = time.monotonic()
                    await ws_manager.broadcast("btc_market_mover_updated", {"has_data": True, "source": "auto"})
                except Exception as exc:
                    log.warning("Auto BTC Market Mover refresh failed: %s", exc)
                finally:
                    db_m.close()

            # 2. BTC Intraday Reversal Radar (all scan modes, 1 pair only)
            if guard_enabled:
                async with MexcPublicClient(
                    base_url=rt_cfg["mexc_base_url"],
                    proxy_url=rt_cfg["mexc_proxy_url"],
                    max_concurrency=rt_cfg["mexc_max_concurrency"],
                ) as mexc:
                    btc_ltf_raw, btc_htf_raw, tickers = await asyncio.gather(
                        mexc.get_kline("BTC_USDT", interval="Min15", limit=120),
                        mexc.get_kline("BTC_USDT", interval="Min60", limit=120),
                        mexc.get_all_tickers(),
                    )
                    btc_ticker = (tickers or {}).get("BTC_USDT") or {}
                    btc_live = float(btc_ticker.get("lastPrice") or btc_ticker.get("fairPrice") or 0.0)
                    btc_ltf = summarize_timeframe(btc_ltf_raw, "Min15") if btc_ltf_raw and len(btc_ltf_raw) >= 30 else {}
                    btc_htf = summarize_timeframe(btc_htf_raw, "Min60") if btc_htf_raw and len(btc_htf_raw) >= 30 else {}

                    rev = detect_btc_intraday_reversal(
                        btc_ltf,
                        btc_htf,
                        live_price=btc_live if btc_live > 0 else None,
                        pct_threshold=pct_thr,
                    )
                    rev_dir = rev.get("direction")
                    if rev_dir in ("UP", "DOWN"):
                        opposing_dec = "SHORT" if rev_dir == "UP" else "LONG"
                        db_c = SessionLocal()
                        try:
                            opposing_rows = (
                                db_c.query(TradeSetup)
                                .filter(
                                    TradeSetup.decision == opposing_dec,
                                    TradeSetup.symbol != "BTC_USDT",
                                    TradeSetup.status.in_(["OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN"]),
                                )
                                .order_by(TradeSetup.created_at.desc())
                                .all()
                            )
                            affected = [
                                {
                                    "id": r.id,
                                    "symbol": r.symbol,
                                    "status": r.status,
                                    "strategy_used": r.strategy_used,
                                }
                                for r in opposing_rows
                            ]

                            rev_cooldown_sec = float(rt_cfg.get("btc_reversal_cooldown_minutes", 30)) * 60.0
                            cooldown_ok = (
                                _last_btc_reversal_dir != rev_dir
                                or (now_mono - _last_btc_reversal_alert_mono) >= rev_cooldown_sec
                            )
                            if affected and cooldown_ok:
                                alert_payload = {
                                    "direction": rev_dir,
                                    "trigger_type": rev.get("trigger_type"),
                                    "pct_threshold": rev.get("pct_threshold"),
                                    "opposing_decision": opposing_dec,
                                    "btc_price": rev["btc_price"],
                                    "move_pct": rev["move_pct"],
                                    "return_1h_pct": rev.get("return_1h_pct"),
                                    "ltf_ema_bias": rev.get("ltf_ema_bias"),
                                    "ltf_slope_pct": rev.get("ltf_slope_pct"),
                                    "ltf_ema50": rev.get("ltf_ema50"),
                                    "ltf_vol_ratio": rev.get("ltf_vol_ratio"),
                                    "htf_ema_bias": rev.get("htf_ema_bias"),
                                    "reason": rev["reason"],
                                    "affected_count": len(affected),
                                    "affected_symbols": [a["symbol"] for a in affected[:8]],
                                    "detected_at": utcnow().isoformat(),
                                }
                                _last_btc_reversal_alert = alert_payload
                                _last_btc_reversal_alert_mono = now_mono
                                _last_btc_reversal_dir = rev_dir
                                emit_agent_event(
                                    "btc_radar",
                                    "ALERT",
                                    f"BTC Reversal {rev_dir} ({rev['move_pct']:+.2f}%)",
                                    symbol="BTC_USDT",
                                    detail=f"{len(affected)} setup {opposing_dec} terdampak",
                                    handoff_to="position_manager_critical",
                                    handoff_label="BTC_SHOCK",
                                )

                                log.warning(
                                    "BTC Intraday Reversal %s detected (%.2f%%, %s) — %s opposing %s setup(s): %s",
                                    rev_dir,
                                    rev["move_pct"],
                                    rev["reason"],
                                    len(affected),
                                    opposing_dec,
                                    [a["symbol"] for a in affected],
                                )
                                await ws_manager.broadcast("btc_reversal_alert", alert_payload)
                                await notify_btc_reversal(
                                    rt_cfg,
                                    direction=rev_dir,
                                    btc_price=rev["btc_price"],
                                    move_pct=rev["move_pct"],
                                    reason=rev["reason"],
                                    affected_setups=affected,
                                )

                                # Refresh BTC Market Mover on anomaly (max once per 5 min)
                                if (now_mono - last_mover_scan_mono) >= 300.0:
                                    try:
                                        await scan_btc_market_mover(db_c, rt_cfg=rt_cfg)
                                        last_mover_scan_mono = time.monotonic()
                                        await ws_manager.broadcast(
                                            "btc_market_mover_updated",
                                            {"has_data": True, "source": "btc_reversal"},
                                        )
                                    except Exception as exc:
                                        log.warning("Anomaly BTC Market Mover refresh failed: %s", exc)

                                # Immediately flag opposing active setups as WARNING via invalidation checker
                                try:
                                    await check_setups_invalidation(
                                        db_c, mexc, setup_ids=[a["id"] for a in affected]
                                    )
                                except Exception as exc:
                                    log.warning("BTC reversal invalidation trigger failed: %s", exc)
                        finally:
                            db_c.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("BTC radar & mover loop error: %s", exc)
        # Auto-reset btc_radar visual state to IDLE once TTL expires
        try:
            ttl_s = float((rt_cfg or {}).get("btc_reversal_alert_ttl_minutes", 45)) * 60.0
            if get_active_btc_reversal_alert(max_age_seconds=ttl_s) is None:
                cur_btc = next((a for a in agent_hub.snapshot()["agents"] if a["id"] == "btc_radar"), None)
                if cur_btc and cur_btc.get("state") == "ALERT":
                    emit_agent_event("btc_radar", "IDLE", "Standby", symbol="", log_event=False)
        except Exception:
            pass
        poll_s = btc_radar_poll_interval(rt_cfg)
        agent_hub.set_next_run("btc_radar", iso_in_seconds(poll_s))
        await asyncio.sleep(poll_s)


async def _btc_regime_loop() -> None:
    """BTC Desk B1: snapshot Regime Engine tiap candle 15m ditutup, dan segera saat status BTC Radar berubah (0 token AI)."""
    await asyncio.sleep(20)
    next_due_mono = 0.0
    last_shock_key: Optional[str] = None
    last_prune_day: Optional[str] = None
    while True:
        shock_key: Optional[str] = last_shock_key
        try:
            db = SessionLocal()
            try:
                rt_cfg = resolve_runtime_settings(db)
            finally:
                db.close()
            ttl_s = float(rt_cfg.get("btc_reversal_alert_ttl_minutes", 45)) * 60.0
            shock = get_active_btc_reversal_alert(max_age_seconds=ttl_s)
            shock_key = str((shock or {}).get("detected_at") or "") or None
            if time.monotonic() >= next_due_mono or shock_key != last_shock_key:
                db_r = SessionLocal()
                try:
                    snap = await run_regime_cycle(db_r, rt_cfg, shock=shock)
                    today = utcnow().date().isoformat()
                    if last_prune_day != today:
                        prune_regime_snapshots(db_r)
                        last_prune_day = today
                finally:
                    db_r.close()
                last_shock_key = shock_key
                next_due_mono = time.monotonic() + seconds_until_next_close(utcnow())
                await ws_manager.broadcast(
                    "btc_regime_updated",
                    {"regime": snap["regime"], "computed_at": snap["computed_at"], "source": "auto"},
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("BTC regime loop error: %s", exc)
            last_shock_key = shock_key
            next_due_mono = time.monotonic() + 60.0
        await asyncio.sleep(30)


async def _btc_playbook_loop() -> None:
    """BTC Desk B2: detektor playbook P1-P3 tiap candle 5m ditutup (+20 detik, setelah snapshot regime 15m).

    Mode sinyal saja: kandidat dicatat ke jurnal dan dilacak di atas kertas. Tanpa order, tanpa AI, tanpa Telegram.
    """
    await asyncio.sleep(45)
    while True:
        try:
            db = SessionLocal()
            try:
                rt_cfg = resolve_runtime_settings(db)
                if rt_cfg.get("btc_playbook_detector_enabled", True):
                    res = await run_playbook_cycle(db, rt_cfg)
                    if res.get("new") or res.get("closed"):
                        await ws_manager.broadcast(
                            "btc_playbook_updated",
                            {"new": len(res.get("new") or []), "closed": len(res.get("closed") or [])},
                        )
            finally:
                db.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("BTC playbook loop error: %s", exc)
        await asyncio.sleep(seconds_until_next_close(utcnow(), "Min5", delay_seconds=20))


async def _btc_t1_paper_loop() -> None:
    """BTC Desk: paper forward T1 / T1+ADX tiap candle 5m ditutup (+25 detik). Tanpa order, tanpa AI, tanpa Telegram."""
    await asyncio.sleep(60)
    while True:
        try:
            db = SessionLocal()
            try:
                if paper_settings(db)["enabled"]:
                    res = await run_paper_cycle(db, resolve_runtime_settings(db))
                    if res.get("new") or res.get("closed") or res.get("parity_issues"):
                        await ws_manager.broadcast(
                            "btc_t1_paper_updated",
                            {"new": len(res.get("new") or []), "closed": len(res.get("closed") or []),
                             "parity_issues": len(res.get("parity_issues") or [])},
                        )
            finally:
                db.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("BTC T1 paper loop error: %s", exc)
        await asyncio.sleep(seconds_until_next_close(utcnow(), "Min5", delay_seconds=25))


async def _scheduler_scan_loop() -> None:
    """Periodic background market scan loop honoring dynamic AUTO/MANUAL setting in MySQL."""
    last_auto_scan_at = 0.0
    await asyncio.sleep(5)
    while True:
        try:
            db = SessionLocal()
            try:
                scanner_cfg = resolve_runtime_settings(db)
            finally:
                db.close()

            interval_sec = max(60, scanner_cfg["scan_interval_minutes"] * 60)
            now_mono = time.monotonic()
            is_auto_active = bool(scanner_cfg["auto_scan_enabled"])
            if is_auto_active and last_auto_scan_at > 0.0:
                rem_sec = max(0.0, interval_sec - (now_mono - last_auto_scan_at))
                agent_hub.set_next_run(
                    "autopilot",
                    iso_in_seconds(rem_sec),
                    meta={"mode": scanner_cfg.get("pair_selection_mode"), "interval_min": scanner_cfg["scan_interval_minutes"]},
                )
            elif not is_auto_active:
                agent_hub.set_next_run("autopilot", None, meta={"mode": scanner_cfg.get("pair_selection_mode")})

            if (
                is_auto_active
                and (last_auto_scan_at == 0.0 or (now_mono - last_auto_scan_at) >= interval_sec)
                and not scan_pipeline.is_running
            ):
                emit_agent_event(
                    "autopilot",
                    "WORKING",
                    f"Auto Scan ({scanner_cfg.get('pair_selection_mode')})",
                    detail=f"Menjalankan scan terjadwal (interval {scanner_cfg['scan_interval_minutes']}m)",
                    handoff_to="analyzer",
                    handoff_label="Kandidat Pair",
                )
                scan_result = await scan_pipeline.run_once()
                if (scan_result or {}).get("status") == "SKIPPED":
                    # Another scan (e.g. Hybrid Radar) grabbed the lock first: retry on the next tick
                    # instead of silently waiting a whole interval.
                    log.info("Scheduled scan skipped (another scan running); retrying shortly.")
                    await asyncio.sleep(10)
                    continue
                last_auto_scan_at = time.monotonic()
                if is_event_radar_active(scanner_cfg):
                    # Only drop radar anomalies Autopilot actually analyzed; keep the rest queued.
                    analyzed_syms = [
                        str(r.get("symbol") or "")
                        for r in (((scan_result or {}).get("ai_autopilot") or {}).get("routes") or [])
                    ]
                    event_radar.mark_scanned_elsewhere(
                        analyzed_syms,
                        cooldown_minutes=int(scanner_cfg.get("event_cooldown_minutes", 30)),
                    )
                emit_agent_event(
                    "autopilot",
                    "IDLE",
                    "Standby — menunggu jadwal scan",
                    next_run_at=iso_in_seconds(interval_sec),
                    log_event=False,
                )
                emit_agent_event("analyzer", "IDLE", "Standby — menunggu kandidat", log_event=False)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.exception("Scheduled scan loop error: %s", exc)
        await asyncio.sleep(10)


async def _event_radar_loop() -> None:
    """Real-time anomaly radar loop with Candle-Close Confirmation Queue (0 LLM tokens while idle)."""
    cached_contracts: list[dict[str, Any]] = []
    contracts_fetched_at = 0.0
    await asyncio.sleep(6)
    while True:
        poll_sec = 20
        try:
            db = SessionLocal()
            try:
                rt_cfg = resolve_runtime_settings(db)
                active_strats = [s.strip().upper() for s in (rt_cfg.get("active_strategies") or [])]
                strat_rows = (
                    db.query(Strategy).filter(Strategy.name.in_(active_strats)).all()
                    if active_strats
                    else []
                )
            finally:
                db.close()

            poll_sec = max(10, min(120, int(rt_cfg.get("event_radar_poll_seconds", 20))))
            is_radar_active = is_event_radar_active(rt_cfg)
            if is_radar_active:
                # Pick smallest active LTF interval (capped at Min15=900s) for candle-close confirmation
                ltf_candidates = [
                    (r.suggested_ltf, INTERVAL_SECONDS_MAP.get(r.suggested_ltf or "", 900))
                    for r in strat_rows
                    if r.suggested_ltf and r.suggested_ltf in INTERVAL_SECONDS_MAP
                ]
                if ltf_candidates:
                    iv_label, step_sec = min(ltf_candidates, key=lambda x: x[1])
                    if step_sec > 900:
                        iv_label, step_sec = "Min15", 900
                else:
                    iv_label, step_sec = "Min15", 900

                async with MexcPublicClient(
                    base_url=rt_cfg["mexc_base_url"],
                    proxy_url=rt_cfg["mexc_proxy_url"],
                    max_concurrency=rt_cfg["mexc_max_concurrency"],
                ) as mexc:
                    now_mono = time.monotonic()
                    if not cached_contracts or (now_mono - contracts_fetched_at) >= 600.0:
                        cached_contracts = await mexc.get_active_usdt_contracts()
                        contracts_fetched_at = now_mono
                    tickers = await mexc.get_all_tickers()

                eval_res = event_radar.evaluate_tickers(cached_contracts, tickers, rt_cfg)
                triggered = eval_res.get("triggered") or []
                if triggered:
                    queued_n = event_radar.enqueue_pending(
                        triggered,
                        step_seconds=step_sec,
                        interval_label=iv_label,
                        btc_shock=eval_res.get("btc_shock"),
                        total_contracts=eval_res.get("total_contracts", len(cached_contracts)),
                    )
                    emit_agent_event(
                        "event_radar",
                        "WARNING",
                        f"Anomali terdeteksi ({queued_n} antre close {iv_label})",
                        symbol=str(triggered[0].get("symbol") or ""),
                        detail=", ".join(str(x.get("symbol") or "") for x in triggered[:5]),
                        next_run_at=iso_in_seconds(poll_sec),
                        meta={"pending_count": queued_n, "tracked_symbols": eval_res.get("total_contracts", len(cached_contracts))},
                    )
                    log.info(
                        "Event Radar queued %s anomaly pair(s) awaiting %s candle close (total pending: %s): %s",
                        len(triggered),
                        iv_label,
                        queued_n,
                        [(t["symbol"], t["triggers"]) for t in triggered],
                    )

                if not scan_pipeline.is_running:
                    max_pairs = int(rt_cfg.get("event_max_pairs_per_trigger", 5))
                    ready_pairs, meta = event_radar.pop_ready_for_close(
                        max_pairs=max_pairs,
                        latest_tickers=tickers,
                    )
                    if ready_pairs:
                        cd_min = int(rt_cfg.get("event_cooldown_minutes", 30))
                        event_radar.record_triggered(ready_pairs, cooldown_minutes=cd_min)
                        emit_agent_event(
                            "event_radar",
                            "WORKING",
                            f"Close {meta.get('candle_interval', iv_label)} → kirim {len(ready_pairs)} pair",
                            symbol=str(ready_pairs[0].get("symbol") or ""),
                            detail=", ".join(str(t.get("symbol") or "") for t in ready_pairs[:5]),
                            handoff_to="analyzer",
                            handoff_label=f"{len(ready_pairs)} Anomali",
                        )
                        log.info(
                            "Event Radar (%s close confirmed) triggering AI scan for %s pair(s): %s",
                            meta.get("candle_interval", iv_label),
                            len(ready_pairs),
                            [(t["symbol"], t["triggers"]) for t in ready_pairs],
                        )
                        await scan_pipeline.run_once(
                            event_pairs=ready_pairs,
                            event_meta=meta,
                        )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            event_radar.set_error(str(exc))
            log.warning("Event radar loop error: %s", exc)
        if is_radar_active:
            agent_hub.set_next_run("event_radar", iso_in_seconds(poll_sec))
        await asyncio.sleep(poll_sec)


_last_tracker_error: Optional[str] = None
_active_setup_targets: dict[str, list[dict[str, Any]]] = {}
_last_live_price_emit_mono: dict[str, float] = {}
_realtime_tracker_debounce_task: Optional[asyncio.Task] = None


def _build_mexc_private_client(rt_cfg: dict[str, Any]) -> MexcPrivateClient:
    """Create MexcPrivateClient strictly from DB runtime settings (disabled when mexc_private_enabled is False)."""
    if not bool(rt_cfg.get("mexc_private_enabled", True)):
        return MexcPrivateClient(
            api_key="",
            api_secret="",
            base_url=str(rt_cfg.get("mexc_base_url") or ""),
            proxy_url=str(rt_cfg.get("mexc_proxy_url") or ""),
        )
    return MexcPrivateClient(
        api_key=str(rt_cfg.get("mexc_api_key") or ""),
        api_secret=str(rt_cfg.get("mexc_api_secret") or ""),
        base_url=str(rt_cfg.get("mexc_base_url") or ""),
        proxy_url=str(rt_cfg.get("mexc_proxy_url") or ""),
    )


def _build_scanner_settings_out(db: Session) -> ScannerSettingsOut:
    """Build ScannerSettingsOut with masked MEXC & Telegram secret status (never returning plaintext secrets)."""
    # Nilai milik user (tanpa preset Mode Market Sepi) agar form Settings tidak pernah menyimpan nilai preset.
    rt = resolve_runtime_settings(db, apply_quiet_overlay=False)
    api_key = str(rt.pop("mexc_api_key", "") or "")
    api_secret = str(rt.pop("mexc_api_secret", "") or "")
    tg_token = str(rt.pop("telegram_bot_token", "") or "")
    return ScannerSettingsOut(
        **rt,
        mexc_api_key_masked=mask_api_key(api_key),
        has_mexc_api_key=bool(api_key),
        has_mexc_api_secret=bool(api_secret),
        telegram_bot_token_masked=_mask_api_key(tg_token),
        has_telegram_bot_token=bool(tg_token),
        quiet_market_preset=quiet_market_preset_info(),
    )


def _refresh_active_setup_targets_cache(db: Session) -> set[str]:
    """Load active setups into lightweight memory cache for realtime ticker trigger evaluation."""
    global _active_setup_targets
    rows = (
        db.query(TradeSetup)
        .filter(TradeSetup.status.in_(("OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN")))
        .all()
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for s in rows:
        sym = str(s.symbol or "").strip().upper()
        if not sym:
            continue
        grouped.setdefault(sym, []).append(
            {
                "id": s.id,
                "decision": str(s.decision or "LONG").upper(),
                "status": str(s.status or "OPEN").upper(),
                "entry_price": float(s.manual_entry_price if s.manual_entry_price is not None else s.entry_price),
                "stop_loss": float(s.stop_loss),
                "take_profit": float(s.take_profit),
            }
        )
    _active_setup_targets = grouped
    return set(grouped.keys())


def _is_setup_threshold_crossed(target: dict[str, Any], price: float) -> bool:
    """Return True if live ticker price has reached Entry (OPEN) or TP/SL (active position)."""
    decision = target["decision"]
    st = target["status"]
    entry = target["entry_price"]
    sl = target["stop_loss"]
    tp = target["take_profit"]
    if st == "OPEN":
        return (price <= entry) if decision == "LONG" else (price >= entry)
    if st in ("ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN"):
        if decision == "LONG":
            return price >= tp or price <= sl
        return price <= tp or price >= sl
    return False


async def _sync_active_setup_tickers() -> None:
    """Synchronize MEXC Public WS ticker subscriptions with active setups (only when tracker_mode=LIVE)."""
    db = SessionLocal()
    try:
        rt_cfg = resolve_runtime_settings(db)
        symbols = _refresh_active_setup_targets_cache(db)
        # Paper shadow positions (PAPER / SEMI_AUTO) always get realtime ticks, even if their setup left the active set.
        try:
            from ..models import PaperPosition

            symbols |= {
                str(row[0]).strip().upper()
                for row in db.query(PaperPosition.symbol)
                .filter(PaperPosition.status.in_(("PENDING", "OPEN", "PARTIAL")))
                .distinct()
                .all()
                if row[0]
            }
        except Exception as exc:
            log.debug("Paper symbols for ticker WS skipped: %s", exc)
        tracker_mode = str(rt_cfg.get("tracker_mode") or "LIVE").upper()
    finally:
        db.close()

    if tracker_mode == "LIVE" and settings.auto_start_scheduler:
        await mexc_public_ws_relay.sync_tickers(symbols)
    else:
        await mexc_public_ws_relay.sync_tickers(set())


async def _reconcile_realtime_trackers() -> None:
    """Apply current DB tracker_mode and MEXC API credentials to Private WS and Public Ticker WS."""
    if not settings.auto_start_scheduler:
        return
    await mexc_private_ws_client.reconcile_with_settings()
    await _sync_active_setup_tickers()


async def _run_locked_tracker_check() -> dict[str, Any]:
    """Run check_open_setups under the shared async lock so REST loop and WS triggers never race."""
    global _last_tracker_error
    async with tracker_sync_lock:
        db = SessionLocal()
        try:
            rt_cfg = resolve_runtime_settings(db)
            mexc_url = rt_cfg["mexc_base_url"]
            async with MexcPublicClient(
                base_url=mexc_url,
                proxy_url=rt_cfg["mexc_proxy_url"],
                max_concurrency=rt_cfg["mexc_max_concurrency"],
            ) as mexc:
                stats = await check_open_setups(db, mexc)
            _last_tracker_error = None
            return stats
        finally:
            db.close()


def _schedule_realtime_tracker_sync(source: str, delay_sec: float = 0.6) -> None:
    """Coalesce rapid WS ticker/order triggers into a single locked tracker check."""
    global _realtime_tracker_debounce_task
    if _realtime_tracker_debounce_task is not None and not _realtime_tracker_debounce_task.done():
        return

    async def _runner() -> None:
        global _realtime_tracker_debounce_task
        try:
            await asyncio.sleep(delay_sec)
            await _run_locked_tracker_check()
            await _sync_active_setup_tickers()
            if source == "private_ws":
                await ws_manager.broadcast("mexc_account_updated", {"source": "private_ws"})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Realtime tracker sync (%s) failed: %s", source, exc)
        finally:
            _realtime_tracker_debounce_task = None

    _realtime_tracker_debounce_task = asyncio.create_task(_runner(), name=f"rt-tracker-{source}")


async def _scheduler_tracker_loop() -> None:
    """Periodic background outcome tracker loop (safety-net in LIVE mode, primary in INTERVAL mode)."""
    global _last_tracker_error
    await asyncio.sleep(10)
    while True:
        interval_sec = settings.tracker_interval_seconds
        mexc_url = settings.mexc_base_url
        try:
            db = SessionLocal()
            try:
                rt_cfg = resolve_runtime_settings(db)
                interval_sec = max(15, rt_cfg["tracker_interval_seconds"])
                mexc_url = rt_cfg["mexc_base_url"]
            finally:
                db.close()
            await _run_locked_tracker_check()
            await _sync_active_setup_tickers()
        except asyncio.CancelledError:
            raise
        except httpx.ConnectError as exc:
            _last_tracker_error = f"Tracker gagal terhubung ke MEXC ({mexc_url}): {exc}"
            log.warning("Scheduled tracker could not reach MEXC (%s): %s", mexc_url, exc)
        except Exception as exc:
            _last_tracker_error = f"Tracker error: {exc}"
            log.exception("Scheduled tracker loop error: %s", exc)
        await asyncio.sleep(interval_sec)


async def _scheduler_invalidation_loop() -> None:
    """Dedicated background loop for deterministic setup invalidation checks (independent of tracker)."""
    await asyncio.sleep(20)
    while True:
        sleep_sec = max(30, settings.invalidation_check_interval_seconds)
        try:
            db = SessionLocal()
            try:
                rt_cfg = resolve_runtime_settings(db)
                enabled = bool(rt_cfg.get("invalidation_check_enabled", True))
                interval_sec = max(30, int(rt_cfg.get("invalidation_check_interval_seconds", 300)))
                if enabled:
                    async with MexcPublicClient(
                        base_url=rt_cfg["mexc_base_url"],
                        proxy_url=rt_cfg["mexc_proxy_url"],
                        max_concurrency=rt_cfg["mexc_max_concurrency"],
                    ) as mexc:
                        await check_setups_invalidation(db, mexc)
                    sleep_sec = interval_sec
                else:
                    sleep_sec = min(30, interval_sec)
            finally:
                db.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Scheduled invalidation checker loop error: %s", exc)
        await asyncio.sleep(sleep_sec)


def _ensure_schema_columns() -> None:
    """Safely add new optional columns on existing MySQL/SQLite tables without dropping data."""
    inspector = inspect(engine)
    table_names = set(inspector.get_table_names())
    if "trade_setups" in table_names:
        cols = {c["name"]: c for c in inspector.get_columns("trade_setups")}
        idxs = {idx["name"] for idx in inspector.get_indexes("trade_setups")}
        with engine.begin() as conn:
            if "entry_hit_at" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN entry_hit_at DATETIME NULL"))
            if "missed_tp_at" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN missed_tp_at DATETIME NULL"))
            if "missed_tp_price" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN missed_tp_price DECIMAL(20, 8) NULL"))
            if "status_history" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN status_history JSON NULL"))
            if "manual_entry_price" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN manual_entry_price DECIMAL(20, 8) NULL"))
            if "sl_bep_price" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN sl_bep_price DECIMAL(20, 8) NULL"))
            if "sl_bep_at" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN sl_bep_at DATETIME NULL"))
            if "tp50_hit_at" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN tp50_hit_at DATETIME NULL"))
            if "tp50_hit_price" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN tp50_hit_price DECIMAL(20, 8) NULL"))
            if "tp50_hit_pct" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN tp50_hit_pct INT NULL"))
            if "invalidation_price" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN invalidation_price DECIMAL(20, 8) NULL"))
            if "invalidation_status" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN invalidation_status VARCHAR(24) NULL"))
            if "invalidation_detail" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN invalidation_detail TEXT NULL"))
            if "invalidation_source" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN invalidation_source VARCHAR(16) NULL"))
            if "invalidation_checked_at" not in cols:
                conn.execute(text("ALTER TABLE trade_setups ADD COLUMN invalidation_checked_at DATETIME NULL"))
            if engine.dialect.name == "mysql":
                su_type = str(cols.get("strategy_used", {}).get("type", "")).upper()
                if "40" in su_type:
                    conn.execute(text("ALTER TABLE trade_setups MODIFY COLUMN strategy_used VARCHAR(64) NOT NULL"))
            if "idx_trade_setups_dup_lookup" not in idxs:
                conn.execute(
                    text(
                        "CREATE INDEX idx_trade_setups_dup_lookup "
                        "ON trade_setups (symbol, decision, strategy_used, status)"
                    )
                )
            if "idx_trade_setups_updated_at" not in idxs:
                conn.execute(
                    text(
                        "CREATE INDEX idx_trade_setups_updated_at "
                        "ON trade_setups (updated_at)"
                    )
                )
    if "scan_evaluations" in table_names and engine.dialect.name == "mysql":
        eval_cols = {c["name"]: c for c in inspector.get_columns("scan_evaluations")}
        su_type = str(eval_cols.get("strategy_used", {}).get("type", "")).upper()
        if "40" in su_type:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE scan_evaluations MODIFY COLUMN strategy_used VARCHAR(64) NOT NULL"))
    if "strategies" in table_names:
        strat_cols = {c["name"] for c in inspector.get_columns("strategies")}
        alter_ddls = [
            ("trade_style", "VARCHAR(40) NULL"),
            ("holding_period", "VARCHAR(80) NULL"),
            ("suggested_htf", "VARCHAR(20) NULL"),
            ("suggested_ltf", "VARCHAR(20) NULL"),
            ("suggested_kline_limit", "INT NULL"),
            ("suggested_expiry_hours", "INT NULL"),
        ]
        with engine.begin() as conn:
            for col_name, col_type in alter_ddls:
                if col_name not in strat_cols:
                    conn.execute(text(f"ALTER TABLE strategies ADD COLUMN {col_name} {col_type}"))
    if "scan_runs" in table_names:
        run_cols = {c["name"] for c in inspector.get_columns("scan_runs")}
        if "settings_snapshot" not in run_cols:
            with engine.begin() as conn:
                conn.execute(text("ALTER TABLE scan_runs ADD COLUMN settings_snapshot JSON NULL"))
    if "order_executions" in table_names:
        ord_cols = {c["name"] for c in inspector.get_columns("order_executions")}
        ord_ddls = [
            ("auto_tp50_bep", "TINYINT(1) NOT NULL DEFAULT 0"),
            ("auto_tp50_mode", "VARCHAR(24) NOT NULL DEFAULT 'NONE'"),
            ("tp50_order_id", "VARCHAR(64) NULL"),
            ("tp50_target_price", "DECIMAL(20, 8) NULL"),
            ("auto_tp50_executed_at", "DATETIME NULL"),
        ]
        with engine.begin() as conn:
            for col_name, col_type in ord_ddls:
                if col_name not in ord_cols:
                    conn.execute(text(f"ALTER TABLE order_executions ADD COLUMN {col_name} {col_type}"))
    if "ai_decision_logs" in table_names:
        log_cols = {c["name"] for c in inspector.get_columns("ai_decision_logs")}
        with engine.begin() as conn:
            for col_name in ("prompt_tokens", "completion_tokens"):
                if col_name not in log_cols:
                    conn.execute(text(f"ALTER TABLE ai_decision_logs ADD COLUMN {col_name} INT NULL"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize MySQL schema, seed defaults, and optionally launch schedulers."""
    log.info("Initializing database tables...")
    Base.metadata.create_all(bind=engine)
    _ensure_schema_columns()
    db = SessionLocal()
    try:
        seed_all(db)
    finally:
        db.close()

    def _resolve_mexc_ws_settings() -> dict[str, Any]:
        s_db = SessionLocal()
        try:
            return resolve_runtime_settings(s_db)
        finally:
            s_db.close()

    async def _on_mexc_ws_kline(symbol: str, interval: str, candle: dict[str, Any]) -> None:
        await ws_manager.broadcast_chart_kline(symbol, interval, candle)

    async def _on_mexc_ws_ticker(symbol: str, last_price: float, _raw: dict[str, Any]) -> None:
        now_mono = time.monotonic()
        last_emit = _last_live_price_emit_mono.get(symbol, 0.0)
        if (now_mono - last_emit) >= 0.4:
            _last_live_price_emit_mono[symbol] = now_mono
            fair_px_raw = _raw.get("fairPrice") if isinstance(_raw, dict) else None
            try:
                fair_px = float(fair_px_raw) if fair_px_raw is not None and float(fair_px_raw) > 0 else last_price
            except (TypeError, ValueError):
                fair_px = last_price
            await ws_manager.broadcast("live_price", {"symbol": symbol, "price": last_price, "fair_price": fair_px})

        targets = _active_setup_targets.get(symbol)
        if targets and any(_is_setup_threshold_crossed(t, last_price) for t in targets):
            _schedule_realtime_tracker_sync("ticker_hit", delay_sec=0.8)

        # Throttled PaperBroker price tick evaluation (at most once every 2s per symbol)
        paper_tick_key = f"paper:{symbol}"
        if (now_mono - _last_live_price_emit_mono.get(paper_tick_key, 0.0)) >= 2.0:
            _last_live_price_emit_mono[paper_tick_key] = now_mono
            try:
                from ..automation.config import get_or_create_automation_config, is_paper_shadow_tick_mode
                from ..automation.paper_broker import PaperBroker

                p_db = SessionLocal()
                try:
                    p_cfg = get_or_create_automation_config(p_db)
                    if is_paper_shadow_tick_mode(p_cfg):
                        PaperBroker.evaluate_price_tick(p_db, p_cfg, symbol, last_price)
                finally:
                    p_db.close()
            except Exception as paper_exc:
                log.debug("Paper WS tick evaluation skipped for %s: %s", symbol, paper_exc)

    async def _on_mexc_ws_status(connected: bool, error: Optional[str]) -> None:
        await ws_manager.broadcast(
            "mexc_ws_status",
            {"connected": connected, "error": error},
        )

    async def _on_mexc_private_ws_event(kind: str, data: dict[str, Any]) -> None:
        if kind == "asset":
            await ws_manager.broadcast(
                "mexc_account_updated",
                {"source": "private_ws_asset", "asset": data},
            )
            return
        if kind == "order_or_position":
            _schedule_realtime_tracker_sync("private_ws", delay_sec=0.5)

    async def _on_mexc_private_ws_status(connected: bool, error: Optional[str]) -> None:
        await ws_manager.broadcast(
            "mexc_private_ws_status",
            {"connected": connected, "error": error},
        )

    ws_manager.bind_loop()
    mexc_public_ws_relay.configure(
        on_kline=_on_mexc_ws_kline,
        on_ticker=_on_mexc_ws_ticker,
        on_status=_on_mexc_ws_status,
        settings_resolver=_resolve_mexc_ws_settings,
    )
    mexc_private_ws_client.configure(
        on_event=_on_mexc_private_ws_event,
        on_status=_on_mexc_private_ws_status,
        settings_resolver=_resolve_mexc_ws_settings,
    )
    ws_manager.set_stream_hooks(
        on_open=mexc_public_ws_relay.subscribe,
        on_close=mexc_public_ws_relay.unsubscribe,
    )

    tasks: list[asyncio.Task] = []
    if settings.auto_start_scheduler:
        from ..automation.scheduler import position_manager_background_loop
        from ..automation.telegram_bot import telegram_bot_polling_loop

        log.info("Starting background scan, event radar, tracker, invalidation, position manager & Telegram 2-way schedulers...")
        tasks.append(asyncio.create_task(_scheduler_scan_loop()))
        tasks.append(asyncio.create_task(_event_radar_loop()))
        tasks.append(asyncio.create_task(_scheduler_tracker_loop()))
        tasks.append(asyncio.create_task(_scheduler_invalidation_loop()))
        tasks.append(asyncio.create_task(_btc_radar_and_mover_loop()))
        tasks.append(asyncio.create_task(_btc_regime_loop()))
        tasks.append(asyncio.create_task(_btc_playbook_loop()))
        tasks.append(asyncio.create_task(_btc_t1_paper_loop()))
        tasks.append(asyncio.create_task(position_manager_background_loop(poll_interval_seconds=60.0)))
        tasks.append(asyncio.create_task(telegram_bot_polling_loop()))
        await _reconcile_realtime_trackers()

    yield

    if _realtime_tracker_debounce_task is not None and not _realtime_tracker_debounce_task.done():
        _realtime_tracker_debounce_task.cancel()
        with suppress(asyncio.CancelledError):
            await _realtime_tracker_debounce_task

    await mexc_private_ws_client.stop()
    await mexc_public_ws_relay.stop()
    await ws_manager.close_all()

    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    log.info("Application shut down.")


app = FastAPI(
    title="MEXC AI Setup Scanner",
    version="1.0.0",
    description="Local Crypto Futures setup scanner & manual execution tracker with AI analysis",
    lifespan=lifespan,
)
app.include_router(spot_router)
app.include_router(automation_router)
app.include_router(btc_router)

PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/login",
    "/api/auth/logout",  # hanya menghapus cookie sesi halaman; harus tetap jalan walau token sudah kedaluwarsa
}

# --- Penjaga halaman (tamu diarahkan ke login) ---
# Token Bearer disimpan di localStorage sehingga tidak ikut terkirim saat browser membuka URL halaman.
# Karena itu saat login server juga memasang cookie HttpOnly berisi token yang sama, KHUSUS untuk
# memeriksa akses halaman HTML. API /api/* tetap hanya menerima header Authorization (cookie diabaikan),
# jadi cookie ini tidak membuka celah CSRF ke API.
PAGE_SESSION_COOKIE = "mexc_page_session"
PROTECTED_PAGE_PATHS = {
    "/automation",
    "/automation/guide",
    "/spot",
    "/btc",
    "/live",
    "/flow",
    "/docs",
    "/docs/oauth2-redirect",
    "/redoc",
    "/openapi.json",
}


def _is_protected_page_path(path: str) -> bool:
    clean = path.rstrip("/") or "/"
    if clean in PROTECTED_PAGE_PATHS:
        return True
    # File HTML mentah di /static (mis. /static/spot.html) jangan bisa dibuka langsung oleh tamu.
    return clean.startswith("/static/") and clean.lower().endswith((".html", ".htm"))


def _request_is_https(request: Request) -> bool:
    forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return request.url.scheme == "https" or forwarded == "https"


def _set_page_session_cookie(response: Response, request: Request, token: str, max_age: int) -> None:
    response.set_cookie(
        PAGE_SESSION_COOKIE,
        token,
        max_age=max(60, int(max_age)),
        httponly=True,
        samesite="lax",
        secure=_request_is_https(request),
        path="/",
    )


def _clear_page_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(PAGE_SESSION_COOKIE, path="/", httponly=True, samesite="lax", secure=_request_is_https(request))


def _authenticate_bearer_sync(auth_header: Optional[str]) -> Optional[tuple[int, str]]:
    """Run synchronous DB bearer token verification in a worker thread so it never blocks the event loop."""
    db = SessionLocal()
    try:
        user = resolve_user_from_bearer(db, auth_header)
        if not user:
            return None
        return (user.id, user.username)
    finally:
        db.close()


def _authenticate_ws_token_sync(raw_token: Optional[str]) -> Optional[tuple[int, str]]:
    """Run synchronous DB WS token verification in a worker thread."""
    db = SessionLocal()
    try:
        user = resolve_user_from_token(db, raw_token)
        if not user:
            return None
        return (user.id, user.username)
    finally:
        db.close()


@app.middleware("http")
async def require_bearer_auth(request: Request, call_next):
    """Protect all /api/* routes (except public auth/health endpoints) with Bearer JWT."""
    path = request.url.path
    if request.method != "OPTIONS" and path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        auth_user = await asyncio.to_thread(
            _authenticate_bearer_sync,
            request.headers.get("Authorization"),
        )
        if not auth_user:
            return JSONResponse(
                status_code=status.HTTP_401_UNAUTHORIZED,
                content={"detail": "Unauthorized. Silakan login terlebih dahulu."},
                headers={"WWW-Authenticate": "Bearer"},
            )
        request.state.current_user_id, request.state.current_username = auth_user
    return await call_next(request)


@app.middleware("http")
async def require_page_session(request: Request, call_next):
    """Arahkan tamu (tanpa cookie sesi halaman yang valid) dari halaman terlindungi ke login."""
    if request.method in ("GET", "HEAD") and _is_protected_page_path(request.url.path):
        auth_user = await asyncio.to_thread(
            _authenticate_ws_token_sync,
            request.cookies.get(PAGE_SESSION_COOKIE),
        )
        if not auth_user:
            next_path = request.url.path.rstrip("/") or "/"
            response = RedirectResponse(url=f"/?next={quote(next_path, safe='/')}", status_code=status.HTTP_303_SEE_OTHER)
            response.headers["Cache-Control"] = "no-store"
            if request.cookies.get(PAGE_SESSION_COOKIE):
                _clear_page_session_cookie(response, request)
            return response
    return await call_next(request)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# CORS Middleware (kept open with allow_origin_regex=".*" as requested; outermost so 401/OPTIONS get CORS headers)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:8001",
        "http://127.0.0.1:8001",
    ],
    allow_origin_regex=r".*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
    log.exception("Database error occurred: %s", exc)
    return JSONResponse(status_code=500, content={"detail": f"Database error: {exc}"})


# --- Authentication Endpoints ---


@app.post("/api/auth/login", response_model=LoginResponse)
def auth_login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    """Authenticate database user and issue a signed HS256 Bearer token."""
    user = authenticate_user(db, payload.username, payload.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Username atau password salah.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    secret = get_or_create_jwt_secret(db)
    token, expires_in = create_access_token(user, secret)
    user.last_login_at = utcnow()
    db.commit()
    _set_page_session_cookie(response, request, token, expires_in)
    return LoginResponse(
        access_token=token,
        token_type="bearer",
        expires_in=expires_in,
        username=user.username,
    )


@app.get("/api/auth/me", response_model=AuthUserOut)
def auth_me(request: Request, db: Session = Depends(get_db)):
    """Return currently authenticated user profile."""
    uid = getattr(request.state, "current_user_id", None)
    user = db.get(User, uid) if uid is not None else None
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized.")
    return user


@app.post("/api/auth/session")
def auth_sync_page_session(request: Request, response: Response, db: Session = Depends(get_db)):
    """Pasang ulang cookie sesi halaman dari token Bearer yang masih valid (login lama / sebelum fitur ini)."""
    auth_header = request.headers.get("Authorization") or ""
    parts = auth_header.strip().split(" ", 1)
    token = parts[1].strip() if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    payload = decode_access_token(token, get_or_create_jwt_secret(db)) if token else None
    if not payload:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized.")
    remaining = int(payload.get("exp") or 0) - int(time.time())
    _set_page_session_cookie(response, request, token, remaining)
    return {"status": "ok", "expires_in": max(0, remaining)}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    """Logout: hapus cookie sesi halaman (token Bearer dihapus oleh client)."""
    _clear_page_session_cookie(response, request)
    return {"status": "ok"}


# --- Health & Scanner Endpoints ---


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    """Health check with active LLM provider/model info."""
    llm_cfg = resolve_active_llm_config(db)
    return {
        "status": "online",
        "app": "mexc-ai-setup-scanner",
        "active_provider": llm_cfg["provider"],
        "active_model_id": llm_cfg["model_id"],
        "has_api_key": bool(llm_cfg["api_key"]),
        "scanner_running": scan_pipeline.is_running,
        "ws_clients": ws_manager.active_connections_count,
        "mexc_ws_connected": mexc_public_ws_relay.is_connected,
        "mexc_private_ws_connected": mexc_private_ws_client.is_connected,
    }


@app.websocket("/ws/events")
async def websocket_events(websocket: WebSocket, token: Optional[str] = Query(default=None)):
    """Authenticated realtime WebSocket endpoint for app status events and live MEXC chart klines."""
    raw_token = token
    if not raw_token:
        auth_header = websocket.headers.get("authorization") or ""
        parts = auth_header.strip().split(" ", 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            raw_token = parts[1].strip()

    auth_user = await asyncio.to_thread(_authenticate_ws_token_sync, raw_token)
    if not auth_user:
        await websocket.close(code=4401, reason="Unauthorized")
        return
    _, ws_username = auth_user

    await ws_manager.connect(websocket)
    try:
        await ws_manager.send_personal(
            websocket,
            "connected",
            {
                "username": ws_username,
                "scanner_running": scan_pipeline.is_running,
                "current_run_id": scan_pipeline.current_run_id,
                "progress": scan_pipeline.current_progress,
                "mexc_ws_connected": mexc_public_ws_relay.is_connected,
                "mexc_ws_error": mexc_public_ws_relay.last_error,
                "mexc_private_ws_connected": mexc_private_ws_client.is_connected,
                "mexc_private_ws_error": mexc_private_ws_client.last_error,
            },
        )

        while True:
            msg = await websocket.receive_json()
            if not isinstance(msg, dict):
                continue
            action = str(msg.get("action") or "").strip().lower()
            if action == "ping":
                await ws_manager.send_personal(websocket, "pong", {"ok": True})
            elif action == "subscribe_chart":
                sym = str(msg.get("symbol") or "").strip().upper()
                iv = str(msg.get("interval") or "Min15").strip()
                replace = bool(msg.get("replace", True))
                if not sym or iv not in ALLOWED_KLINE_INTERVALS:
                    await ws_manager.send_personal(
                        websocket,
                        "error",
                        {"message": f"Invalid chart stream request: symbol={sym!r}, interval={iv!r}"},
                    )
                    continue
                await ws_manager.subscribe_chart(websocket, sym, iv, replace=replace)
                await ws_manager.send_personal(
                    websocket,
                    "chart_subscribed",
                    {
                        "symbol": sym,
                        "interval": iv,
                        "mexc_ws_connected": mexc_public_ws_relay.is_connected,
                    },
                )
            elif action == "unsubscribe_chart":
                sym = msg.get("symbol")
                iv = msg.get("interval")
                await ws_manager.unsubscribe_chart(
                    websocket,
                    symbol=str(sym).strip().upper() if sym else None,
                    interval=str(iv).strip() if iv else None,
                )
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        log.debug("WebSocket client loop closed: %s", exc)
    finally:
        await ws_manager.disconnect(websocket)


@app.get("/api/scanner/status")
def get_scanner_status(db: Session = Depends(get_db)):
    """Return current scanner state, mode (AUTO/MANUAL), and recent scan runs."""
    recent_runs = db.query(ScanRun).order_by(desc(ScanRun.id)).limit(10).all()
    llm_cfg = resolve_active_llm_config(db)
    rt_cfg = resolve_runtime_settings(db)
    return {
        "is_running": scan_pipeline.is_running,
        "current_run_id": scan_pipeline.current_run_id,
        "progress": scan_pipeline.current_progress,
        "auto_start_scheduler": settings.auto_start_scheduler,
        "auto_scan_enabled": rt_cfg["auto_scan_enabled"],
        "scan_mode": rt_cfg["scan_mode"],
        "pair_selection_mode": rt_cfg.get("pair_selection_mode", "AI_AUTOPILOT"),
        "quiet_market_mode_enabled": bool(rt_cfg.get("quiet_market_mode_enabled")),
        "event_radar": event_radar.get_status(active=is_event_radar_active(rt_cfg)),
        "scan_interval_minutes": rt_cfg["scan_interval_minutes"],
        "top_n_pairs": rt_cfg["top_n_pairs"],
        "tracker_mode": rt_cfg["tracker_mode"],
        "tracker_interval_seconds": rt_cfg["tracker_interval_seconds"],
        "mexc_private_ws_connected": mexc_private_ws_client.is_connected,
        "invalidation_check_enabled": rt_cfg["invalidation_check_enabled"],
        "invalidation_check_interval_seconds": rt_cfg["invalidation_check_interval_seconds"],
        "last_btc_reversal_alert": get_active_btc_reversal_alert(
            max_age_seconds=float(rt_cfg.get("btc_reversal_alert_ttl_minutes", 45)) * 60.0
        ),
        "mexc_base_url": rt_cfg["mexc_base_url"],
        "active_strategies": rt_cfg["active_strategies"],
        "active_provider": llm_cfg["provider"],
        "active_model_id": llm_cfg["model_id"],
        "last_run_summary": scan_pipeline.last_run_summary,
        "last_tracker_error": _last_tracker_error,
        "recent_runs": [ScanRunOut.model_validate(r) for r in recent_runs],
    }


@app.get("/api/scanner/runs", response_model=ScanRunListResponse)
def list_scan_runs(
    run_id: Optional[str] = Query(default=None),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    tz_offset_minutes: int = Query(default=-420, alias="tz_offset"),
    limit: int = Query(default=10, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List persisted scan runs with optional run_id, status, date range filters, and pagination."""
    query = db.query(ScanRun)
    if run_id and run_id.strip():
        clean_id = run_id.strip().lstrip("#").strip()
        if clean_id:
            if not clean_id.isdigit():
                return ScanRunListResponse(items=[], total=0)
            query = query.filter(ScanRun.id == int(clean_id))
    if status_filter and status_filter.strip().upper() != "ALL":
        query = query.filter(ScanRun.status == status_filter.strip().upper())
    query = _apply_created_date_filter(query, start_date, end_date, tz_offset_minutes, column=ScanRun.started_at)

    total = query.count()
    rows = query.order_by(desc(ScanRun.id)).offset(offset).limit(limit).all()
    return ScanRunListResponse(
        items=[ScanRunOut.model_validate(r) for r in rows],
        total=total,
    )


@app.post("/api/scanner/runs/prune", response_model=ScanRunsPruneResponse)
def prune_scan_runs(body: ScanRunsPruneRequest, db: Session = Depends(get_db)):
    """Smart prune old ScanRun & ScanEvaluation rows up to `before_date` (inclusive).

    Never deletes TradeSetup or OrderExecution records, and never touches RUNNING scans.
    When `only_empty=True` (default), deletes only runs with `setups_created_count == 0`
    AND no linked `TradeSetup` rows.
    """
    query = db.query(ScanRun).filter(ScanRun.status != "RUNNING")
    query = _apply_created_date_filter(
        query,
        start_date=None,
        end_date=body.before_date,
        tz_offset_minutes=body.tz_offset,
        column=ScanRun.started_at,
    )
    if body.only_empty:
        has_linked_setup = (
            db.query(TradeSetup.id)
            .filter(TradeSetup.scan_run_id == ScanRun.id)
            .exists()
        )
        query = query.filter(ScanRun.setups_created_count == 0, ~has_linked_setup)

    run_ids = [int(r[0]) for r in query.with_entities(ScanRun.id).all()]
    runs_matched = len(run_ids)
    evaluations_matched = (
        int(
            db.query(func.count(ScanEvaluation.id))
            .filter(ScanEvaluation.scan_run_id.in_(run_ids))
            .scalar()
            or 0
        )
        if run_ids
        else 0
    )

    if body.dry_run or not run_ids:
        scope_txt = "scan kosong (0 setup)" if body.only_empty else "semua scan (trade setup tetap aman)"
        msg = (
            f"Ditemukan {runs_matched} {scope_txt} & {evaluations_matched} baris evaluasi "
            f"dari tanggal {body.before_date} ke belakang."
            if runs_matched > 0
            else f"Tidak ada {scope_txt} yang ditemukan dari tanggal {body.before_date} ke belakang."
        )
        return ScanRunsPruneResponse(
            dry_run=body.dry_run,
            before_date=body.before_date,
            only_empty=body.only_empty,
            runs_matched=runs_matched,
            evaluations_matched=evaluations_matched,
            runs_deleted=0,
            evaluations_deleted=0,
            message=msg,
        )

    # Batch in chunks of 500 IDs so pruning thousands of runs stays fast and avoids MySQL packet/IN limits
    chunk_size = 500
    evals_deleted = 0
    runs_deleted = 0
    for i in range(0, len(run_ids), chunk_size):
        chunk = run_ids[i : i + chunk_size]
        if not body.only_empty:
            db.query(TradeSetup).filter(TradeSetup.scan_run_id.in_(chunk)).update(
                {TradeSetup.scan_run_id: None}, synchronize_session=False
            )
        evals_deleted += int(
            db.query(ScanEvaluation)
            .filter(ScanEvaluation.scan_run_id.in_(chunk))
            .delete(synchronize_session=False)
            or 0
        )
        runs_deleted += int(
            db.query(ScanRun)
            .filter(ScanRun.id.in_(chunk))
            .delete(synchronize_session=False)
            or 0
        )
    db.commit()

    return ScanRunsPruneResponse(
        dry_run=False,
        before_date=body.before_date,
        only_empty=body.only_empty,
        runs_matched=runs_matched,
        evaluations_matched=evaluations_matched,
        runs_deleted=int(runs_deleted or 0),
        evaluations_deleted=int(evals_deleted or 0),
        message=(
            f"Berhasil menghapus {runs_deleted} riwayat scan & {evals_deleted} baris evaluasi "
            f"(tanggal ≤ {body.before_date}). Seluruh Trade Setup tetap aman."
        ),
    )


@app.get("/api/scanner/settings", response_model=ScannerSettingsOut)
def get_scanner_settings(db: Session = Depends(get_db)):
    """Get all persistent scanner, MEXC API, LLM runtime, and risk-guard settings."""
    return _build_scanner_settings_out(db)


@app.post("/api/scanner/settings", response_model=ScannerSettingsOut)
async def update_scanner_settings(body: ScannerSettingsUpdate, db: Session = Depends(get_db)):
    """Persist scanner, MEXC API, LLM runtime, and risk-guard settings in MySQL."""
    if body.llm_timeout_seconds is not None:
        _upsert_setting(db, "llm_timeout_seconds", str(body.llm_timeout_seconds))
    if body.llm_max_concurrency is not None:
        _upsert_setting(db, "llm_max_concurrency", str(body.llm_max_concurrency))
    if body.llm_max_tokens is not None:
        _upsert_setting(db, "llm_max_tokens", str(body.llm_max_tokens))
    if body.mexc_base_url is not None:
        _upsert_setting(db, "mexc_base_url", body.mexc_base_url.strip().rstrip("/"))
    if body.mexc_proxy_url is not None:
        _upsert_setting(db, "mexc_proxy_url", body.mexc_proxy_url.strip())
    if body.mexc_max_concurrency is not None:
        _upsert_setting(db, "mexc_max_concurrency", str(body.mexc_max_concurrency))
    if body.clear_mexc_api_key:
        _upsert_setting(db, "mexc_api_key", "")
    elif body.mexc_api_key is not None and body.mexc_api_key.strip():
        _upsert_setting(
            db,
            "mexc_api_key",
            encrypt_secret(db, body.mexc_api_key.strip()),
            "Encrypted MEXC Futures API Key",
        )
    if body.clear_mexc_api_secret:
        _upsert_setting(db, "mexc_api_secret", "")
    elif body.mexc_api_secret is not None and body.mexc_api_secret.strip():
        _upsert_setting(
            db,
            "mexc_api_secret",
            encrypt_secret(db, body.mexc_api_secret.strip()),
            "Encrypted MEXC Futures API Secret",
        )
    if body.mexc_private_enabled is not None:
        _upsert_setting(db, "mexc_private_enabled", "true" if body.mexc_private_enabled else "false")
        if not body.mexc_private_enabled:
            _upsert_setting(db, "mexc_trading_enabled", "false")
    if body.mexc_trading_enabled is not None:
        eff_private = (
            bool(body.mexc_private_enabled)
            if body.mexc_private_enabled is not None
            else bool(resolve_runtime_settings(db).get("mexc_private_enabled", True))
        )
        _upsert_setting(
            db,
            "mexc_trading_enabled",
            "true" if (body.mexc_trading_enabled and eff_private) else "false",
        )
    if body.mexc_max_risk_usdt is not None:
        _upsert_setting(db, "mexc_max_risk_usdt", str(body.mexc_max_risk_usdt))
    if body.mexc_max_margin_usdt is not None:
        _upsert_setting(db, "mexc_max_margin_usdt", str(body.mexc_max_margin_usdt))
    if body.mexc_max_leverage is not None:
        _upsert_setting(db, "mexc_max_leverage", str(body.mexc_max_leverage))
    if body.tracker_mode is not None:
        _upsert_setting(db, "tracker_mode", body.tracker_mode.strip().upper())
    if body.auto_scan_enabled is not None:
        _upsert_setting(db, "auto_scan_enabled", "true" if body.auto_scan_enabled else "false")
    if body.pair_selection_mode is not None or body.selected_pairs is not None:
        current_rt = resolve_runtime_settings(db)
        eff_mode = (
            body.pair_selection_mode.strip().upper()
            if body.pair_selection_mode is not None
            else current_rt["pair_selection_mode"]
        )
        eff_pairs = (
            parse_selected_pairs(body.selected_pairs)
            if body.selected_pairs is not None
            else list(current_rt["selected_pairs"])
        )
        if len(eff_pairs) > 100:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Maksimal 100 pair yang dapat dipilih.",
            )
        if eff_mode == "CUSTOM" and not eff_pairs:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Minimal satu pair harus dipilih saat menggunakan mode Custom Pairs.",
            )
        if body.pair_selection_mode is not None:
            _upsert_setting(db, "pair_selection_mode", eff_mode)
        if body.selected_pairs is not None:
            _upsert_setting(db, "selected_pairs", ",".join(eff_pairs))
    if body.auto_use_ai_ranking is not None:
        _upsert_setting(db, "auto_use_ai_ranking", "true" if body.auto_use_ai_ranking else "false")
    if body.auto_pair_min_volume is not None:
        _upsert_setting(db, "auto_pair_min_volume", str(body.auto_pair_min_volume))
    if body.autopilot_pool_size is not None:
        _upsert_setting(db, "autopilot_pool_size", str(body.autopilot_pool_size))
    if body.autopilot_max_picks is not None:
        _upsert_setting(db, "autopilot_max_picks", str(body.autopilot_max_picks))
    if body.autopilot_auto_adapt_btc is not None:
        _upsert_setting(
            db,
            "autopilot_auto_adapt_btc",
            "true" if body.autopilot_auto_adapt_btc else "false",
        )
    if body.manual_ai_routing is not None:
        _upsert_setting(db, "manual_ai_routing", "true" if body.manual_ai_routing else "false")
    if body.quiet_market_mode_enabled is not None:
        _upsert_setting(db, "quiet_market_mode_enabled", "true" if body.quiet_market_mode_enabled else "false")
    if body.autopilot_event_radar_enabled is not None:
        _upsert_setting(
            db,
            "autopilot_event_radar_enabled",
            "true" if body.autopilot_event_radar_enabled else "false",
        )
    if body.autopilot_triage_model_id is not None:
        _upsert_setting(db, "autopilot_triage_model_id", body.autopilot_triage_model_id.strip())
    if body.event_radar_poll_seconds is not None:
        _upsert_setting(db, "event_radar_poll_seconds", str(body.event_radar_poll_seconds))
    if body.event_price_burst_pct is not None:
        _upsert_setting(db, "event_price_burst_pct", str(body.event_price_burst_pct))
    if body.event_oi_spike_pct is not None:
        _upsert_setting(db, "event_oi_spike_pct", str(body.event_oi_spike_pct))
    if body.event_btc_shock_pct is not None:
        _upsert_setting(db, "event_btc_shock_pct", str(body.event_btc_shock_pct))
    if body.event_cooldown_minutes is not None:
        _upsert_setting(db, "event_cooldown_minutes", str(body.event_cooldown_minutes))
    if body.event_max_pairs_per_trigger is not None:
        _upsert_setting(db, "event_max_pairs_per_trigger", str(body.event_max_pairs_per_trigger))
    if body.telegram_enabled is not None:
        _upsert_setting(db, "telegram_enabled", "true" if body.telegram_enabled else "false")
    if body.clear_telegram_bot_token:
        _upsert_setting(db, "telegram_bot_token", "")
    elif body.telegram_bot_token is not None and body.telegram_bot_token.strip():
        _upsert_setting(
            db,
            "telegram_bot_token",
            encrypt_secret(db, body.telegram_bot_token.strip()),
            "Encrypted Telegram Bot Token",
        )
    if body.telegram_chat_id is not None:
        _upsert_setting(db, "telegram_chat_id", body.telegram_chat_id.strip())
    if body.telegram_notify_new_setup is not None:
        _upsert_setting(
            db, "telegram_notify_new_setup", "true" if body.telegram_notify_new_setup else "false"
        )
    if body.telegram_notify_entry_hit is not None:
        _upsert_setting(
            db, "telegram_notify_entry_hit", "true" if body.telegram_notify_entry_hit else "false"
        )
    if body.telegram_notify_tp50_bep is not None:
        _upsert_setting(
            db, "telegram_notify_tp50_bep", "true" if body.telegram_notify_tp50_bep else "false"
        )
    if body.telegram_notify_tp_sl is not None:
        _upsert_setting(
            db, "telegram_notify_tp_sl", "true" if body.telegram_notify_tp_sl else "false"
        )
    if body.top_n_pairs is not None:
        _upsert_setting(db, "top_n_pairs", str(body.top_n_pairs))
    if body.scan_interval_minutes is not None:
        _upsert_setting(db, "scan_interval_minutes", str(body.scan_interval_minutes))
    if body.tracker_interval_seconds is not None:
        _upsert_setting(db, "tracker_interval_seconds", str(body.tracker_interval_seconds))
    if body.invalidation_check_enabled is not None:
        _upsert_setting(
            db,
            "invalidation_check_enabled",
            "true" if body.invalidation_check_enabled else "false",
        )
    if body.invalidation_check_interval_seconds is not None:
        _upsert_setting(
            db,
            "invalidation_check_interval_seconds",
            str(body.invalidation_check_interval_seconds),
        )
    if body.active_strategies is not None:
        selected_upper = [s.strip().upper() for s in body.active_strategies if s.strip()]
        if not selected_upper:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Minimal satu strategi aktif harus dipilih.",
            )
        selected_set = set(selected_upper)
        db_strats = db.query(Strategy).all()
        if db_strats:
            known = {row.name for row in db_strats}
            unknown = [s for s in selected_upper if s not in known]
            if unknown:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Strategi tidak ditemukan di database: {', '.join(unknown)}",
                )
            for row in db_strats:
                row.is_active = row.name in selected_set
        _upsert_setting(db, "active_strategies", ",".join(selected_upper))
    if body.min_24h_quote_volume is not None or body.max_24h_quote_volume is not None:
        current_rt = resolve_runtime_settings(db)
        eff_min_vol = (
            body.min_24h_quote_volume
            if body.min_24h_quote_volume is not None
            else current_rt["min_24h_quote_volume"]
        )
        eff_max_vol = (
            body.max_24h_quote_volume
            if body.max_24h_quote_volume is not None
            else current_rt["max_24h_quote_volume"]
        )
        if eff_max_vol > 0 and eff_min_vol > eff_max_vol:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Min 24h Quote Volume tidak boleh lebih besar dari Max 24h Quote Volume.",
            )
    if body.min_24h_quote_volume is not None:
        _upsert_setting(db, "min_24h_quote_volume", str(body.min_24h_quote_volume))
    if body.max_24h_quote_volume is not None:
        _upsert_setting(db, "max_24h_quote_volume", str(body.max_24h_quote_volume))
    if body.min_atr_pct is not None:
        _upsert_setting(db, "min_atr_pct", str(body.min_atr_pct))
    if body.max_atr_pct is not None:
        _upsert_setting(db, "max_atr_pct", str(body.max_atr_pct))
    if body.min_confidence is not None:
        _upsert_setting(db, "min_confidence", str(body.min_confidence))
    if body.risk_profile is not None:
        _upsert_setting(db, "risk_profile", body.risk_profile.strip().upper())
    if body.sl_cooldown_minutes is not None:
        _upsert_setting(db, "sl_cooldown_minutes", str(body.sl_cooldown_minutes))
    if body.sl_sr_buffer_atr is not None:
        _upsert_setting(db, "sl_sr_buffer_atr", str(body.sl_sr_buffer_atr))
    if body.max_active_same_direction is not None:
        _upsert_setting(db, "max_active_same_direction", str(body.max_active_same_direction))
    if body.ai_critic_enabled is not None:
        _upsert_setting(db, "ai_critic_enabled", "true" if body.ai_critic_enabled else "false")
    if body.ai_critic_mode is not None:
        _upsert_setting(db, "ai_critic_mode", body.ai_critic_mode)
    if body.btc_reversal_guard_enabled is not None:
        _upsert_setting(
            db, "btc_reversal_guard_enabled", "true" if body.btc_reversal_guard_enabled else "false"
        )
    if body.btc_reversal_pct_threshold is not None:
        _upsert_setting(db, "btc_reversal_pct_threshold", str(body.btc_reversal_pct_threshold))
    if body.btc_reversal_gate_pct_threshold is not None:
        _upsert_setting(db, "btc_reversal_gate_pct_threshold", str(body.btc_reversal_gate_pct_threshold))
    if body.btc_reversal_alert_ttl_minutes is not None:
        _upsert_setting(db, "btc_reversal_alert_ttl_minutes", str(body.btc_reversal_alert_ttl_minutes))
    if body.btc_reversal_cooldown_minutes is not None:
        _upsert_setting(db, "btc_reversal_cooldown_minutes", str(body.btc_reversal_cooldown_minutes))
    if body.btc_mover_auto_interval_minutes is not None:
        _upsert_setting(db, "btc_mover_auto_interval_minutes", str(body.btc_mover_auto_interval_minutes))
    if body.btc_radar_poll_seconds is not None:
        _upsert_setting(db, "btc_radar_poll_seconds", str(body.btc_radar_poll_seconds))
    if body.btc_alignment_mode is not None:
        _upsert_setting(db, "btc_alignment_mode", body.btc_alignment_mode)
    if body.btc_alignment_neutral_min_confidence is not None:
        _upsert_setting(
            db, "btc_alignment_neutral_min_confidence", str(body.btc_alignment_neutral_min_confidence)
        )
    if body.btc_filter_source is not None:
        _upsert_setting(db, "btc_filter_source", body.btc_filter_source)
    if body.tp_max_rr is not None:
        _upsert_setting(db, "tp_max_rr", str(body.tp_max_rr))

    db.commit()
    await _reconcile_realtime_trackers()
    ws_manager.broadcast_from_sync("config_updated", {"source": "scanner"})
    return _build_scanner_settings_out(db)


@app.post("/api/telegram/test", response_model=TelegramTestResponse)
async def test_telegram_notification(body: TelegramTestRequest, db: Session = Depends(get_db)):
    """Send a test Telegram message using provided credentials or saved DB credentials."""
    rt_cfg = resolve_runtime_settings(db)
    db.close()
    token = (body.bot_token or "").strip() or str(rt_cfg.get("telegram_bot_token") or "").strip()
    chat_id = (body.chat_id or "").strip() or str(rt_cfg.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return TelegramTestResponse(
            success=False,
            message="Isi Telegram Bot Token dan Chat ID terlebih dahulu.",
        )
    res = await test_telegram_connection(token, chat_id)
    return TelegramTestResponse(success=bool(res["success"]), message=str(res["message"]))


@app.get("/api/mexc/pairs")
async def list_mexc_pairs(db: Session = Depends(get_db)):
    """Fetch active USDT-M futures pairs from MEXC sorted by 24h quote volume."""
    rt_cfg = resolve_runtime_settings(db)
    db.close()
    try:
        async with MexcPublicClient(
            base_url=rt_cfg["mexc_base_url"],
            proxy_url=rt_cfg["mexc_proxy_url"],
            max_concurrency=rt_cfg["mexc_max_concurrency"],
        ) as mexc:
            contracts, tickers = await asyncio.gather(
                mexc.get_active_usdt_contracts(),
                mexc.get_all_tickers(),
            )
    except httpx.ConnectError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal terhubung ke MEXC ({rt_cfg['mexc_base_url']}): {exc}",
        ) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal memuat daftar pair dari MEXC: {exc}",
        ) from exc

    items: list[dict[str, Any]] = []
    for c in contracts:
        sym = c.get("symbol")
        if not sym or sym not in tickers:
            continue
        t = tickers[sym]
        last_price = float(t.get("lastPrice") or 0.0)
        if last_price <= 0:
            continue
        items.append(
            {
                "symbol": sym,
                "last_price": last_price,
                "amount24": float(t.get("amount24") or 0.0),
                "rise_fall_rate": float(t.get("riseFallRate") or 0.0),
            }
        )
    items.sort(key=lambda x: x["amount24"], reverse=True)
    return {"total": len(items), "items": items}


@app.get("/api/mexc/account", response_model=MexcAccountOut)
async def get_mexc_account_status(db: Session = Depends(get_db)):
    """Check MEXC Futures private API connectivity, USDT balance, and active safety caps."""
    rt_cfg = resolve_runtime_settings(db)
    db.close()
    base_url = str(rt_cfg["mexc_base_url"])
    client = _build_mexc_private_client(rt_cfg)

    base_resp = MexcAccountOut(
        configured=client.is_configured,
        connected=False,
        trading_enabled=bool(rt_cfg["mexc_trading_enabled"]),
        api_key_masked=mask_api_key(client.api_key),
        base_url=base_url,
        max_risk_usdt=float(rt_cfg["mexc_max_risk_usdt"]),
        max_margin_usdt=float(rt_cfg["mexc_max_margin_usdt"]),
        max_leverage=int(rt_cfg["mexc_max_leverage"]),
    )

    if not bool(rt_cfg.get("mexc_private_enabled", True)):
        base_resp.configured = False
        base_resp.connected = False
        base_resp.trading_enabled = False
        base_resp.error = "Koneksi Private API MEXC sedang dinonaktifkan di Settings."
        return base_resp

    if not client.is_configured:
        base_resp.error = "MEXC API Key & Secret belum diatur di Settings (MEXC Futures Trading)."
        return base_resp

    try:
        async with client:
            usdt, positions = await asyncio.gather(
                client.get_usdt_asset(),
                client.get_open_positions(),
            )
    except MexcPrivateError as exc:
        base_resp.error = str(exc)
        return base_resp
    except Exception as exc:
        base_resp.error = f"Gagal memeriksa akun MEXC: {exc}"
        return base_resp

    base_resp.connected = True
    base_resp.open_positions_count = len(positions)
    if usdt:
        base_resp.usdt_available = float(usdt.get("availableBalance") or 0.0)
        base_resp.usdt_equity = float(usdt.get("equity") or 0.0)
        base_resp.usdt_position_margin = float(usdt.get("positionMargin") or 0.0)
        base_resp.usdt_frozen = float(usdt.get("frozenBalance") or 0.0)
    else:
        base_resp.usdt_available = 0.0
        base_resp.usdt_equity = 0.0
        base_resp.usdt_position_margin = 0.0
        base_resp.usdt_frozen = 0.0
    return base_resp


_USDT_IDR_CACHE: dict[str, Any] = {"rate": None, "source": None, "fetched_at_mono": 0.0}
_USDT_IDR_TTL_SECONDS = 900.0


@app.get("/api/market/usdt-idr")
async def get_usdt_idr_rate():
    """Return cached live USDT/IDR exchange rate for displaying IDR equivalents of MEXC Margin & PNL."""
    now_mono = time.monotonic()
    cached_rate = _USDT_IDR_CACHE.get("rate")
    if cached_rate is not None and (now_mono - float(_USDT_IDR_CACHE.get("fetched_at_mono") or 0.0)) < _USDT_IDR_TTL_SECONDS:
        return {"rate": cached_rate, "source": _USDT_IDR_CACHE.get("source"), "cached": True}

    rate: Optional[float] = None
    source: Optional[str] = None
    async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as http:
        try:
            r = await http.get("https://indodax.com/api/ticker/usdtidr")
            if r.status_code == 200:
                payload = r.json()
                last_val = float((payload.get("ticker") or {}).get("last") or 0.0)
                if last_val > 1000.0:
                    rate = last_val
                    source = "indodax"
        except Exception as exc:
            log.debug("Indodax USDT/IDR fetch failed: %s", exc)

        if rate is None:
            try:
                r = await http.get("https://open.er-api.com/v6/latest/USD")
                if r.status_code == 200:
                    payload = r.json()
                    idr_val = float((payload.get("rates") or {}).get("IDR") or 0.0)
                    if idr_val > 1000.0:
                        rate = idr_val
                        source = "open.er-api.com"
            except Exception as exc:
                log.debug("open.er-api.com USD/IDR fetch failed: %s", exc)

    if rate is not None:
        _USDT_IDR_CACHE["rate"] = round(rate, 2)
        _USDT_IDR_CACHE["source"] = source
        _USDT_IDR_CACHE["fetched_at_mono"] = now_mono
        return {"rate": _USDT_IDR_CACHE["rate"], "source": source, "cached": False}

    return {
        "rate": cached_rate,
        "source": _USDT_IDR_CACHE.get("source") or "unavailable",
        "cached": cached_rate is not None,
    }


ORDER_ACTIONABLE_STATUSES = ("OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN")


@app.post("/api/setups/{setup_id}/order/preview", response_model=OrderPreviewOut)
async def preview_setup_order(
    setup_id: int,
    payload: OrderPreviewRequest,
    db: Session = Depends(get_db),
):
    """Calculate MEXC contract volume, rounded Entry/SL/TP, fees, balance & slippage guards."""
    setup = db.get(TradeSetup, setup_id)
    if not setup:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan.")
    if setup.status not in ORDER_ACTIONABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Setup berstatus {setup.status} tidak dapat dibuatkan order MEXC.",
        )

    rt_cfg = resolve_runtime_settings(db)
    setup_symbol = setup.symbol
    setup_decision = setup.decision
    setup_status = setup.status
    setup_entry_price = setup.entry_price
    setup_manual_entry_price = setup.manual_entry_price
    setup_stop_loss = setup.stop_loss
    setup_take_profit = setup.take_profit
    setup_features_snapshot = setup.features_snapshot
    db.close()
    client = _build_mexc_private_client(rt_cfg)

    available_balance: float | None = None
    existing_positions: list[dict[str, Any]] = []
    private_warning: str | None = None

    try:
        async with client:
            if client.is_configured:
                results = await asyncio.gather(
                    client.get_contract_detail(setup_symbol),
                    client.get_ticker(setup_symbol),
                    client.get_usdt_asset(),
                    client.get_open_positions(setup_symbol),
                    return_exceptions=True,
                )
                detail_res, ticker_res, usdt_res, pos_res = results
                if isinstance(detail_res, Exception):
                    raise detail_res
                if isinstance(ticker_res, Exception):
                    raise ticker_res
                contract_detail = detail_res
                ticker = ticker_res
                if isinstance(usdt_res, Exception):
                    private_warning = f"Gagal membaca saldo MEXC: {usdt_res}"
                elif isinstance(usdt_res, dict):
                    available_balance = float(usdt_res.get("availableBalance") or 0.0)
                else:
                    available_balance = 0.0
                if isinstance(pos_res, Exception):
                    private_warning = private_warning or f"Gagal membaca posisi eksisting MEXC: {pos_res}"
                elif isinstance(pos_res, list):
                    existing_positions = pos_res
            else:
                contract_detail, ticker = await asyncio.gather(
                    client.get_contract_detail(setup_symbol),
                    client.get_ticker(setup_symbol),
                )
                private_warning = "MEXC API Key belum diatur di Settings (preview berjalan tanpa cek saldo & posisi)."
    except MexcPrivateError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal memuat data kontrak/harga MEXC untuk {setup_symbol}: {exc}",
        ) from exc

    last_price = float(ticker.get("lastPrice") or 0.0)
    planned_entry = float(
        payload.entry_price_override
        if payload.entry_price_override is not None
        else (setup_manual_entry_price if setup_manual_entry_price is not None else setup_entry_price)
    )
    planned_sl = float(payload.stop_loss_override if payload.stop_loss_override is not None else setup_stop_loss)
    planned_tp = float(payload.take_profit_override if payload.take_profit_override is not None else setup_take_profit)

    atr14_ltf: float | None = None
    if isinstance(setup_features_snapshot, dict):
        ltf_snap = setup_features_snapshot.get("ltf_15m")
        if isinstance(ltf_snap, dict) and ltf_snap.get("atr14"):
            try:
                atr14_ltf = float(ltf_snap["atr14"])
            except (TypeError, ValueError):
                atr14_ltf = None

    preview = compute_order_preview(
        symbol=setup_symbol,
        decision=setup_decision,
        setup_status=setup_status,
        setup_entry_price=planned_entry,
        setup_stop_loss=planned_sl,
        setup_take_profit=planned_tp,
        last_price=last_price,
        contract_detail=contract_detail,
        sizing_mode=payload.sizing_mode,
        amount_usdt=payload.amount_usdt,
        leverage=payload.leverage,
        open_type=payload.open_type,
        order_type=payload.order_type,
        atr14_ltf=atr14_ltf,
        available_balance_usdt=available_balance,
        existing_positions=existing_positions,
        max_risk_usdt=float(rt_cfg["mexc_max_risk_usdt"]),
        max_margin_usdt=float(rt_cfg["mexc_max_margin_usdt"]),
        max_leverage_cap=int(rt_cfg["mexc_max_leverage"]),
        max_slippage_pct=payload.max_slippage_pct,
    )
    if private_warning:
        preview.warnings.append(private_warning)

    return OrderPreviewOut(
        setup_id=setup_id,
        setup_status=setup_status,
        trading_enabled=bool(rt_cfg["mexc_trading_enabled"]),
        **preview.__dict__,
    )


ACTIVE_ORDER_EXECUTION_STATUSES = ("LIMIT_PENDING", "FILLED", "PARTIAL")


@app.post("/api/setups/{setup_id}/order", response_model=OrderExecutionOut)
async def execute_setup_order(
    setup_id: int,
    payload: OrderExecuteRequest,
    db: Session = Depends(get_db),
):
    """Execute a live LIMIT or MARKET order on MEXC Futures with safety caps & anti-double-order."""
    rt_cfg = resolve_runtime_settings(db)
    if not bool(rt_cfg["mexc_trading_enabled"]):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Live trading MEXC sedang nonaktif (aktifkan Live Trading di menu Settings).",
        )
    if not payload.confirm_execute:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Konfirmasi eksplisit (confirm_execute=true) wajib diberikan sebelum mengirim order asli.",
        )

    setup = db.get(TradeSetup, setup_id)
    if not setup:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan.")
    if setup.status not in ORDER_ACTIONABLE_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Setup berstatus {setup.status} tidak dapat dieksekusi ke MEXC.",
        )

    # Anti-double-order check
    existing_active = (
        db.query(OrderExecution)
        .filter(
            OrderExecution.setup_id == setup.id,
            OrderExecution.status.in_(ACTIVE_ORDER_EXECUTION_STATUSES),
        )
        .first()
    )
    if existing_active is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Setup #{setup.id} sudah memiliki order MEXC aktif "
                f"(status={existing_active.status}, order_id={existing_active.mexc_order_id})."
            ),
        )

    rt_cfg = resolve_runtime_settings(db)
    client = _build_mexc_private_client(rt_cfg)
    if not client.is_configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MEXC API Key dan Secret belum dikonfigurasi di Settings (MEXC Futures Trading).",
        )

    try:
        async with client:
            contract_detail, ticker, usdt, positions = await asyncio.gather(
                client.get_contract_detail(setup.symbol),
                client.get_ticker(setup.symbol),
                client.get_usdt_asset(),
                client.get_open_positions(setup.symbol),
            )
            last_price = float(ticker.get("lastPrice") or 0.0)
            available_balance = float(usdt.get("availableBalance") or 0.0) if isinstance(usdt, dict) else 0.0

            planned_entry = float(
                payload.entry_price_override
                if payload.entry_price_override is not None
                else (setup.manual_entry_price if setup.manual_entry_price is not None else setup.entry_price)
            )
            planned_sl = float(payload.stop_loss_override if payload.stop_loss_override is not None else setup.stop_loss)
            planned_tp = float(payload.take_profit_override if payload.take_profit_override is not None else setup.take_profit)

            atr14_ltf: float | None = None
            if isinstance(setup.features_snapshot, dict):
                ltf_snap = setup.features_snapshot.get("ltf_15m")
                if isinstance(ltf_snap, dict) and ltf_snap.get("atr14"):
                    try:
                        atr14_ltf = float(ltf_snap["atr14"])
                    except (TypeError, ValueError):
                        atr14_ltf = None

            preview = compute_order_preview(
                symbol=setup.symbol,
                decision=setup.decision,
                setup_status=setup.status,
                setup_entry_price=planned_entry,
                setup_stop_loss=planned_sl,
                setup_take_profit=planned_tp,
                last_price=last_price,
                contract_detail=contract_detail,
                sizing_mode=payload.sizing_mode,
                amount_usdt=payload.amount_usdt,
                leverage=payload.leverage,
                open_type=payload.open_type,
                order_type=payload.order_type,
                atr14_ltf=atr14_ltf,
                available_balance_usdt=available_balance,
                existing_positions=positions,
                max_risk_usdt=float(rt_cfg["mexc_max_risk_usdt"]),
                max_margin_usdt=float(rt_cfg["mexc_max_margin_usdt"]),
                max_leverage_cap=int(rt_cfg["mexc_max_leverage"]),
                max_slippage_pct=payload.max_slippage_pct,
            )
            if not preview.can_execute:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Validasi order gagal: " + " | ".join(preview.errors),
                )

            external_oid = f"scan_{setup.id}_{int(time.time() * 1000)}"
            side_str = "OPEN_LONG" if setup.decision == "LONG" else "OPEN_SHORT"
            side_int = 1 if setup.decision == "LONG" else 3
            order_type_int = 1 if preview.order_type == "LIMIT" else 5
            open_type_int = 1 if preview.open_type == "ISOLATED" else 2

            # Best-effort leverage alignment before order submission
            try:
                await client.change_leverage(
                    symbol=setup.symbol,
                    leverage=preview.leverage,
                    open_type=open_type_int,
                    position_type=1 if setup.decision == "LONG" else 2,
                )
            except MexcPrivateError as lev_exc:
                log.warning("MEXC change_leverage warning for %s: %s", setup.symbol, lev_exc)

            try:
                raw_resp = await client.submit_order(
                    symbol=setup.symbol,
                    price=preview.exec_entry_price,
                    vol=preview.vol,
                    side=side_int,
                    order_type=order_type_int,
                    open_type=open_type_int,
                    leverage=preview.leverage,
                    stop_loss_price=preview.stop_loss,
                    take_profit_price=preview.take_profit,
                    external_oid=external_oid,
                )
            except MexcPrivateError as submit_exc:
                failed_row = OrderExecution(
                    setup_id=setup.id,
                    external_oid=external_oid,
                    symbol=setup.symbol,
                    side=side_str,
                    order_type=preview.order_type,
                    open_type=preview.open_type,
                    leverage=preview.leverage,
                    vol=Decimal(str(preview.vol)),
                    margin_usdt=Decimal(f"{preview.estimated_margin_usdt:.8f}"),
                    risk_usdt=Decimal(f"{preview.estimated_loss_usdt:.8f}"),
                    entry_price=Decimal(f"{preview.exec_entry_price:.8f}"),
                    stop_loss=Decimal(f"{preview.stop_loss:.8f}"),
                    take_profit=Decimal(f"{preview.take_profit:.8f}"),
                    status="FAILED",
                    error_message=str(submit_exc),
                    raw_response=submit_exc.raw_payload if isinstance(submit_exc.raw_payload, dict) else {"raw": str(submit_exc.raw_payload)},
                )
                db.add(failed_row)
                db.commit()
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Order ditolak MEXC: {submit_exc}",
                ) from submit_exc

            mexc_order_id = (
                str(raw_resp.get("orderId") or raw_resp.get("data") or raw_resp)
                if isinstance(raw_resp, dict)
                else str(raw_resp)
            )

            # Check immediate fill status (especially for MARKET or crossing LIMIT)
            order_info: dict[str, Any] = {}
            try:
                order_info = await client.get_order(mexc_order_id)
            except Exception as info_exc:
                log.warning("Could not fetch immediate MEXC order detail %s: %s", mexc_order_id, info_exc)

            mexc_state = int(order_info.get("state") or 0) if isinstance(order_info, dict) else 0
            deal_avg = float(order_info.get("dealAvgPrice") or 0.0) if isinstance(order_info, dict) else 0.0
            is_filled = preview.order_type == "MARKET" or mexc_state == 3
            now = utcnow()
            eff_fill_px = (deal_avg or preview.exec_entry_price) if is_filled else preview.exec_entry_price

            tp50_target_px: float | None = None
            tp50_order_id: str | None = None
            tp50_note: str | None = None
            requested_mode = payload.auto_tp50_mode
            if requested_mode == "NONE" and payload.auto_tp50_bep:
                requested_mode = "TP50_AND_BEP"

            effective_auto_mode = "NONE"
            target_pct = TP50_TARGET_PCT  # Partial TP selalu di 50% menuju TP (setting Saran SL→BEP dihapus)

            if requested_mode == "TP50_AND_BEP":
                close_vol = compute_partial_close_vol(preview.vol, preview.vol_unit, preview.min_vol)
                if close_vol > 0:
                    effective_auto_mode = "TP50_AND_BEP"
                    tp50_target_px = compute_tp50_price(
                        eff_fill_px,
                        preview.take_profit,
                        preview.price_unit,
                        tp_pct=target_pct,
                    )
                    if is_filled:
                        close_side_int = 4 if setup.decision == "LONG" else 2  # 4=close long, 2=close short
                        try:
                            tp50_resp = await client.submit_order(
                                symbol=setup.symbol,
                                price=tp50_target_px,
                                vol=close_vol,
                                side=close_side_int,
                                order_type=1,  # LIMIT close
                                open_type=open_type_int,
                                leverage=preview.leverage,
                                external_oid=f"tp50_{setup.id}_{int(time.time() * 1000)}",
                            )
                            tp50_order_id = (
                                str(tp50_resp.get("orderId") or tp50_resp.get("data") or tp50_resp)
                                if isinstance(tp50_resp, dict)
                                else str(tp50_resp)
                            )
                            tp50_note = (
                                f"Auto Partial TP 50% Limit dipasang di MEXC @ {tp50_target_px:g} "
                                f"({close_vol:g} kontrak, id={tp50_order_id})"
                            )
                        except Exception as tp50_exc:
                            log.warning("Failed to place Auto TP 50%% limit order for %s: %s", setup.symbol, tp50_exc)
                            # Tanpa partial, SL tidak digeser ke BEP (replay: SL→BEP saja menurunkan hasil).
                            effective_auto_mode = "NONE"
                            tp50_target_px = None
                            tp50_note = (
                                f"Gagal pasang Limit Partial TP 50% di MEXC ({tp50_exc}); "
                                "otomatisasi dibatalkan, SL awal tetap."
                            )

            effective_auto_tp50_bep = effective_auto_mode != "NONE"

            order_row = OrderExecution(
                setup_id=setup.id,
                external_oid=external_oid,
                symbol=setup.symbol,
                side=side_str,
                order_type=preview.order_type,
                open_type=preview.open_type,
                leverage=preview.leverage,
                vol=Decimal(str(preview.vol)),
                margin_usdt=Decimal(f"{preview.estimated_margin_usdt:.8f}"),
                risk_usdt=Decimal(f"{preview.estimated_loss_usdt:.8f}"),
                entry_price=Decimal(f"{preview.exec_entry_price:.8f}"),
                avg_fill_price=Decimal(f"{eff_fill_px:.8f}") if is_filled else None,
                stop_loss=Decimal(f"{preview.stop_loss:.8f}"),
                take_profit=Decimal(f"{preview.take_profit:.8f}"),
                mexc_order_id=mexc_order_id,
                auto_tp50_bep=effective_auto_tp50_bep,
                auto_tp50_mode=effective_auto_mode,
                tp50_order_id=tp50_order_id,
                tp50_target_price=Decimal(f"{tp50_target_px:.8f}") if tp50_target_px is not None else None,
                status="FILLED" if is_filled else "LIMIT_PENDING",
                filled_at=now if is_filled else None,
                raw_response={
                    "submit": raw_resp,
                    "order": order_info,
                    "contract_size": float(preview.contract_size),
                    "synced_margin_usdt": round(float(preview.estimated_margin_usdt), 8),
                },
            )
            db.add(order_row)

            hist = ensure_created_history(setup)
            if is_filled:
                fill_px = eff_fill_px
                setup.manual_entry_price = Decimal(f"{fill_px:.8f}")
                setup.entry_hit_at = setup.entry_hit_at or now
                if setup.status == "OPEN":
                    setup.status = "ENTRY_HIT"
                hist.append(
                    {
                        "at": now.isoformat(),
                        "event": "MEXC_ORDER_FILLED",
                        "status": setup.status,
                        "price": round(fill_px, 8),
                        "note": (
                            f"MEXC {preview.order_type} Order Filled @ {fill_px:g} "
                            f"(vol={preview.vol:g}, {preview.leverage}x {preview.open_type}, id={mexc_order_id})"
                        ),
                    }
                )
                if tp50_note:
                    hist.append(
                        {
                            "at": now.isoformat(),
                            "event": "MEXC_TP50_ORDER_PLACED",
                            "status": setup.status,
                            "price": round(tp50_target_px, 8) if tp50_target_px else round(fill_px, 8),
                            "note": tp50_note,
                        }
                    )
            else:
                auto_lbl = (
                    f" • Auto TP50+BEP aktif (target {tp50_target_px:g})"
                    if effective_auto_mode == "TP50_AND_BEP" and tp50_target_px
                    else ""
                )
                hist.append(
                    {
                        "at": now.isoformat(),
                        "event": "MEXC_ORDER_PLACED",
                        "status": setup.status,
                        "price": round(preview.exec_entry_price, 8),
                        "note": (
                            f"MEXC LIMIT Order dipasang @ {preview.exec_entry_price:g} "
                            f"(vol={preview.vol:g}, {preview.leverage}x {preview.open_type}, id={mexc_order_id}){auto_lbl}"
                        ),
                    }
                )
            setup.status_history = hist
            setup.updated_at = now

            db.commit()
            db.refresh(order_row)
            return OrderExecutionOut.model_validate(order_row)
    except HTTPException:
        raise
    except MexcPrivateError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal mengeksekusi order ke MEXC: {exc}",
        ) from exc


@app.post("/api/setups/{setup_id}/order/cancel", response_model=OrderExecutionOut)
async def cancel_setup_order(
    setup_id: int,
    db: Session = Depends(get_db),
):
    """Cancel an active LIMIT_PENDING MEXC Futures order linked to a TradeSetup."""
    rt_cfg = resolve_runtime_settings(db)
    if not bool(rt_cfg["mexc_trading_enabled"]):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Live trading MEXC sedang nonaktif (aktifkan Live Trading di menu Settings).",
        )

    setup = db.get(TradeSetup, setup_id)
    if not setup:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan.")

    order_row = (
        db.query(OrderExecution)
        .filter(
            OrderExecution.setup_id == setup.id,
            OrderExecution.status == "LIMIT_PENDING",
        )
        .order_by(desc(OrderExecution.created_at))
        .first()
    )
    if not order_row or not order_row.mexc_order_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tidak ada order MEXC berstatus LIMIT_PENDING untuk setup ini.",
        )

    rt_cfg = resolve_runtime_settings(db)
    client = _build_mexc_private_client(rt_cfg)
    try:
        async with client:
            cancel_resp = await client.cancel_order(order_row.mexc_order_id)
    except MexcPrivateError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal membatalkan order di MEXC: {exc}",
        ) from exc

    now = utcnow()
    order_row.status = "CANCELED"
    raw = dict(order_row.raw_response or {})
    raw["cancel"] = cancel_resp
    order_row.raw_response = raw
    order_row.updated_at = now

    hist = ensure_created_history(setup)
    hist.append(
        {
            "at": now.isoformat(),
            "event": "MEXC_ORDER_CANCELED",
            "status": setup.status,
            "price": float(order_row.entry_price),
            "note": f"MEXC LIMIT Order dibatalkan (id={order_row.mexc_order_id})",
        }
    )
    setup.status_history = hist
    setup.updated_at = now

    db.commit()
    db.refresh(order_row)
    return OrderExecutionOut.model_validate(order_row)


@app.post("/api/setups/{setup_id}/order/close", response_model=OrderExecutionOut)
async def close_setup_position(
    setup_id: int,
    db: Session = Depends(get_db),
):
    """Market-close 100% of the remaining open MEXC Futures position linked to a TradeSetup."""
    rt_cfg = resolve_runtime_settings(db)
    if not bool(rt_cfg["mexc_trading_enabled"]):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Live trading MEXC sedang nonaktif (aktifkan Live Trading di menu Settings).",
        )

    setup = db.get(TradeSetup, setup_id)
    if not setup:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan.")

    order_row = (
        db.query(OrderExecution)
        .filter(
            OrderExecution.setup_id == setup.id,
            OrderExecution.status.in_(("FILLED", "PARTIAL")),
        )
        .order_by(desc(OrderExecution.created_at))
        .first()
    )
    if not order_row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tidak ada posisi MEXC aktif (FILLED/PARTIAL) untuk setup ini.",
        )

    client = _build_mexc_private_client(rt_cfg)
    if not client.is_configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MEXC API Key & Secret belum dikonfigurasi di Settings.",
        )

    expected_pos_type = 1 if order_row.side == "OPEN_LONG" else 2
    close_side_int = 4 if order_row.side == "OPEN_LONG" else 2  # 4=close long, 2=close short
    open_type_int = 1 if str(order_row.open_type or "ISOLATED").upper() == "ISOLATED" else 2

    async with tracker_sync_lock:
        close_resp: Any = None
        closed_vol = 0.0
        last_price = 0.0
        hist_pos: dict[str, Any] | None = None
        try:
            async with client:
                open_positions = await client.get_open_positions(order_row.symbol)
                active_pos = None
                for pos in open_positions:
                    if not isinstance(pos, dict):
                        continue
                    sym_p = str(pos.get("symbol") or "").upper()
                    pt = int(pos.get("positionType") or 0)
                    hv = float(pos.get("holdVol") or 0.0)
                    if sym_p == order_row.symbol.upper() and pt == expected_pos_type and hv > 0:
                        active_pos = pos
                        break

                try:
                    ticker = await client.get_ticker(order_row.symbol)
                    last_price = float(ticker.get("lastPrice") or 0.0)
                except Exception:
                    last_price = float(order_row.avg_fill_price or order_row.entry_price)

                if active_pos is not None:
                    closed_vol = float(active_pos.get("holdVol") or 0.0)
                    # Best-effort cancel remaining TP50 limit order if any
                    if order_row.tp50_order_id and order_row.auto_tp50_executed_at is None:
                        try:
                            await client.cancel_order(order_row.tp50_order_id)
                        except Exception as cancel_exc:
                            log.debug("Could not cancel TP50 order %s before manual close: %s", order_row.tp50_order_id, cancel_exc)

                    close_resp = await client.submit_order(
                        symbol=order_row.symbol,
                        price=last_price if last_price > 0 else float(order_row.entry_price),
                        vol=closed_vol,
                        side=close_side_int,
                        order_type=5,  # MARKET close all remaining contracts
                        open_type=open_type_int,
                        leverage=int(order_row.leverage),
                        external_oid=f"close_{setup.id}_{int(time.time() * 1000)}",
                    )
                    # Brief pause so MEXC settles closed position history
                    await asyncio.sleep(0.6)

                try:
                    hist_list = await client.get_history_positions(order_row.symbol, page_size=5)
                    for item in hist_list:
                        if isinstance(item, dict) and int(item.get("positionType") or 0) == expected_pos_type:
                            hist_pos = item
                            break
                except Exception as hist_exc:
                    log.debug("Could not fetch MEXC history position after manual close for %s: %s", order_row.symbol, hist_exc)
        except MexcPrivateError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Gagal menutup posisi di MEXC: {exc}",
            ) from exc

        now = utcnow()
        eff_entry = float(order_row.avg_fill_price or setup.manual_entry_price or setup.entry_price)
        close_px = float(
            (hist_pos.get("closeAvgPrice") if hist_pos else None)
            or last_price
            or eff_entry
        )
        has_hist_pnl = bool(
            hist_pos and (hist_pos.get("realised") is not None or hist_pos.get("closeProfitLoss") is not None)
        )
        realized_pnl = float(
            (hist_pos.get("realised") if hist_pos and hist_pos.get("realised") is not None else None)
            or (hist_pos.get("closeProfitLoss") if hist_pos else 0.0)
            or 0.0
        )
        fee_usdt = abs(float((hist_pos.get("totalFee") if hist_pos else 0.0) or 0.0))

        # Classify setup final status cleanly: BEP / CLOSED_MANUAL_TP / CLOSED_MANUAL_CL
        is_long = setup.decision != "SHORT"
        price_diff_pct = ((close_px - eff_entry) / eff_entry) if eff_entry > 0 else 0.0
        favorable = price_diff_pct if is_long else -price_diff_pct
        if has_hist_pnl:
            bep_tol = max(0.05, fee_usdt * 1.5)
            if abs(realized_pnl) <= bep_tol:
                new_status = "BEP"
            elif realized_pnl > 0:
                new_status = "CLOSED_MANUAL_TP"
            else:
                new_status = "CLOSED_MANUAL_CL"
        else:
            if abs(favorable) <= 0.0015:
                new_status = "BEP"
            elif favorable > 0:
                new_status = "CLOSED_MANUAL_TP"
            else:
                new_status = "CLOSED_MANUAL_CL"

        order_row.status = "CLOSED"
        order_row.avg_close_price = Decimal(f"{close_px:.8f}")
        order_row.realized_pnl_usdt = Decimal(f"{realized_pnl:.8f}")
        order_row.fee_usdt = Decimal(f"{fee_usdt:.8f}")
        order_row.close_reason = "MANUAL_CLOSE"
        order_row.closed_at = now
        order_row.updated_at = now
        raw = dict(order_row.raw_response or {})
        raw["manual_close"] = close_resp
        raw["closed_position"] = hist_pos
        raw["synced_hold_vol"] = 0.0
        raw["synced_unrealized_pnl_usdt"] = None
        raw["synced_unrealized_roe_pct"] = None
        raw["synced_fair_price"] = None
        order_row.raw_response = raw

        setup.status = new_status
        setup.resolved_price = Decimal(f"{close_px:.8f}")
        setup.resolved_at = now
        setup.unrealized_pnl_pct = None
        setup.updated_at = now

        vol_txt = f"{closed_vol:g} kontrak" if closed_vol > 0 else "posisi sudah tertutup di MEXC"
        hist = ensure_created_history(setup)
        hist.append(
            {
                "at": now.isoformat(),
                "event": "MEXC_MANUAL_CLOSE",
                "status": new_status,
                "price": close_px,
                "note": (
                    f"Close Position penuh ke MEXC ({vol_txt}) @ {close_px:g} | "
                    f"Status: {new_status} | Realized PnL: {realized_pnl:+.4f} USDT | Fee: {fee_usdt:.4f} USDT"
                ),
            }
        )
        setup.status_history = hist
        db.commit()
        db.refresh(order_row)

        await notify_mexc_position_closed(
            rt_cfg,
            symbol=setup.symbol,
            decision=setup.decision,
            new_status=new_status,
            close_reason="MANUAL_CLOSE",
            close_price=close_px,
            realized_pnl=realized_pnl,
            fee_usdt=fee_usdt,
        )
        await ws_manager.broadcast(
            "setup_updated",
            {"setup_id": setup.id, "symbol": setup.symbol, "status": new_status},
        )
        return OrderExecutionOut.model_validate(order_row)


@app.post("/api/setups/{setup_id}/order/sync", response_model=OrderExecutionOut)
async def sync_setup_order_from_mexc(
    setup_id: int,
    db: Session = Depends(get_db),
):
    """Link an existing open position or pending LIMIT order on MEXC (same symbol + direction) to this TradeSetup."""
    setup = db.get(TradeSetup, setup_id)
    if not setup:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan.")

    if setup.status not in ("OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Setup berstatus {setup.status} tidak dapat ditautkan ke posisi/order MEXC.",
        )

    existing_own = (
        db.query(OrderExecution)
        .filter(
            OrderExecution.setup_id == setup.id,
            OrderExecution.status.in_(("LIMIT_PENDING", "FILLED", "PARTIAL")),
        )
        .first()
    )
    if existing_own:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Setup ini sudah tertaut ke order/posisi MEXC (status: {existing_own.status}).",
        )

    rt_cfg = resolve_runtime_settings(db)
    client = _build_mexc_private_client(rt_cfg)
    if not client.is_configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="MEXC API Key & Secret belum dikonfigurasi di Settings.",
        )

    is_long = str(setup.decision or "LONG").upper() != "SHORT"
    expected_side_str = "OPEN_LONG" if is_long else "OPEN_SHORT"
    expected_pos_type = 1 if is_long else 2
    expected_order_side_int = 1 if is_long else 3

    async with tracker_sync_lock:
        try:
            async with client:
                open_positions = await client.get_open_positions(setup.symbol)
                active_pos = None
                for pos in open_positions:
                    if not isinstance(pos, dict):
                        continue
                    sym_p = str(pos.get("symbol") or "").upper()
                    pt = int(pos.get("positionType") or 0)
                    hv = float(pos.get("holdVol") or 0.0)
                    if sym_p == setup.symbol.upper() and pt == expected_pos_type and hv > 0:
                        active_pos = pos
                        break

                stop_orders: list[dict[str, Any]] = []
                pending_orders: list[dict[str, Any]] = []
                synced_contract_size: Optional[float] = None
                synced_fair_price: Optional[float] = None
                if active_pos is not None:
                    try:
                        stop_orders = await client.get_stop_orders(setup.symbol, is_finished=0)
                    except Exception as exc:
                        log.debug("Sync could not fetch stop orders for %s: %s", setup.symbol, exc)
                    try:
                        detail = await client.get_contract_detail(setup.symbol)
                        cs_val = float(detail.get("contractSize") or 0.0) if isinstance(detail, dict) else 0.0
                        if cs_val > 0:
                            synced_contract_size = cs_val
                    except Exception as exc:
                        log.debug("Sync could not fetch contract detail for %s: %s", setup.symbol, exc)
                    try:
                        tk = await client.get_ticker(setup.symbol)
                        fp_val = float(tk.get("fairPrice") or tk.get("lastPrice") or 0.0) if isinstance(tk, dict) else 0.0
                        if fp_val > 0:
                            synced_fair_price = fp_val
                    except Exception as exc:
                        log.debug("Sync could not fetch ticker for %s: %s", setup.symbol, exc)
                else:
                    try:
                        pending_orders = await client.get_open_orders(setup.symbol, page_size=20)
                    except Exception as exc:
                        log.debug("Sync could not fetch open orders for %s: %s", setup.symbol, exc)
        except MexcPrivateError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Gagal membaca posisi/order dari MEXC: {exc}",
            ) from exc

        now = utcnow()

        # Priority 1: Link active open position on MEXC
        if active_pos is not None:
            dup_pos = (
                db.query(OrderExecution)
                .filter(
                    OrderExecution.symbol == setup.symbol,
                    OrderExecution.side == expected_side_str,
                    OrderExecution.status.in_(("FILLED", "PARTIAL")),
                )
                .first()
            )
            if dup_pos:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Posisi {setup.symbol} ({setup.decision}) di MEXC sudah tertaut ke Setup #{dup_pos.setup_id}.",
                )

            hold_vol = float(active_pos.get("holdVol") or 0.0)
            entry_px = float(
                active_pos.get("openAvgPrice")
                or active_pos.get("holdAvgPrice")
                or setup.manual_entry_price
                or setup.entry_price
            )
            leverage = max(1, int(active_pos.get("leverage") or 1))
            open_type_str = "CROSS" if int(active_pos.get("openType") or 1) == 2 else "ISOLATED"
            margin_usdt = float(active_pos.get("im") or active_pos.get("oim") or 0.0)
            pos_id = str(active_pos.get("positionId") or "")

            sl_px = float(setup.stop_loss)
            tp_px = float(setup.take_profit)
            stop_oid: Optional[str] = None
            for so in stop_orders:
                if not isinstance(so, dict):
                    continue
                so_pt = int(so.get("positionType") or 0)
                if so_pt in (0, expected_pos_type):
                    if float(so.get("stopLossPrice") or 0.0) > 0:
                        sl_px = float(so["stopLossPrice"])
                    if float(so.get("takeProfitPrice") or 0.0) > 0:
                        tp_px = float(so["takeProfitPrice"])
                    stop_oid = str(so.get("id") or so.get("orderId") or "") or None
                    break

            synced_realised_val: Optional[float] = None
            if active_pos.get("realised") is not None:
                try:
                    synced_realised_val = round(float(active_pos["realised"]), 8)
                except (TypeError, ValueError):
                    synced_realised_val = None
            mexc_upnl_fb = (
                active_pos.get("unrealised")
                if active_pos.get("unrealised") is not None
                else active_pos.get("unrealizedPnl")
            )
            synced_upnl, synced_roe = compute_mexc_position_pnl(
                side=expected_side_str,
                hold_vol=hold_vol,
                entry_price=entry_px,
                fair_price=synced_fair_price,
                contract_size=synced_contract_size,
                margin_usdt=margin_usdt if margin_usdt > 0 else None,
                mexc_unrealized_fallback=mexc_upnl_fb,
            )

            order_row = OrderExecution(
                setup_id=setup.id,
                external_oid=f"sync_pos_{setup.id}_{int(time.time() * 1000)}",
                symbol=setup.symbol,
                side=expected_side_str,
                order_type="MARKET",
                open_type=open_type_str,
                leverage=leverage,
                vol=Decimal(f"{hold_vol:.8f}"),
                margin_usdt=Decimal(f"{margin_usdt:.8f}"),
                risk_usdt=Decimal("0"),
                entry_price=Decimal(f"{entry_px:.8f}"),
                avg_fill_price=Decimal(f"{entry_px:.8f}"),
                stop_loss=Decimal(f"{sl_px:.8f}"),
                take_profit=Decimal(f"{tp_px:.8f}"),
                mexc_order_id=(f"pos:{pos_id}" if pos_id else None),
                mexc_stop_order_id=stop_oid,
                status="FILLED",
                filled_at=now,
                raw_response={
                    "synced_from_mexc": True,
                    "synced_hold_vol": hold_vol,
                    "contract_size": synced_contract_size,
                    "synced_margin_usdt": round(margin_usdt, 8) if margin_usdt > 0 else None,
                    "synced_realized_pnl_usdt": synced_realised_val,
                    "synced_unrealized_pnl_usdt": synced_upnl,
                    "synced_unrealized_roe_pct": synced_roe,
                    "synced_fair_price": round(synced_fair_price, 8) if synced_fair_price else None,
                    "open_position": active_pos,
                },
            )
            db.add(order_row)

            setup.manual_entry_price = Decimal(f"{entry_px:.8f}")
            setup.entry_hit_at = setup.entry_hit_at or now
            if setup.status == "OPEN":
                setup.status = "ENTRY_HIT"
            hist = ensure_created_history(setup)
            hist.append(
                {
                    "at": now.isoformat(),
                    "event": "MEXC_SYNCED_POSITION",
                    "status": setup.status,
                    "price": entry_px,
                    "note": (
                        f"Posisi aktif MEXC ditautkan: {hold_vol:g} kontrak ({open_type_str} {leverage}x) "
                        f"@ {entry_px:g}"
                    ),
                }
            )
            setup.status_history = hist
            setup.updated_at = now
            db.commit()
            db.refresh(order_row)

            await ws_manager.broadcast(
                "setup_updated",
                {"setup_id": setup.id, "symbol": setup.symbol, "status": setup.status},
            )
            return OrderExecutionOut.model_validate(order_row)

        # Priority 2: Link pending LIMIT order on MEXC
        linked_oids = {
            str(r[0])
            for r in db.query(OrderExecution.mexc_order_id)
            .filter(
                OrderExecution.symbol == setup.symbol,
                OrderExecution.status == "LIMIT_PENDING",
                OrderExecution.mexc_order_id.isnot(None),
            )
            .all()
        }
        matched_order = None
        for ord_item in pending_orders:
            if not isinstance(ord_item, dict):
                continue
            if int(ord_item.get("side") or 0) != expected_order_side_int:
                continue
            oid = str(ord_item.get("orderId") or ord_item.get("id") or "")
            if not oid or oid in linked_oids:
                continue
            matched_order = ord_item
            break

        if matched_order is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=(
                    f"Tidak ditemukan posisi aktif maupun Limit Order pending (yang belum tertaut) di MEXC "
                    f"untuk {setup.symbol} ({setup.decision})."
                ),
            )

        oid = str(matched_order.get("orderId") or matched_order.get("id") or "")
        vol_ord = float(matched_order.get("vol") or 0.0)
        entry_px = float(matched_order.get("price") or setup.entry_price)
        leverage = max(1, int(matched_order.get("leverage") or 1))
        open_type_str = "CROSS" if int(matched_order.get("openType") or 1) == 2 else "ISOLATED"
        margin_usdt = float(matched_order.get("orderMargin") or matched_order.get("usedMargin") or 0.0)
        sl_px = float(matched_order.get("stopLossPrice") or setup.stop_loss)
        tp_px = float(matched_order.get("takeProfitPrice") or setup.take_profit)

        order_row = OrderExecution(
            setup_id=setup.id,
            external_oid=f"sync_ord_{setup.id}_{int(time.time() * 1000)}",
            symbol=setup.symbol,
            side=expected_side_str,
            order_type="LIMIT",
            open_type=open_type_str,
            leverage=leverage,
            vol=Decimal(f"{vol_ord:.8f}"),
            margin_usdt=Decimal(f"{margin_usdt:.8f}"),
            risk_usdt=Decimal("0"),
            entry_price=Decimal(f"{entry_px:.8f}"),
            stop_loss=Decimal(f"{sl_px:.8f}"),
            take_profit=Decimal(f"{tp_px:.8f}"),
            mexc_order_id=oid,
            status="LIMIT_PENDING",
            raw_response={
                "synced_from_mexc": True,
                "open_order": matched_order,
            },
        )
        db.add(order_row)
        hist = ensure_created_history(setup)
        hist.append(
            {
                "at": now.isoformat(),
                "event": "MEXC_SYNCED_ORDER",
                "status": setup.status,
                "price": entry_px,
                "note": (
                    f"LIMIT Order pending MEXC ditautkan: {vol_ord:g} kontrak ({open_type_str} {leverage}x) "
                    f"@ {entry_px:g} (id={oid})"
                ),
            }
        )
        setup.status_history = hist
        setup.updated_at = now
        db.commit()
        db.refresh(order_row)

        await ws_manager.broadcast(
            "setup_updated",
            {"setup_id": setup.id, "symbol": setup.symbol, "status": setup.status},
        )
        return OrderExecutionOut.model_validate(order_row)


@app.post("/api/scanner/run")
async def trigger_scan_now(
    background_tasks: BackgroundTasks,
    body: Optional[ScanTriggerRequest] = None,
    db: Session = Depends(get_db),
):
    """Trigger an immediate market scan cycle."""
    if scan_pipeline.is_running:
        return {"started": False, "message": "Scan sedang berjalan, harap tunggu selesai."}

    llm_cfg = resolve_active_llm_config(db)
    if not llm_cfg.get("api_key"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"LLM API key untuk provider '{llm_cfg['provider']}' belum diisi. "
                "Klik 'AI Models & Settings' untuk mengisi API key terlebih dahulu."
            ),
        )

    latest = db.query(ScanRun.id).order_by(desc(ScanRun.id)).first()
    prev_run_id = latest[0] if latest else 0

    strategies = body.strategies if body and body.strategies else None
    top_n = body.top_n if body and body.top_n else None
    background_tasks.add_task(scan_pipeline.run_once, strategies=strategies, top_n=top_n)
    return {
        "started": True,
        "prev_run_id": prev_run_id,
        "message": "Scan market MEXC Futures dimulai di background.",
    }


@app.post("/api/scanner/stop")
async def stop_scan_now(
    run_id: Optional[int] = Query(default=None),
    db: Session = Depends(get_db),
):
    """Stop an active scan task or mark orphaned RUNNING scan_runs rows as CANCELLED."""
    if scan_pipeline.is_running and (run_id is None or scan_pipeline.current_run_id == run_id):
        target_id = scan_pipeline.current_run_id
        stopped = scan_pipeline.request_stop(run_id=run_id)
        if stopped:
            await asyncio.sleep(0.05)
            return {
                "stopped": True,
                "mode": "live",
                "run_id": target_id,
                "message": f"Permintaan stop scan #{target_id} dikirim." if target_id else "Permintaan stop scan dikirim.",
            }

    query = db.query(ScanRun).filter(ScanRun.status == "RUNNING")
    if run_id is not None:
        query = query.filter(ScanRun.id == run_id)
    stale_runs = query.order_by(desc(ScanRun.id)).all()
    if not stale_runs:
        return {
            "stopped": False,
            "mode": "none",
            "updated_ids": [],
            "message": "Tidak ada scan berstatus RUNNING yang aktif.",
        }

    now = utcnow()
    updated_ids: list[int] = []
    for row in stale_runs:
        row.status = "CANCELLED"
        row.finished_at = now
        if not row.error_message:
            row.error_message = "Dihentikan manual (scan sebelumnya terhenti saat server berhenti)."
        updated_ids.append(row.id)
    db.commit()
    return {
        "stopped": True,
        "mode": "db_cleanup",
        "updated_ids": updated_ids,
        "message": f"Status {len(updated_ids)} scan RUNNING diubah menjadi CANCELLED.",
    }


@app.get("/api/market-mover/btc")
def get_btc_market_mover(db: Session = Depends(get_db)):
    """Return latest persisted BTC_USDT Market Mover scan & strategy advisor report."""
    report = load_latest_btc_market_mover(db)
    return {"has_data": report is not None, "report": report}


@app.post("/api/market-mover/btc/reversal-alert/clear")
async def clear_btc_reversal_alert(db: Session = Depends(get_db)):
    """Manually clear active BTC reversal banner alert and reset BTC-reversal-only WARNING badges (e.g. fakeout)."""
    global _last_btc_reversal_alert, _last_btc_reversal_alert_mono
    _last_btc_reversal_alert = None
    # Keep _last_btc_reversal_dir and refresh cooldown timestamp so the same fakeout wave does not re-alert immediately
    if _last_btc_reversal_dir is not None:
        _last_btc_reversal_alert_mono = time.monotonic()

    cleared_warnings = 0
    rows = (
        db.query(TradeSetup)
        .filter(
            TradeSetup.status.in_(["OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN"]),
            TradeSetup.invalidation_status == "WARNING",
        )
        .all()
    )
    now = utcnow()
    for row in rows:
        detail_txt = str(row.invalidation_detail or "")
        if "Waspada BTC Reversal" in detail_txt:
            row.invalidation_status = "VALID"
            row.invalidation_detail = "Peringatan BTC Reversal dibersihkan manual (fakeout)."
            row.invalidation_source = "AUTO"
            row.invalidation_checked_at = now
            cleared_warnings += 1
    if cleared_warnings > 0:
        db.commit()
        await ws_manager.broadcast("setups_updated", {"source": "btc_reversal_cleared", "cleared": cleared_warnings})

    await ws_manager.broadcast("btc_reversal_alert_cleared", {"cleared_warnings": cleared_warnings})
    emit_agent_event("btc_radar", "IDLE", "Standby — alert dibersihkan", symbol="", log_event=False)
    return {"cleared": True, "cleared_warnings": cleared_warnings}


@app.post("/api/market-mover/btc/scan")
async def trigger_btc_market_mover_scan(db: Session = Depends(get_db)):
    """Scan BTC_USDT across Scalp, Intraday, and Swing timeframes and return strategy suggestions."""
    rt_cfg = resolve_runtime_settings(db)
    try:
        report = await scan_btc_market_mover(db, rt_cfg=rt_cfg)
        await ws_manager.broadcast("btc_market_mover_updated", {"has_data": True})
        return {"has_data": True, "report": report}
    except httpx.ConnectError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=(
                f"Koneksi ke MEXC ({rt_cfg['mexc_base_url']}) gagal saat scan BTC_USDT: {exc}. "
                "Periksa koneksi/VPN atau atur MEXC Proxy URL di Settings."
            ),
        ) from exc
    except Exception as exc:
        log.exception("BTC_USDT Market Mover scan failed: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal memindai BTC_USDT: {exc}",
        ) from exc


@app.get("/api/scanner/runs/{run_id}/evaluations", response_model=ScanRunEvaluationsResponse)
def get_scan_run_evaluations(run_id: int, db: Session = Depends(get_db)):
    """Return full evaluation reasons and created setups for a specific scan run."""
    run = db.query(ScanRun).filter(ScanRun.id == run_id).first()
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Scan run tidak ditemukan.")
    evals = (
        db.query(ScanEvaluation)
        .filter(ScanEvaluation.scan_run_id == run_id)
        .order_by(ScanEvaluation.id.asc())
        .all()
    )
    setups = (
        db.query(TradeSetup)
        .filter(TradeSetup.scan_run_id == run_id)
        .order_by(TradeSetup.id.asc())
        .all()
    )
    strat_map = _build_strategy_map(db)
    live_progress = (
        scan_pipeline.current_progress
        if (
            run.status == "RUNNING"
            and scan_pipeline.current_progress is not None
            and scan_pipeline.current_progress.get("scan_run_id") == run_id
        )
        else None
    )
    return ScanRunEvaluationsResponse(
        run=ScanRunOut.model_validate(run),
        evaluations=[ScanEvaluationOut.model_validate(e) for e in evals],
        setups=[_setup_to_out(s, strategy_map=strat_map) for s in setups],
        progress=live_progress,
    )


@app.post("/api/tracker/run")
async def trigger_tracker_now(db: Session = Depends(get_db)):
    """Manually evaluate all OPEN setups against live MEXC prices."""
    global _last_tracker_error
    rt_cfg = resolve_runtime_settings(db)
    db.rollback()
    try:
        async with tracker_sync_lock:
            async with MexcPublicClient(
                base_url=rt_cfg["mexc_base_url"],
                proxy_url=rt_cfg["mexc_proxy_url"],
                max_concurrency=rt_cfg["mexc_max_concurrency"],
            ) as mexc:
                stats = await check_open_setups(db, mexc)
        _last_tracker_error = None
        await _sync_active_setup_tickers()
        return {"status": "COMPLETED", **stats}
    except Exception as exc:
        _last_tracker_error = f"Tracker gagal memeriksa MEXC ({rt_cfg['mexc_base_url']}): {exc}"
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=_last_tracker_error) from exc


@app.post("/api/setups/check-invalidation")
async def trigger_invalidation_check_now(db: Session = Depends(get_db)):
    """Manually trigger deterministic invalidation check (Option 1) for all active setups."""
    rt_cfg = resolve_runtime_settings(db)
    try:
        async with MexcPublicClient(
            base_url=rt_cfg["mexc_base_url"],
            proxy_url=rt_cfg["mexc_proxy_url"],
            max_concurrency=rt_cfg["mexc_max_concurrency"],
        ) as mexc:
            stats = await check_setups_invalidation(db, mexc)
        return {"status": "COMPLETED", **stats}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal memeriksa invalidasi setup: {exc}",
        ) from exc


@app.post("/api/setups/{setup_id}/check-invalidation-ai")
async def trigger_setup_invalidation_ai(setup_id: int, db: Session = Depends(get_db)):
    """On-demand AI evaluation (Option 2) of whether an active setup is still valid or invalidated."""
    setup = db.query(TradeSetup).filter(TradeSetup.id == setup_id).first()
    if not setup:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan.")
    rt_cfg = resolve_runtime_settings(db)
    try:
        async with MexcPublicClient(
            base_url=rt_cfg["mexc_base_url"],
            proxy_url=rt_cfg["mexc_proxy_url"],
            max_concurrency=rt_cfg["mexc_max_concurrency"],
        ) as mexc:
            result = await evaluate_setup_invalidation_with_ai(db, setup, mexc)
        return result
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal evaluasi invalidasi AI: {exc}",
        ) from exc


# --- Trade Setups Endpoints ---


ACTIVE_SETUP_STATUSES = ("OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN")


def _extract_recent_status_changes(rows: list[TradeSetup], limit: int = 8) -> list[RecentStatusChangeItem]:
    """Build latest non-CREATED status transitions sorted newest-first across setups."""
    collected: list[tuple[datetime, int, RecentStatusChangeItem]] = []
    for r in rows:
        hist = r.status_history if isinstance(r.status_history, list) else []
        latest_idx = None
        for idx, h in enumerate(hist):
            if isinstance(h, dict) and h.get("event") and h.get("event") != "CREATED":
                latest_idx = idx
        if latest_idx is not None:
            ev = hist[latest_idx]
            prev_status = "OPEN"
            if latest_idx > 0 and isinstance(hist[latest_idx - 1], dict):
                prev_status = hist[latest_idx - 1].get("status") or "OPEN"
            to_status = ev.get("status") or r.status
            at_str = ev.get("at") or (r.updated_at.isoformat() if r.updated_at else None)
            sort_dt = r.updated_at or r.created_at
            if at_str:
                try:
                    sort_dt = datetime.fromisoformat(str(at_str).replace("Z", "+00:00")).replace(tzinfo=None)
                except ValueError:
                    pass
            collected.append(
                (
                    sort_dt,
                    int(r.id),
                    RecentStatusChangeItem(
                        setup_id=r.id,
                        symbol=r.symbol,
                        decision=r.decision,
                        from_status=prev_status,
                        to_status=to_status,
                        event=str(ev.get("event") or to_status),
                        note=ev.get("note"),
                        price=float(ev["price"]) if ev.get("price") is not None else None,
                        at=at_str,
                    ),
                )
            )
        elif r.status != "OPEN" or r.entry_hit_at or r.missed_tp_at:
            from_st = "ENTRY_HIT" if (r.entry_hit_at and r.status in ("HIT_TP", "HIT_SL", "BEP", "EXPIRED")) else "OPEN"
            at_dt = r.resolved_at or r.manual_action_at or r.entry_hit_at or r.missed_tp_at or r.updated_at
            px = r.resolved_price if r.resolved_price is not None else r.missed_tp_price
            collected.append(
                (
                    at_dt or r.created_at,
                    int(r.id),
                    RecentStatusChangeItem(
                        setup_id=r.id,
                        symbol=r.symbol,
                        decision=r.decision,
                        from_status=from_st,
                        to_status=r.status,
                        event="TP_BEFORE_ENTRY" if (r.missed_tp_at and r.status == "OPEN") else r.status,
                        note=None,
                        price=float(px) if px is not None else None,
                        at=at_dt.isoformat() if at_dt else None,
                    ),
                )
            )

    collected.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in collected[:limit]]


def _apply_created_date_filter(
    query,
    start_date: Optional[str],
    end_date: Optional[str],
    tz_offset_minutes: int,
    column=TradeSetup.created_at,
):
    """Apply inclusive local-date start/end bounds on the given UTC datetime column."""
    s_clean = start_date.strip() if start_date and start_date.strip() else None
    e_clean = end_date.strip() if end_date and end_date.strip() else None
    if s_clean and e_clean and s_clean > e_clean:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="start_date tidak boleh lebih besar dari end_date.",
        )
    if s_clean:
        try:
            start_local = datetime.strptime(s_clean, "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Format tanggal harus YYYY-MM-DD.",
            ) from exc
        query = query.filter(column >= start_local + timedelta(minutes=tz_offset_minutes))
    if e_clean:
        try:
            end_local = datetime.strptime(e_clean, "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Format tanggal harus YYYY-MM-DD.",
            ) from exc
        utc_end = end_local + timedelta(minutes=tz_offset_minutes) + timedelta(days=1)
        query = query.filter(column < utc_end)
    return query


@app.get("/api/setups", response_model=SetupListResponse)
def list_setups(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    strategy: Optional[str] = Query(default=None),
    scan_run_ids: Optional[str] = Query(default=None),
    decision: Optional[str] = Query(default=None),
    symbol: Optional[str] = Query(default=None),
    date_filter: Optional[str] = Query(default=None, alias="date"),
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    tz_offset_minutes: int = Query(default=-420, alias="tz_offset"),
    sort: str = Query(default="updated"),
    include_live_price: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List persisted trade setups with optional status, strategy (multi via comma), symbol, date/range filters, and sort order."""
    base_query = db.query(TradeSetup)
    if strategy and strategy != "ALL":
        strat_parts = [p.strip() for p in strategy.split(",") if p.strip() and p.strip() != "ALL"]
        if len(strat_parts) == 1:
            base_query = base_query.filter(TradeSetup.strategy_used == strat_parts[0])
        elif strat_parts:
            base_query = base_query.filter(TradeSetup.strategy_used.in_(strat_parts))
    if scan_run_ids and scan_run_ids.strip():
        run_id_parts = [
            int(p.strip().lstrip("#"))
            for p in scan_run_ids.split(",")
            if p.strip().lstrip("#").isdigit()
        ]
        if len(run_id_parts) == 1:
            base_query = base_query.filter(TradeSetup.scan_run_id == run_id_parts[0])
        elif run_id_parts:
            base_query = base_query.filter(TradeSetup.scan_run_id.in_(run_id_parts))
    if decision and decision != "ALL":
        base_query = base_query.filter(TradeSetup.decision == decision)
    if symbol:
        base_query = base_query.filter(TradeSetup.symbol.ilike(f"%{symbol.strip().upper()}%"))
    eff_start = start_date or date_filter
    eff_end = end_date or date_filter
    base_query = _apply_created_date_filter(base_query, eff_start, eff_end, tz_offset_minutes)

    grouped_counts = (
        base_query.with_entities(TradeSetup.status, func.count(TradeSetup.id))
        .group_by(TradeSetup.status)
        .all()
    )
    status_counts: dict[str, int] = {st: int(cnt) for st, cnt in grouped_counts}
    status_counts["ALL"] = sum(status_counts.values())
    status_counts["ACTIVE"] = sum(status_counts.get(st, 0) for st in ACTIVE_SETUP_STATUSES)

    recent_candidates = (
        base_query.order_by(desc(TradeSetup.updated_at), desc(TradeSetup.id))
        .limit(25)
        .all()
    )
    recent_changes = _extract_recent_status_changes(recent_candidates, limit=8)

    query = base_query
    if status_filter and status_filter != "ALL":
        clean_st = status_filter.strip().upper()
        if clean_st == "ACTIVE":
            query = query.filter(TradeSetup.status.in_(ACTIVE_SETUP_STATUSES))
        elif "," in clean_st:
            parts = [p.strip() for p in clean_st.split(",") if p.strip()]
            if parts:
                query = query.filter(TradeSetup.status.in_(parts))
        else:
            query = query.filter(TradeSetup.status == clean_st)

    sort_key = (sort or "updated").strip().lower()
    if sort_key == "created":
        order_clauses = (desc(TradeSetup.created_at), desc(TradeSetup.id))
    elif sort_key == "expires":
        active_rank = case((TradeSetup.status.in_(ACTIVE_SETUP_STATUSES), 0), else_=1)
        order_clauses = (asc(active_rank), asc(TradeSetup.expires_at), desc(TradeSetup.id))
    elif sort_key == "confidence":
        order_clauses = (desc(TradeSetup.confidence), desc(TradeSetup.updated_at), desc(TradeSetup.id))
    else:
        order_clauses = (desc(TradeSetup.updated_at), desc(TradeSetup.id))

    total = query.count()
    rows = (
        query.options(joinedload(TradeSetup.scan_run), joinedload(TradeSetup.order_executions))
        .order_by(*order_clauses)
        .offset(offset)
        .limit(limit)
        .all()
    )

    strat_map = _build_strategy_map(db)
    items = [_setup_to_out(r, strategy_map=strat_map) for r in rows]
    return SetupListResponse(
        items=items,
        total=total,
        status_counts=status_counts,
        recent_changes=recent_changes,
    )


@app.get("/api/setups/{setup_id}", response_model=SetupOut)
def get_setup_detail(setup_id: int, db: Session = Depends(get_db)):
    """Get full detail of a single setup."""
    row = (
        db.query(TradeSetup)
        .options(joinedload(TradeSetup.scan_run), joinedload(TradeSetup.order_executions))
        .filter(TradeSetup.id == setup_id)
        .first()
    )
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan")
    return _setup_to_out(row, db=db)


async def _fetch_symbol_live_price(symbol: str, db: Session | None = None) -> float | None:
    """Fetch current live lastPrice for a single symbol from MEXC public tickers."""
    rt_cfg = resolve_runtime_settings(db) if db is not None else {}
    try:
        async with MexcPublicClient(
            base_url=rt_cfg.get("mexc_base_url"),
            proxy_url=rt_cfg.get("mexc_proxy_url"),
        ) as mexc:
            tickers = await mexc.get_all_tickers()
            t = tickers.get(symbol)
            if t and t.get("lastPrice"):
                px = float(t["lastPrice"])
                return px if px > 0 else None
    except Exception as exc:
        log.warning("Could not fetch live price for %s during BEP validation: %s", symbol, exc)
    return None


@app.patch("/api/setups/{setup_id}/status", response_model=SetupOut)
async def update_setup_manual_status(
    setup_id: int,
    body: SetupStatusUpdate,
    db: Session = Depends(get_db),
):
    """Update setup status manually (including custom actual entry, SL, TP, and close prices)."""
    row = db.query(TradeSetup).filter(TradeSetup.id == setup_id).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan")

    if body.status in ("CLOSED_MANUAL_TP", "CLOSED_MANUAL_CL") and body.resolved_price is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Harga close (TP / CL) wajib diisi saat menutup posisi secara manual.",
        )

    prev_stop_loss = float(row.stop_loss)
    sl_changed = False
    eff_entry = float(
        body.manual_entry_price
        if body.manual_entry_price is not None
        else (row.manual_entry_price if row.manual_entry_price is not None else row.entry_price)
    )
    eff_sl = float(body.stop_loss if body.stop_loss is not None else row.stop_loss)
    eff_tp = float(body.take_profit if body.take_profit is not None else row.take_profit)

    if body.stop_loss is not None or body.take_profit is not None:
        if row.decision == "LONG" and not (eff_sl < eff_entry < eff_tp):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Geometri LONG tidak valid: wajib SL ({eff_sl}) < Entry ({eff_entry}) < TP ({eff_tp}).",
            )
        if row.decision == "SHORT" and not (eff_tp < eff_entry < eff_sl):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Geometri SHORT tidak valid: wajib TP ({eff_tp}) < Entry ({eff_entry}) < SL ({eff_sl}).",
            )
        risk = abs(eff_entry - eff_sl)
        if risk > 0:
            row.risk_reward_ratio = Decimal(f"{round(abs(eff_tp - eff_entry) / risk, 4):.4f}")
        if body.stop_loss is not None:
            if abs(eff_sl - prev_stop_loss) > 1e-12:
                sl_changed = True
            row.stop_loss = Decimal(f"{eff_sl:.8f}")
        if body.take_profit is not None:
            row.take_profit = Decimal(f"{eff_tp:.8f}")
    elif body.manual_entry_price is not None:
        valid_geo = (
            (row.decision == "LONG" and eff_sl < eff_entry < eff_tp)
            or (row.decision == "SHORT" and eff_tp < eff_entry < eff_sl)
        )
        if valid_geo and abs(eff_entry - eff_sl) > 0:
            row.risk_reward_ratio = Decimal(f"{round(abs(eff_tp - eff_entry) / abs(eff_entry - eff_sl), 4):.4f}")

    now = utcnow()
    _, run_prof = _extract_run_strategy_profile(row)
    run_exp = run_prof.get("expiry_hours") if isinstance(run_prof, dict) else None
    strat_row = db.query(Strategy).filter(Strategy.name == (row.strategy_used or "").strip().upper()).first()
    strat_exp_hours = int(
        run_exp
        or (strat_row.suggested_expiry_hours if (strat_row and strat_row.suggested_expiry_hours) else 12)
    )
    if body.status != "MOVE_SL_BEP":
        row.status = body.status
    note_clean = body.manual_notes.strip() if body.manual_notes is not None else (row.manual_notes or "")

    def _append_hist(event: str, price: float | None, desc: str, extra: dict[str, Any] | None = None) -> None:
        hist = ensure_created_history(row)
        item: dict[str, Any] = {
            "at": now.isoformat(),
            "event": event,
            "status": row.status,
            "price": round(float(price), 8) if price is not None else None,
            "stop_loss": float(row.stop_loss),
            "take_profit": float(row.take_profit),
            "note": f"{desc} | {note_clean}".strip(" |") if note_clean else desc,
        }
        if extra:
            item.update(extra)
        hist.append(item)
        row.status_history = hist

    if sl_changed:
        _append_hist(
            "SL_UPDATED",
            eff_sl,
            f"Stop Loss diubah manual dari {prev_stop_loss:g} ke {eff_sl:g}",
            {"old_stop_loss": round(prev_stop_loss, 8), "new_stop_loss": round(eff_sl, 8)},
        )

    def _extend_if_expired() -> dict[str, Any] | None:
        if row.expires_at and row.expires_at <= now:
            ext_h = body.extend_hours if body.extend_hours is not None else strat_exp_hours
            old_exp = row.expires_at
            row.expires_at = now + timedelta(hours=ext_h)
            return {
                "extend_hours": ext_h,
                "old_expires_at": old_exp.isoformat() if old_exp else None,
                "new_expires_at": row.expires_at.isoformat(),
            }
        return None

    if body.status == "MOVE_SL_BEP":
        final_statuses = {
            "HIT_TP",
            "HIT_SL",
            "BEP",
            "EXPIRED",
            "MANUAL_SKIPPED",
            "CLOSED_MANUAL_TP",
            "CLOSED_MANUAL_CL",
        }
        if row.status in final_statuses:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Tidak bisa pindah SL ke BEP karena status setup sudah final ({row.status}).",
            )
        if row.status == "OPEN" and row.entry_type == "LIMIT" and not row.entry_hit_at and not row.manual_action_at:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Tidak bisa pindah SL ke BEP: setup LIMIT belum tersentuh Entry.",
            )

        bep_price = float(body.sl_bep_price) if body.sl_bep_price is not None else eff_entry
        if row.decision == "LONG":
            if bep_price < eff_entry:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"SL-BEP LONG ({bep_price:g}) tidak boleh di bawah harga Entry ({eff_entry:g}).",
                )
            if bep_price >= eff_tp:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"SL-BEP LONG ({bep_price:g}) harus di bawah Take Profit ({eff_tp:g}).",
                )
        elif row.decision == "SHORT":
            if bep_price > eff_entry:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"SL-BEP SHORT ({bep_price:g}) tidak boleh di atas harga Entry ({eff_entry:g}).",
                )
            if bep_price <= eff_tp:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"SL-BEP SHORT ({bep_price:g}) harus di atas Take Profit ({eff_tp:g}).",
                )

        current_price = await _fetch_symbol_live_price(row.symbol, db=db)
        if current_price is None:
            current_price = body.live_price
        if current_price is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Gagal memverifikasi harga live MEXC untuk memastikan posisi sudah profit sebelum pindah SL ke BEP.",
            )

        if row.decision == "LONG":
            if current_price <= eff_entry:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Tidak bisa pindah SL ke BEP: posisi LONG belum profit "
                        f"(harga saat ini {current_price:g} <= Entry {eff_entry:g})."
                    ),
                )
            if current_price <= bep_price:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Harga SL-BEP ({bep_price:g}) harus di bawah harga pasar saat ini "
                        f"({current_price:g}) untuk posisi LONG."
                    ),
                )
        elif row.decision == "SHORT":
            if current_price >= eff_entry:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Tidak bisa pindah SL ke BEP: posisi SHORT belum profit "
                        f"(harga saat ini {current_price:g} >= Entry {eff_entry:g})."
                    ),
                )
            if current_price >= bep_price:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=(
                        f"Harga SL-BEP ({bep_price:g}) harus di atas harga pasar saat ini "
                        f"({current_price:g}) untuk posisi SHORT."
                    ),
                )

        # Sinkronkan perpindahan SL ke BEP ke stop-order MEXC bila setup memiliki posisi MEXC aktif
        active_mexc_order = (
            db.query(OrderExecution)
            .filter(
                OrderExecution.setup_id == row.id,
                OrderExecution.status.in_(("FILLED", "PARTIAL")),
            )
            .order_by(desc(OrderExecution.created_at))
            .first()
        )
        rt_cfg = resolve_runtime_settings(db)
        mexc_bep_synced = False
        if active_mexc_order is not None and bool(rt_cfg["mexc_trading_enabled"]):
            mexc_priv = _build_mexc_private_client(rt_cfg)
            if mexc_priv.is_configured:
                try:
                    async with mexc_priv:
                        detail = await mexc_priv.get_contract_detail(row.symbol)
                        price_unit = float(detail.get("priceUnit") or 0.0001)
                        bep_price = round_price_to_step(bep_price, price_unit)

                        stop_order_id = active_mexc_order.mexc_stop_order_id
                        expected_pos_type = 1 if row.decision != "SHORT" else 2
                        if not stop_order_id:
                            stop_orders = await mexc_priv.get_stop_orders(row.symbol, is_finished=0)
                            matched_so = None
                            for so in stop_orders:
                                if not isinstance(so, dict):
                                    continue
                                if int(so.get("positionType") or 0) in (0, expected_pos_type):
                                    matched_so = so
                                    break
                            if matched_so is None and stop_orders:
                                matched_so = stop_orders[0]
                            if matched_so:
                                stop_order_id = str(matched_so.get("id") or matched_so.get("stopPlanOrderId") or "")
                                if stop_order_id:
                                    active_mexc_order.mexc_stop_order_id = stop_order_id
                        if not stop_order_id:
                            raise HTTPException(
                                status_code=status.HTTP_502_BAD_GATEWAY,
                                detail=(
                                    f"Stop-order aktif untuk {row.symbol} tidak ditemukan di MEXC. "
                                    "Ubah SL ke BEP secara manual di aplikasi MEXC."
                                ),
                            )
                        await mexc_priv.change_stop_order_price(
                            stop_order_id=stop_order_id,
                            stop_loss_price=bep_price,
                            take_profit_price=float(active_mexc_order.take_profit),
                        )
                        active_mexc_order.stop_loss = Decimal(f"{bep_price:.8f}")
                        mexc_bep_synced = True
                except HTTPException:
                    raise
                except MexcPrivateError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_502_BAD_GATEWAY,
                        detail=f"Gagal memindahkan SL ke BEP di MEXC: {exc}",
                    ) from exc

        row.sl_bep_price = Decimal(f"{bep_price:.8f}")
        row.sl_bep_at = now
        sync_note = " (tersinkron ke MEXC)" if mexc_bep_synced else ""
        _append_hist(
            "SL_MOVED_TO_BEP",
            bep_price,
            f"Pindah SL ke BEP ({bep_price:g}) saat harga {current_price:g}{sync_note}; SL awal tetap {float(row.stop_loss):g}",
            {"sl_bep_price": round(bep_price, 8), "live_price": round(current_price, 8), "mexc_synced": mexc_bep_synced},
        )
    elif body.status == "OPEN":
        row.manual_action_at = None
        if body.manual_entry_price is not None and abs(body.manual_entry_price - float(row.entry_price)) > 1e-12:
            row.manual_entry_price = Decimal(f"{body.manual_entry_price:.8f}")
        else:
            row.manual_entry_price = None
        row.sl_bep_price = None
        row.sl_bep_at = None
        row.resolved_price = None
        row.resolved_at = None
        row.entry_hit_at = None
        row.missed_tp_at = None
        row.missed_tp_price = None
        ext_info = _extend_if_expired()
        ext_txt = f" (+{ext_info['extend_hours']}j expiry strategi)" if ext_info else ""
        _append_hist("RESET_OPEN", float(row.entry_price), f"Reset manual ke OPEN untuk pantau ulang{ext_txt}", ext_info)
        # Re-arm tracker from the reset moment: past TP/SL touches must not resolve the setup.
        row.status_history = [
            *ensure_created_history(row),
            {
                "at": now.isoformat(),
                "event": "TRACKING_REARMED",
                "status": "OPEN",
                "price": round(eff_entry, 8),
                "stop_loss": float(row.stop_loss),
                "take_profit": float(row.take_profit),
                "note": "Tracker dihitung ulang dari titik reset; Entry harus tersentuh lagi sebelum TP/SL dihitung.",
            },
        ]
    elif body.status == "ENTRY_HIT":
        row.entry_hit_at = row.entry_hit_at or now
        row.resolved_price = None
        row.resolved_at = None
        if body.manual_entry_price is not None:
            row.manual_entry_price = Decimal(f"{body.manual_entry_price:.8f}")
        ext_info = _extend_if_expired()
        ext_txt = f" (+{ext_info['extend_hours']}j expiry strategi)" if ext_info else ""
        _append_hist("MANUAL_ENTRY_HIT", eff_entry, f"Ditandai ENTRY_HIT manual (Entry {eff_entry}){ext_txt}", ext_info)
    elif body.status == "EXTENDED":
        ext_h = body.extend_hours if body.extend_hours is not None else strat_exp_hours
        old_exp = row.expires_at
        base_dt = old_exp if (old_exp and old_exp > now) else now
        row.expires_at = base_dt + timedelta(hours=ext_h)
        row.resolved_price = None
        row.resolved_at = None
        if body.manual_entry_price is not None:
            row.manual_entry_price = Decimal(f"{body.manual_entry_price:.8f}")
        _append_hist(
            "EXTENDED",
            eff_entry,
            f"Perpanjang expiry +{ext_h} jam (aturan strategi {row.strategy_used})",
            {
                "extend_hours": ext_h,
                "old_expires_at": old_exp.isoformat() if old_exp else None,
                "new_expires_at": row.expires_at.isoformat(),
            },
        )
    elif body.status == "MANUAL_TAKEN":
        row.manual_action_at = now
        row.resolved_price = None
        row.resolved_at = None
        if body.manual_entry_price is not None:
            row.manual_entry_price = Decimal(f"{body.manual_entry_price:.8f}")
        ext_info = _extend_if_expired()
        ext_txt = f", extend +{ext_info['extend_hours']}j" if ext_info else ""
        _append_hist(
            "MANUAL_TAKEN",
            eff_entry,
            f"Eksekusi manual (Entry {eff_entry}, SL {float(row.stop_loss)}, TP {float(row.take_profit)}{ext_txt})",
            ext_info,
        )
    elif body.status == "MANUAL_SKIPPED":
        row.manual_action_at = now
        row.resolved_price = None
        row.resolved_at = None
        _append_hist("MANUAL_SKIPPED", None, "Setup dilewati manual (SKIP)")
    elif body.status in ("CLOSED_MANUAL_TP", "CLOSED_MANUAL_CL"):
        row.manual_action_at = row.manual_action_at or now
        if body.manual_entry_price is not None:
            row.manual_entry_price = Decimal(f"{body.manual_entry_price:.8f}")
        row.resolved_price = Decimal(f"{body.resolved_price:.8f}")
        row.resolved_at = now
        _append_hist(body.status, body.resolved_price, f"Tutup posisi manual ({body.status})")
    elif body.status == "EXPIRED":
        row.resolved_at = row.resolved_at or now
        _append_hist("EXPIRED", float(row.resolved_price) if row.resolved_price is not None else None, "Ditandai EXPIRED")

    if body.manual_notes is not None:
        row.manual_notes = body.manual_notes.strip()
    row.updated_at = now
    db.commit()
    db.refresh(row)
    return _setup_to_out(row, db=db)


# --- Chart & Strategy Analytics Endpoints ---


@app.get("/api/charts/{symbol}", response_model=ChartDataResponse)
async def get_symbol_chart_data(
    symbol: str,
    interval: str = Query(default="Min15"),
    limit: int = Query(default=200, ge=30, le=300),
    db: Session = Depends(get_db),
):
    """Fetch public MEXC kline candles and compute EMA 21/50/200 overlays for charting."""
    clean_symbol = symbol.strip().upper()
    rt_cfg = resolve_runtime_settings(db)
    db.close()
    try:
        async with MexcPublicClient(
            base_url=rt_cfg["mexc_base_url"],
            proxy_url=rt_cfg["mexc_proxy_url"],
            max_concurrency=rt_cfg["mexc_max_concurrency"],
        ) as mexc:
            candles = await mexc.get_kline(clean_symbol, interval=interval, limit=max(limit, 220))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gagal mengambil chart {clean_symbol} dari MEXC ({rt_cfg['mexc_base_url']}): {exc}",
        ) from exc

    if not candles:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Data candle MEXC untuk {clean_symbol} tidak tersedia.",
        )

    df = compute_indicators_df(candles).tail(limit)
    candle_points = [
        CandlePoint(
            time=int(r["time"]),
            open=float(r["open"]),
            high=float(r["high"]),
            low=float(r["low"]),
            close=float(r["close"]),
            volume=float(r["volume"]),
        )
        for _, r in df.iterrows()
    ]
    ema21 = [EMAPoint(time=int(r["time"]), value=round(float(r["ema21"]), 10)) for _, r in df.iterrows()]
    ema50 = [EMAPoint(time=int(r["time"]), value=round(float(r["ema50"]), 10)) for _, r in df.iterrows()]
    ema200 = [EMAPoint(time=int(r["time"]), value=round(float(r["ema200"]), 10)) for _, r in df.iterrows()]
    dss = [EMAPoint(time=int(r["time"]), value=round(float(r["dss"]), 2)) for _, r in df.iterrows()]
    dss_signal = [EMAPoint(time=int(r["time"]), value=round(float(r["dss_signal"]), 2)) for _, r in df.iterrows()]

    return ChartDataResponse(
        symbol=clean_symbol,
        interval=interval,
        candles=candle_points,
        ema21=ema21,
        ema50=ema50,
        ema200=ema200,
        dss=dss,
        dss_signal=dss_signal,
    )


def _has_setup_entered(s: TradeSetup) -> bool:
    """Return True only if setup reached entry (system ENTRY_HIT, MARKET order, or manual execution)."""
    if (
        s.entry_hit_at is not None
        or s.manual_action_at is not None
        or s.manual_entry_price is not None
    ):
        return True
    if s.status in ("ENTRY_HIT", "MANUAL_TAKEN", "CLOSED_MANUAL_TP", "CLOSED_MANUAL_CL"):
        return True
    if (s.entry_type or "").upper() == "MARKET" and s.status in ("HIT_TP", "HIT_SL"):
        return True
    return False


@app.get("/api/analytics/strategies", response_model=AnalyticsSummaryResponse)
def get_strategy_analytics(
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    tz_offset_minutes: int = Query(default=-420, alias="tz_offset"),
    db: Session = Depends(get_db),
):
    """Aggregate executed win-rate (excluding non-entry hits), no-entry stats, and R:R per strategy."""
    query = _apply_created_date_filter(db.query(TradeSetup), start_date, end_date, tz_offset_minutes)
    rows = query.all()
    strat_names = [s.name for s in db.query(Strategy).order_by(Strategy.id.asc()).all()]
    buckets: dict[str, list[TradeSetup]] = {k: [] for k in (strat_names or list(STRATEGY_MIN_RR.keys()))}
    for r in rows:
        buckets.setdefault(r.strategy_used, []).append(r)

    items: list[StrategyAnalyticsItem] = []
    total_tp = 0
    total_tp_auto = 0
    total_tp_closed = 0
    total_sl = 0
    total_sl_auto = 0
    total_sl_closed = 0
    total_open = 0
    total_open_wait = 0
    total_entry_hit_act = 0
    total_extended_act = 0
    total_taken_act = 0
    total_sl_no_entry = 0
    total_tp_no_entry = 0
    total_bep = 0
    total_exp = 0
    total_exp_clean = 0
    total_exp_after_missed_tp = 0
    total_skip = 0
    all_rrs: list[float] = []

    for strat_name, group in buckets.items():
        open_wait_c = sum(1 for s in group if s.status == "OPEN")
        entry_hit_c = sum(1 for s in group if s.status == "ENTRY_HIT")
        ext_c = sum(1 for s in group if s.status == "EXTENDED")
        taken_c = sum(1 for s in group if s.status == "MANUAL_TAKEN")
        open_c = open_wait_c + entry_hit_c + ext_c + taken_c

        tp_auto_c = sum(1 for s in group if s.status == "HIT_TP" and _has_setup_entered(s))
        tp_closed_c = sum(1 for s in group if s.status == "CLOSED_MANUAL_TP")
        tp_c = tp_auto_c + tp_closed_c

        sl_auto_c = sum(1 for s in group if s.status == "HIT_SL" and _has_setup_entered(s))
        sl_closed_c = sum(1 for s in group if s.status == "CLOSED_MANUAL_CL")
        sl_c = sl_auto_c + sl_closed_c
        sl_no_entry_c = sum(1 for s in group if s.status == "HIT_SL" and not _has_setup_entered(s))
        tp_no_entry_c = sum(
            1
            for s in group
            if (
                (s.missed_tp_at is not None and s.entry_hit_at is None and s.manual_action_at is None)
                or (s.status == "HIT_TP" and not _has_setup_entered(s))
            )
        )
        bep_c = sum(1 for s in group if s.status == "BEP")
        exp_c = sum(1 for s in group if s.status == "EXPIRED")
        exp_after_missed_tp_c = sum(
            1
            for s in group
            if s.status == "EXPIRED"
            and s.missed_tp_at is not None
            and s.entry_hit_at is None
            and s.manual_action_at is None
        )
        exp_clean_c = exp_c - exp_after_missed_tp_c
        skip_c = sum(1 for s in group if s.status == "MANUAL_SKIPPED")

        decided = tp_c + sl_c
        win_rate = round((tp_c / decided) * 100.0, 2) if decided > 0 else 0.0
        avg_rr = round(sum(float(s.risk_reward_ratio) for s in group) / len(group), 2) if group else 0.0

        total_tp += tp_c
        total_tp_auto += tp_auto_c
        total_tp_closed += tp_closed_c
        total_sl += sl_c
        total_sl_auto += sl_auto_c
        total_sl_closed += sl_closed_c
        total_open += open_c
        total_open_wait += open_wait_c
        total_entry_hit_act += entry_hit_c
        total_extended_act += ext_c
        total_taken_act += taken_c
        total_sl_no_entry += sl_no_entry_c
        total_tp_no_entry += tp_no_entry_c
        total_bep += bep_c
        total_exp += exp_c
        total_exp_clean += exp_clean_c
        total_exp_after_missed_tp += exp_after_missed_tp_c
        total_skip += skip_c
        all_rrs.extend(float(s.risk_reward_ratio) for s in group)

        items.append(
            StrategyAnalyticsItem(
                strategy_used=strat_name,
                total_setups=len(group),
                open_count=open_c,
                open_waiting_count=open_wait_c,
                entry_hit_active_count=entry_hit_c,
                extended_active_count=ext_c,
                hit_tp_count=tp_c,
                hit_tp_auto_count=tp_auto_c,
                closed_manual_tp_count=tp_closed_c,
                hit_sl_count=sl_c,
                hit_sl_auto_count=sl_auto_c,
                closed_manual_cl_count=sl_closed_c,
                sl_no_entry_count=sl_no_entry_c,
                tp_no_entry_count=tp_no_entry_c,
                bep_count=bep_c,
                expired_count=exp_c,
                expired_clean_count=exp_clean_c,
                expired_after_missed_tp_count=exp_after_missed_tp_c,
                manual_taken_count=taken_c,
                manual_skipped_count=skip_c,
                decided_count=decided,
                win_rate_pct=win_rate,
                avg_rr=avg_rr,
            )
        )

    overall_decided = total_tp + total_sl
    overall_wr = round((total_tp / overall_decided) * 100.0, 2) if overall_decided > 0 else 0.0
    overall_rr = round(sum(all_rrs) / len(all_rrs), 2) if all_rrs else 0.0

    return AnalyticsSummaryResponse(
        total_setups=len(rows),
        open_count=total_open,
        total_open_waiting_count=total_open_wait,
        total_entry_hit_active_count=total_entry_hit_act,
        total_extended_active_count=total_extended_act,
        total_manual_taken_count=total_taken_act,
        total_tp_count=total_tp,
        total_hit_tp_auto_count=total_tp_auto,
        total_closed_manual_tp_count=total_tp_closed,
        total_sl_count=total_sl,
        total_hit_sl_auto_count=total_sl_auto,
        total_closed_manual_cl_count=total_sl_closed,
        total_decided_count=overall_decided,
        total_sl_no_entry_count=total_sl_no_entry,
        total_tp_no_entry_count=total_tp_no_entry,
        total_bep_count=total_bep,
        total_expired_count=total_exp,
        total_expired_clean_count=total_exp_clean,
        total_expired_after_missed_tp_count=total_exp_after_missed_tp,
        total_skipped_count=total_skip,
        overall_win_rate_pct=overall_wr,
        overall_avg_rr=overall_rr,
        strategies=items,
    )


def _aggregate_calibration_group(group: list[TradeSetup]) -> dict[str, Any]:
    """Compute win-rate and R-expectancy for a group of setups."""
    wins = [
        s
        for s in group
        if s.status == "CLOSED_MANUAL_TP" or (s.status == "HIT_TP" and _has_setup_entered(s))
    ]
    losses = [
        s
        for s in group
        if s.status == "CLOSED_MANUAL_CL" or (s.status == "HIT_SL" and _has_setup_entered(s))
    ]
    decided = len(wins) + len(losses)
    win_rate = round((len(wins) / decided) * 100.0, 2) if decided > 0 else 0.0
    total_r = sum(float(s.risk_reward_ratio) for s in wins) - float(len(losses))
    expectancy_r = round(total_r / decided, 3) if decided > 0 else 0.0
    avg_rr = round(sum(float(s.risk_reward_ratio) for s in group) / len(group), 2) if group else 0.0
    return {
        "total": len(group),
        "decided": decided,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate_pct": win_rate,
        "expectancy_r": expectancy_r,
        "avg_rr": avg_rr,
    }


@app.get("/api/analytics/calibration")
def get_calibration_analytics(
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    tz_offset_minutes: int = Query(default=-420, alias="tz_offset"),
    db: Session = Depends(get_db),
):
    """Return win-rate & R-expectancy calibration by confidence bucket, LLM model, and prompt_version."""
    rows = _apply_created_date_filter(db.query(TradeSetup), start_date, end_date, tz_offset_minutes).all()

    conf_ranges = [
        ("<70", 0, 69),
        ("70-74", 70, 74),
        ("75-79", 75, 79),
        ("80-84", 80, 84),
        ("85-89", 85, 89),
        ("90-100", 90, 100),
    ]
    confidence_buckets = []
    for label, lo, hi in conf_ranges:
        grp = [s for s in rows if lo <= int(s.confidence or 0) <= hi]
        confidence_buckets.append({"bucket": label, **_aggregate_calibration_group(grp)})

    model_groups: dict[str, list[TradeSetup]] = {}
    prompt_groups: dict[str, list[TradeSetup]] = {}
    for r in rows:
        model_groups.setdefault(r.llm_model or "unknown", []).append(r)
        pv = (r.ai_payload or {}).get("prompt_version") if isinstance(r.ai_payload, dict) else None
        prompt_groups.setdefault(pv or "legacy", []).append(r)

    return {
        "total_setups": len(rows),
        "confidence_buckets": confidence_buckets,
        "by_model": [
            {"llm_model": k, **_aggregate_calibration_group(v)} for k, v in sorted(model_groups.items())
        ],
        "by_prompt_version": [
            {"prompt_version": k, **_aggregate_calibration_group(v)} for k, v in sorted(prompt_groups.items())
        ],
    }


SETUP_EXPORT_CSV_COLUMNS: list[str] = [
    # Setup identity & core
    "setup_id",
    "scan_run_id",
    "created_at_utc",
    "created_at_local",
    "updated_at_utc",
    "expires_at_utc",
    "symbol",
    "strategy_used",
    "decision",
    "market_regime",
    "entry_type",
    "confidence",
    "entry_price",
    "stop_loss",
    "take_profit",
    "risk_reward_ratio",
    "sl_pct",
    "tp_pct",
    "llm_provider",
    "llm_model",
    "prompt_version",
    # Outcome & lifecycle
    "status",
    "has_entered",
    "r_multiple",
    "unrealized_pnl_pct",
    "entry_hit_at",
    "tp50_hit_at",
    "tp50_hit_price",
    "tp50_hit_pct",
    "sl_bep_at",
    "sl_bep_price",
    "missed_tp_at",
    "missed_tp_price",
    "manual_action_at",
    "manual_entry_price",
    "manual_notes",
    "resolved_at",
    "resolved_price",
    "invalidation_price",
    "invalidation_status",
    "invalidation_source",
    "invalidation_checked_at",
    "invalidation_reason",
    "invalidation_detail",
    "rationale",
    # Order execution summary
    "order_count",
    "latest_order_status",
    "latest_order_side",
    "latest_order_leverage",
    "latest_order_margin_usdt",
    "latest_order_risk_usdt",
    "latest_order_avg_fill_price",
    "latest_order_avg_close_price",
    "latest_order_realized_pnl_usdt",
    "latest_order_fee_usdt",
    "latest_order_close_reason",
    # Key features snapshot metrics
    "htf_interval",
    "ltf_interval",
    "htf_bias",
    "ltf_trend",
    "ltf_rsi",
    "ltf_atr_pct",
    "ltf_dss_k",
    "ltf_dss_d",
    "ltf_dss_cross_up",
    "ltf_dss_cross_down",
    "btc_htf_bias",
    "btc_ltf_trend",
    "funding_rate",
    "volume_24h_usdt",
    # Scan run mode & settings
    "scan_run_started_at",
    "scan_run_finished_at",
    "scan_run_status",
    "scan_run_strategy",
    "scan_mode",
    "pair_selection_mode",
    "scan_trigger_source",
    "scan_active_strategies",
    "scan_top_n_pairs",
    "scan_interval_minutes",
    "scan_min_24h_quote_volume",
    "scan_max_24h_quote_volume",
    "scan_auto_pair_min_volume",
    "scan_min_atr_pct",
    "scan_max_atr_pct",
    "scan_min_confidence",
    "scan_risk_profile",
    "scan_sl_cooldown_minutes",
    "scan_max_active_same_direction",
    "scan_ai_critic_enabled",
    "scan_ai_critic_mode",
    "scan_prescreen_enabled",
    "scan_autopilot_pool_size",
    "scan_autopilot_max_picks",
    "scan_autopilot_auto_adapt_btc",
    "scan_autopilot_triage_model_id",
    "scan_llm_provider",
    "scan_llm_model",
    "scan_llm_max_tokens",
    "scan_llm_timeout_seconds",
    "scan_total_contracts",
    "scan_top_pairs_count",
    "scan_prefiltered_count",
    "scan_ai_analyzed_count",
    "scan_setups_created_count",
    "scan_strategy_timeframe_json",
    "scan_settings_snapshot_json",
]


def _fmt_csv_dt(dt: Optional[datetime], tz_offset_minutes: Optional[int] = None) -> str:
    if dt is None:
        return ""
    target = dt - timedelta(minutes=tz_offset_minutes) if tz_offset_minutes is not None else dt
    return target.strftime("%Y-%m-%d %H:%M:%S")


def _fmt_csv_num(val: Any, decimals: Optional[int] = None) -> str:
    if val is None or val == "":
        return ""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if decimals is not None:
        return f"{num:.{decimals}f}"
    return f"{num:.8f}".rstrip("0").rstrip(".") if "." in f"{num:.8f}" else str(num)


def _compute_export_r_multiple(s: TradeSetup, entered: bool) -> str:
    if not entered:
        return ""
    st = str(s.status or "").upper()
    if st == "BEP":
        return "0.000"
    if st not in ("HIT_TP", "CLOSED_MANUAL_TP", "HIT_SL", "CLOSED_MANUAL_CL"):
        return ""
    try:
        entry = float(s.manual_entry_price if s.manual_entry_price is not None else s.entry_price)
        sl = float(s.stop_loss)
        risk = abs(entry - sl)
        if risk <= 0:
            return ""
        if s.resolved_price is not None:
            resolved = float(s.resolved_price)
            r_val = ((resolved - entry) / risk) if str(s.decision).upper() == "LONG" else ((entry - resolved) / risk)
            return f"{r_val:.3f}"
        if st in ("HIT_TP", "CLOSED_MANUAL_TP"):
            return f"{float(s.risk_reward_ratio):.3f}"
        return "-1.000"
    except (TypeError, ValueError):
        return ""


def _build_setup_export_row(s: TradeSetup, tz_offset_minutes: int) -> dict[str, Any]:
    entered = _has_setup_entered(s)
    entry_f = float(s.entry_price) if s.entry_price is not None else 0.0
    sl_f = float(s.stop_loss) if s.stop_loss is not None else 0.0
    tp_f = float(s.take_profit) if s.take_profit is not None else 0.0
    sl_pct = round(abs(entry_f - sl_f) / entry_f * 100.0, 4) if entry_f > 0 else None
    tp_pct = round(abs(tp_f - entry_f) / entry_f * 100.0, 4) if entry_f > 0 else None

    ai_payload = s.ai_payload if isinstance(s.ai_payload, dict) else {}
    feat = s.features_snapshot if isinstance(s.features_snapshot, dict) else {}
    htf = feat.get("htf_1h") or feat.get("htf") or {}
    ltf = feat.get("ltf_15m") or feat.get("ltf") or {}
    btc_ctx = feat.get("btc_context") or {}
    btc_htf = btc_ctx.get("htf") if isinstance(btc_ctx, dict) else {}
    btc_ltf = btc_ctx.get("ltf") if isinstance(btc_ctx, dict) else {}
    ticker = feat.get("ticker") or {}

    orders = list(s.order_executions or [])
    latest_order = orders[0] if orders else None

    run = s.scan_run
    snap = (run.settings_snapshot if run and isinstance(run.settings_snapshot, dict) else {}) or {}

    event_radar_snap = snap.get("event_radar") if isinstance(snap.get("event_radar"), dict) else None
    autopilot_snap = snap.get("ai_autopilot") if isinstance(snap.get("ai_autopilot"), dict) else None
    if event_radar_snap:
        trigger_source = str(event_radar_snap.get("trigger_source") or "EVENT_RADAR")
    elif autopilot_snap or str(snap.get("scan_mode") or "").upper() == "AI_AUTOPILOT":
        trigger_source = "AI_AUTOPILOT"
    else:
        trigger_source = str(snap.get("scan_mode") or "STANDARD")

    active_strats = snap.get("active_strategies")
    active_strats_str = ",".join(str(x) for x in active_strats) if isinstance(active_strats, list) else str(active_strats or "")

    strat_tfs = snap.get("strategy_timeframes") if isinstance(snap.get("strategy_timeframes"), dict) else {}
    strat_tf_entry = strat_tfs.get(s.strategy_used) if s.strategy_used in strat_tfs else strat_tfs

    return {
        "setup_id": s.id,
        "scan_run_id": s.scan_run_id or "",
        "created_at_utc": _fmt_csv_dt(s.created_at),
        "created_at_local": _fmt_csv_dt(s.created_at, tz_offset_minutes),
        "updated_at_utc": _fmt_csv_dt(s.updated_at),
        "expires_at_utc": _fmt_csv_dt(s.expires_at),
        "symbol": s.symbol,
        "strategy_used": s.strategy_used,
        "decision": s.decision,
        "market_regime": s.market_regime,
        "entry_type": s.entry_type,
        "confidence": s.confidence,
        "entry_price": _fmt_csv_num(s.entry_price),
        "stop_loss": _fmt_csv_num(s.stop_loss),
        "take_profit": _fmt_csv_num(s.take_profit),
        "risk_reward_ratio": _fmt_csv_num(s.risk_reward_ratio, 4),
        "sl_pct": _fmt_csv_num(sl_pct, 4),
        "tp_pct": _fmt_csv_num(tp_pct, 4),
        "llm_provider": s.llm_provider or "",
        "llm_model": s.llm_model or "",
        "prompt_version": ai_payload.get("prompt_version") or "",
        "status": s.status,
        "has_entered": "true" if entered else "false",
        "r_multiple": _compute_export_r_multiple(s, entered),
        "unrealized_pnl_pct": _fmt_csv_num(s.unrealized_pnl_pct, 4),
        "entry_hit_at": _fmt_csv_dt(s.entry_hit_at),
        "tp50_hit_at": _fmt_csv_dt(s.tp50_hit_at),
        "tp50_hit_price": _fmt_csv_num(s.tp50_hit_price),
        "tp50_hit_pct": "" if s.tp50_hit_pct is None else s.tp50_hit_pct,
        "sl_bep_at": _fmt_csv_dt(s.sl_bep_at),
        "sl_bep_price": _fmt_csv_num(s.sl_bep_price),
        "missed_tp_at": _fmt_csv_dt(s.missed_tp_at),
        "missed_tp_price": _fmt_csv_num(s.missed_tp_price),
        "manual_action_at": _fmt_csv_dt(s.manual_action_at),
        "manual_entry_price": _fmt_csv_num(s.manual_entry_price),
        "manual_notes": s.manual_notes or "",
        "resolved_at": _fmt_csv_dt(s.resolved_at),
        "resolved_price": _fmt_csv_num(s.resolved_price),
        "invalidation_price": _fmt_csv_num(s.invalidation_price),
        "invalidation_status": s.invalidation_status or "",
        "invalidation_source": s.invalidation_source or "",
        "invalidation_checked_at": _fmt_csv_dt(s.invalidation_checked_at),
        "invalidation_reason": s.invalidation_reason or "",
        "invalidation_detail": s.invalidation_detail or "",
        "rationale": s.rationale or "",
        "order_count": len(orders),
        "latest_order_status": latest_order.status if latest_order else "",
        "latest_order_side": latest_order.side if latest_order else "",
        "latest_order_leverage": latest_order.leverage if latest_order else "",
        "latest_order_margin_usdt": _fmt_csv_num(latest_order.margin_usdt, 4) if latest_order else "",
        "latest_order_risk_usdt": _fmt_csv_num(latest_order.risk_usdt, 4) if latest_order else "",
        "latest_order_avg_fill_price": _fmt_csv_num(latest_order.avg_fill_price) if latest_order else "",
        "latest_order_avg_close_price": _fmt_csv_num(latest_order.avg_close_price) if latest_order else "",
        "latest_order_realized_pnl_usdt": _fmt_csv_num(latest_order.realized_pnl_usdt, 4) if latest_order else "",
        "latest_order_fee_usdt": _fmt_csv_num(latest_order.fee_usdt, 4) if latest_order else "",
        "latest_order_close_reason": (latest_order.close_reason or "") if latest_order else "",
        "htf_interval": feat.get("htf_interval") or (htf.get("interval") if isinstance(htf, dict) else "") or "",
        "ltf_interval": feat.get("ltf_interval") or (ltf.get("interval") if isinstance(ltf, dict) else "") or "",
        "htf_bias": (htf.get("trend") or htf.get("bias") or "") if isinstance(htf, dict) else "",
        "ltf_trend": (ltf.get("trend") or "") if isinstance(ltf, dict) else "",
        "ltf_rsi": _fmt_csv_num(ltf.get("rsi14") if isinstance(ltf, dict) else None, 2),
        "ltf_atr_pct": _fmt_csv_num(ltf.get("atr_pct") if isinstance(ltf, dict) else None, 4),
        "ltf_dss_k": _fmt_csv_num(ltf.get("dss_k") if isinstance(ltf, dict) else None, 2),
        "ltf_dss_d": _fmt_csv_num(ltf.get("dss_d") if isinstance(ltf, dict) else None, 2),
        "ltf_dss_cross_up": "" if not isinstance(ltf, dict) or ltf.get("dss_cross_up") is None else str(bool(ltf.get("dss_cross_up"))).lower(),
        "ltf_dss_cross_down": "" if not isinstance(ltf, dict) or ltf.get("dss_cross_down") is None else str(bool(ltf.get("dss_cross_down"))).lower(),
        "btc_htf_bias": (btc_htf.get("trend") or btc_htf.get("bias") or "") if isinstance(btc_htf, dict) else "",
        "btc_ltf_trend": (btc_ltf.get("trend") or "") if isinstance(btc_ltf, dict) else "",
        "funding_rate": _fmt_csv_num(ticker.get("fundingRate") if isinstance(ticker, dict) else feat.get("funding_rate"), 6),
        "volume_24h_usdt": _fmt_csv_num(ticker.get("amount24") if isinstance(ticker, dict) else feat.get("volume_24h_usdt"), 2),
        "scan_run_started_at": _fmt_csv_dt(run.started_at) if run else "",
        "scan_run_finished_at": _fmt_csv_dt(run.finished_at) if run else "",
        "scan_run_status": run.status if run else "",
        "scan_run_strategy": run.strategy if run else "",
        "scan_mode": snap.get("scan_mode") or "",
        "pair_selection_mode": snap.get("pair_selection_mode") or "",
        "scan_trigger_source": trigger_source if run else "",
        "scan_active_strategies": active_strats_str,
        "scan_top_n_pairs": "" if snap.get("top_n_pairs") is None else snap.get("top_n_pairs"),
        "scan_interval_minutes": "" if snap.get("scan_interval_minutes") is None else snap.get("scan_interval_minutes"),
        "scan_min_24h_quote_volume": _fmt_csv_num(snap.get("min_24h_quote_volume"), 2),
        "scan_max_24h_quote_volume": _fmt_csv_num(snap.get("max_24h_quote_volume"), 2),
        "scan_auto_pair_min_volume": _fmt_csv_num(snap.get("auto_pair_min_volume"), 2),
        "scan_min_atr_pct": _fmt_csv_num(snap.get("min_atr_pct"), 4),
        "scan_max_atr_pct": _fmt_csv_num(snap.get("max_atr_pct"), 4),
        "scan_min_confidence": "" if snap.get("min_confidence") is None else snap.get("min_confidence"),
        "scan_risk_profile": snap.get("risk_profile") or "",
        "scan_sl_cooldown_minutes": "" if snap.get("sl_cooldown_minutes") is None else snap.get("sl_cooldown_minutes"),
        "scan_max_active_same_direction": "" if snap.get("max_active_same_direction") is None else snap.get("max_active_same_direction"),
        "scan_ai_critic_enabled": "" if snap.get("ai_critic_enabled") is None else str(bool(snap.get("ai_critic_enabled"))).lower(),
        "scan_ai_critic_mode": snap.get("ai_critic_mode") or "",
        "scan_prescreen_enabled": "" if snap.get("prescreen_enabled") is None else str(bool(snap.get("prescreen_enabled"))).lower(),
        "scan_autopilot_pool_size": "" if snap.get("autopilot_pool_size") is None else snap.get("autopilot_pool_size"),
        "scan_autopilot_max_picks": "" if snap.get("autopilot_max_picks") is None else snap.get("autopilot_max_picks"),
        "scan_autopilot_auto_adapt_btc": "" if snap.get("autopilot_auto_adapt_btc") is None else str(bool(snap.get("autopilot_auto_adapt_btc"))).lower(),
        "scan_autopilot_triage_model_id": snap.get("autopilot_triage_model_id") or "",
        "scan_llm_provider": (run.llm_provider if run and run.llm_provider else snap.get("llm_provider")) or "",
        "scan_llm_model": (run.llm_model if run and run.llm_model else snap.get("llm_model")) or "",
        "scan_llm_max_tokens": "" if snap.get("llm_max_tokens") is None else snap.get("llm_max_tokens"),
        "scan_llm_timeout_seconds": "" if snap.get("llm_timeout_seconds") is None else snap.get("llm_timeout_seconds"),
        "scan_total_contracts": run.total_contracts if run else "",
        "scan_top_pairs_count": run.top_pairs_count if run else "",
        "scan_prefiltered_count": run.prefiltered_count if run else "",
        "scan_ai_analyzed_count": run.ai_analyzed_count if run else "",
        "scan_setups_created_count": run.setups_created_count if run else "",
        "scan_strategy_timeframe_json": json.dumps(strat_tf_entry, ensure_ascii=False, separators=(",", ":")) if strat_tf_entry else "",
        "scan_settings_snapshot_json": json.dumps(snap, ensure_ascii=False, separators=(",", ":")) if snap else "",
    }


@app.get("/api/analytics/setups/export.csv")
def export_dashboard_setups_csv(
    start_date: Optional[str] = Query(default=None),
    end_date: Optional[str] = Query(default=None),
    tz_offset_minutes: int = Query(default=-420, alias="tz_offset"),
    db: Session = Depends(get_db),
):
    """Export complete trade setup records with scan mode & scan settings as UTF-8 CSV for the selected date range."""
    query = db.query(TradeSetup).options(
        joinedload(TradeSetup.scan_run),
        joinedload(TradeSetup.order_executions),
    )
    query = _apply_created_date_filter(query, start_date, end_date, tz_offset_minutes, column=TradeSetup.created_at)
    setups = query.order_by(desc(TradeSetup.created_at), desc(TradeSetup.id)).all()

    s_clean = start_date.strip() if start_date and start_date.strip() else None
    e_clean = end_date.strip() if end_date and end_date.strip() else None
    if s_clean and e_clean:
        date_tag = s_clean if s_clean == e_clean else f"{s_clean}_to_{e_clean}"
    elif s_clean:
        date_tag = f"from_{s_clean}"
    elif e_clean:
        date_tag = f"until_{e_clean}"
    else:
        date_tag = f"all_{utcnow().strftime('%Y%m%d_%H%M')}"
    filename = f"mexc_setups_{date_tag}.csv"

    def _generate_csv():
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=SETUP_EXPORT_CSV_COLUMNS, extrasaction="ignore")
        buf.write("\ufeff")
        writer.writeheader()
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)

        for setup in setups:
            writer.writerow(_build_setup_export_row(setup, tz_offset_minutes))
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)

    return StreamingResponse(
        _generate_csv(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Export-Row-Count": str(len(setups)),
            "Cache-Control": "no-store",
        },
    )


# --- Strategy Registry Endpoints (MySQL-backed) ---


def _sync_active_strategies_setting(db: Session) -> None:
    """Keep app_settings['active_strategies'] aligned with strategies.is_active."""
    active_names = [
        s.name
        for s in db.query(Strategy).filter(Strategy.is_active.is_(True)).order_by(Strategy.id.asc()).all()
    ]
    _upsert_setting(db, "active_strategies", ",".join(active_names), "Daftar strategi aktif dipisah koma")


@app.get("/api/strategies", response_model=list[StrategyOut])
def list_strategies(db: Session = Depends(get_db)):
    """List all trading strategies and prompt rules stored in MySQL."""
    rows = db.query(Strategy).order_by(Strategy.id.asc()).all()
    return [StrategyOut.model_validate(r) for r in rows]


@app.post("/api/strategies/sync-prompts")
def sync_strategies_from_files(
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Sync strategy prompt_text from prompts/ files without overwriting customized prompts unless force=true."""
    result = sync_builtin_prompts(db, force=force)
    return {"status": "OK", "force": force, **result}


@app.post("/api/strategies", response_model=StrategyOut, status_code=status.HTTP_201_CREATED)
def create_strategy(body: StrategyCreate, db: Session = Depends(get_db)):
    """Create a new AI trading strategy in MySQL."""
    exists = db.query(Strategy).filter(Strategy.name == body.name).first()
    if exists:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Strategi dengan kode '{body.name}' sudah terdaftar.",
        )

    row = Strategy(
        name=body.name,
        display_name=(body.display_name or body.name).strip(),
        description=body.description.strip() if body.description else None,
        trade_style=body.trade_style.strip().upper() if body.trade_style else None,
        holding_period=body.holding_period.strip() if body.holding_period else None,
        suggested_htf=body.suggested_htf.strip() if body.suggested_htf else None,
        suggested_ltf=body.suggested_ltf.strip() if body.suggested_ltf else None,
        suggested_kline_limit=body.suggested_kline_limit,
        suggested_expiry_hours=body.suggested_expiry_hours,
        prompt_text=body.prompt_text.strip(),
        min_rr=Decimal(f"{body.min_rr:.2f}"),
        is_active=body.is_active,
        router_enabled=body.router_enabled,
        is_builtin=False,
    )
    db.add(row)
    db.flush()
    _sync_active_strategies_setting(db)
    db.commit()
    db.refresh(row)
    return StrategyOut.model_validate(row)


@app.put("/api/strategies/{strategy_id}", response_model=StrategyOut)
def update_strategy(strategy_id: int, body: StrategyUpdate, db: Session = Depends(get_db)):
    """Update strategy code/name, metadata, timeframe suggestions, prompt rules, min R:R, or active state."""
    row = db.query(Strategy).filter(Strategy.id == strategy_id).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategi tidak ditemukan.")

    if body.name is not None and body.name != row.name:
        clash = db.query(Strategy).filter(Strategy.name == body.name, Strategy.id != strategy_id).first()
        if clash:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Kode strategi '{body.name}' sudah digunakan.",
            )
        old_name = row.name
        row.name = body.name
        db.query(TradeSetup).filter(TradeSetup.strategy_used == old_name).update(
            {TradeSetup.strategy_used: body.name}
        )
        db.query(ScanEvaluation).filter(ScanEvaluation.strategy_used == old_name).update(
            {ScanEvaluation.strategy_used: body.name}
        )

    if body.display_name is not None:
        row.display_name = body.display_name.strip()
    if body.description is not None:
        row.description = body.description.strip() or None
    if body.trade_style is not None:
        row.trade_style = body.trade_style.strip().upper() or None
    if body.holding_period is not None:
        row.holding_period = body.holding_period.strip() or None
    if body.suggested_htf is not None:
        row.suggested_htf = body.suggested_htf.strip() or None
    if body.suggested_ltf is not None:
        row.suggested_ltf = body.suggested_ltf.strip() or None
    if body.suggested_kline_limit is not None:
        row.suggested_kline_limit = body.suggested_kline_limit
    if body.suggested_expiry_hours is not None:
        row.suggested_expiry_hours = body.suggested_expiry_hours
    if body.prompt_text is not None:
        row.prompt_text = body.prompt_text.strip()
    if body.min_rr is not None:
        row.min_rr = Decimal(f"{body.min_rr:.2f}")
    if body.is_active is not None:
        row.is_active = body.is_active
    if body.router_enabled is not None:
        row.router_enabled = body.router_enabled

    _sync_active_strategies_setting(db)
    db.commit()
    db.refresh(row)
    return StrategyOut.model_validate(row)


@app.post("/api/strategies/{strategy_id}/toggle", response_model=StrategyOut)
def toggle_strategy(strategy_id: int, db: Session = Depends(get_db)):
    """Toggle active/inactive state of a strategy."""
    row = db.query(Strategy).filter(Strategy.id == strategy_id).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategi tidak ditemukan.")

    row.is_active = not bool(row.is_active)
    _sync_active_strategies_setting(db)
    db.commit()
    db.refresh(row)
    return StrategyOut.model_validate(row)


@app.post("/api/strategies/{strategy_id}/router-toggle", response_model=StrategyOut)
def toggle_strategy_router(strategy_id: int, db: Session = Depends(get_db)):
    """Toggle whether Router AI may pick this strategy (router_enabled)."""
    row = db.query(Strategy).filter(Strategy.id == strategy_id).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategi tidak ditemukan.")

    row.router_enabled = not bool(row.router_enabled)
    db.commit()
    db.refresh(row)
    return StrategyOut.model_validate(row)


@app.delete("/api/strategies/{strategy_id}")
def delete_strategy(strategy_id: int, db: Session = Depends(get_db)):
    """Delete a custom strategy from MySQL."""
    row = db.query(Strategy).filter(Strategy.id == strategy_id).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Strategi tidak ditemukan.")
    if row.is_builtin:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Strategi bawaan tidak dapat dihapus; cukup nonaktifkan jika tidak ingin dipakai.",
        )

    db.delete(row)
    db.flush()
    _sync_active_strategies_setting(db)
    db.commit()
    return {"deleted": True, "id": strategy_id}


# --- AI Models & Provider Settings Endpoints (MySQL-backed) ---


@app.get("/api/ai/models")
def list_ai_models(db: Session = Depends(get_db)):
    """List all registered AI models and current provider settings."""
    models = (
        db.query(AIModel)
        .order_by(AIModel.is_active.desc(), AIModel.provider.asc(), AIModel.id.asc())
        .all()
    )
    return {
        "models": [AIModelOut.model_validate(m) for m in models],
        "settings": _build_ai_settings_out(db),
    }


@app.post("/api/ai/models", response_model=AIModelOut, status_code=status.HTTP_201_CREATED)
def create_ai_model(body: AIModelCreate, db: Session = Depends(get_db)):
    """Register a new selectable AI model in MySQL."""
    clean_model_id = body.model_id.strip()
    exists = (
        db.query(AIModel)
        .filter(AIModel.provider == body.provider, AIModel.model_id == clean_model_id)
        .first()
    )
    if exists:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Model '{clean_model_id}' untuk provider '{body.provider}' sudah terdaftar.",
        )

    row = AIModel(
        name=body.name.strip(),
        model_id=clean_model_id,
        provider=body.provider,
        description=body.description.strip() if body.description else None,
        is_active=False,
        is_custom=True,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return AIModelOut.model_validate(row)


@app.put("/api/ai/models/{model_pk}", response_model=AIModelOut)
def update_ai_model(model_pk: int, body: AIModelUpdate, db: Session = Depends(get_db)):
    """Edit an existing AI model entry."""
    row = db.query(AIModel).filter(AIModel.id == model_pk).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Model AI tidak ditemukan.")

    target_provider = body.provider or row.provider
    target_model_id = body.model_id.strip() if body.model_id is not None else row.model_id

    clash = (
        db.query(AIModel)
        .filter(
            AIModel.provider == target_provider,
            AIModel.model_id == target_model_id,
            AIModel.id != model_pk,
        )
        .first()
    )
    if clash:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Model '{target_model_id}' untuk provider '{target_provider}' sudah digunakan.",
        )

    if body.name is not None:
        row.name = body.name.strip()
    row.model_id = target_model_id
    row.provider = target_provider
    if body.description is not None:
        row.description = body.description.strip()

    if row.is_active:
        _upsert_setting(db, "active_model_id", row.model_id)
        _upsert_setting(db, "llm_active_provider", row.provider)

    db.commit()
    db.refresh(row)
    return AIModelOut.model_validate(row)


@app.delete("/api/ai/models/{model_pk}")
def delete_ai_model(model_pk: int, db: Session = Depends(get_db)):
    """Delete a non-active AI model from MySQL."""
    row = db.query(AIModel).filter(AIModel.id == model_pk).first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Model AI tidak ditemukan.")
    if row.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tidak dapat menghapus model yang sedang aktif. Aktifkan model lain terlebih dahulu.",
        )
    db.delete(row)
    db.commit()
    return {"deleted": True, "id": model_pk}


@app.post("/api/ai/models/{model_pk}/activate")
def activate_ai_model(model_pk: int, db: Session = Depends(get_db)):
    """Select an AI model as active and sync active provider in app_settings."""
    target = db.query(AIModel).filter(AIModel.id == model_pk).first()
    if not target:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Model AI tidak ditemukan.")

    db.query(AIModel).update({AIModel.is_active: False})
    target.is_active = True
    _upsert_setting(db, "active_model_id", target.model_id, "Model ID AI aktif")
    _upsert_setting(db, "llm_active_provider", target.provider, "Provider LLM aktif")

    db.commit()
    db.refresh(target)
    return {
        "message": f"Model '{target.name}' ({target.provider}) diaktifkan.",
        "active_model": AIModelOut.model_validate(target),
        "settings": _build_ai_settings_out(db),
    }


@app.get("/api/ai/settings", response_model=AISettingsOut)
def get_ai_settings(db: Session = Depends(get_db)):
    """Return persistent provider settings stored in MySQL."""
    return _build_ai_settings_out(db)


@app.post("/api/ai/settings", response_model=AISettingsOut)
def update_ai_settings(body: AISettingsUpdate, db: Session = Depends(get_db)):
    """Persist OpenRouter / Command Code AI / Custom provider settings & API keys to MySQL."""
    if body.active_provider is not None:
        _upsert_setting(db, "llm_active_provider", body.active_provider, "Provider LLM aktif")
    if body.commandcode_base_url is not None:
        _upsert_setting(db, "commandcode_base_url", body.commandcode_base_url.strip())
    if body.commandcode_api_format is not None:
        _upsert_setting(
            db,
            "commandcode_api_format",
            normalize_commandcode_api_format(body.commandcode_api_format),
            "Format API Command Code (auto / openai_chat / anthropic_messages / openai_responses)",
        )
    if body.commandcode_api_key is not None and body.commandcode_api_key.strip():
        _upsert_setting(db, "commandcode_api_key", body.commandcode_api_key.strip())
    if body.openrouter_base_url is not None:
        _upsert_setting(db, "openrouter_base_url", body.openrouter_base_url.strip())
    if body.openrouter_api_key is not None and body.openrouter_api_key.strip():
        _upsert_setting(db, "openrouter_api_key", body.openrouter_api_key.strip())
    if body.custom_llm_base_url is not None:
        _upsert_setting(db, "custom_llm_base_url", body.custom_llm_base_url.strip())
    if body.custom_llm_api_key is not None and body.custom_llm_api_key.strip():
        _upsert_setting(db, "custom_llm_api_key", body.custom_llm_api_key.strip())

    db.commit()
    return _build_ai_settings_out(db)


@app.post("/api/ai/test", response_model=AITestResponse)
async def test_ai_provider_connection(
    body: Optional[AITestRequest] = None,
    db: Session = Depends(get_db),
):
    """Test live connectivity to active (or overridden) LLM provider & model."""
    resolved = resolve_active_llm_config(db)
    setting_rows = {r.key: (r.value or "") for r in db.query(AppSetting).all()}
    db.close()

    provider = (body.provider if body and body.provider else resolved["provider"]).strip()
    model_id = (body.model_id if body and body.model_id else resolved["model_id"]).strip()

    if body and body.base_url:
        base_url = body.base_url.strip()
    elif provider == "openrouter":
        base_url = setting_rows.get("openrouter_base_url") or DEFAULT_OPENROUTER_BASE_URL
    elif provider == "custom":
        base_url = setting_rows.get("custom_llm_base_url") or resolved["base_url"]
    else:
        base_url = setting_rows.get("commandcode_base_url") or DEFAULT_COMMANDCODE_BASE_URL

    if body and body.api_key and body.api_key.strip():
        api_key = body.api_key.strip()
    elif provider == "openrouter":
        api_key = setting_rows.get("openrouter_api_key") or resolved["api_key"]
    elif provider == "custom":
        api_key = setting_rows.get("custom_llm_api_key") or resolved["api_key"]
    else:
        api_key = setting_rows.get("commandcode_api_key") or resolved["api_key"]

    if body and body.api_format:
        api_format = normalize_commandcode_api_format(body.api_format)
    elif provider == "commandcode":
        api_format = normalize_commandcode_api_format(
            setting_rows.get("commandcode_api_format") or resolved.get("api_format")
        )
    else:
        api_format = "openai_chat"

    result = await test_llm_connection(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model_id=model_id,
        api_format=api_format,
    )
    return AITestResponse(**result)


# --- Frontend Serving ---


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_dashboard():
    """Serve local HTML/JS trading dashboard."""
    index_file = FRONTEND_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file), headers={"Cache-Control": "no-store"})
    return {"status": "online", "app": "mexc-ai-setup-scanner", "docs_url": "/docs"}


@app.get("/favicon.ico", include_in_schema=False)
def serve_favicon():
    """Serve the M badge SVG favicon to prevent 404 on /favicon.ico."""
    icon_file = FRONTEND_DIR / "favicon.svg"
    if icon_file.exists():
        return FileResponse(str(icon_file), media_type="image/svg+xml")
    raise HTTPException(status_code=404, detail="Favicon tidak ditemukan.")


@app.get("/flow", include_in_schema=False)
def serve_flow_page():
    """Serve interactive scan architecture & prompt audit page."""
    flow_file = FRONTEND_DIR / "flow.html"
    if flow_file.exists():
        return FileResponse(str(flow_file), headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Halaman /flow tidak ditemukan.")


@app.get("/btc", include_in_schema=False)
def serve_btc_page():
    """Serve BTC Desk page (tahap B1: kondisi & level BTC, Gerbang Regime bayangan)."""
    btc_file = FRONTEND_DIR / "btc.html"
    if btc_file.exists():
        return FileResponse(str(btc_file), headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Halaman /btc tidak ditemukan.")


@app.get("/spot", include_in_schema=False)
def serve_spot_page():
    """Serve Spot Portfolio & DCA Tracker page (Indodax IDR)."""
    spot_file = FRONTEND_DIR / "spot.html"
    if spot_file.exists():
        return FileResponse(str(spot_file), headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Halaman /spot tidak ditemukan.")


@app.get("/api/agents/live-state")
def get_agents_live_state(db: Session = Depends(get_db)):
    """Return lightweight real-time snapshot of all 8 trading-floor agents for Live AI Office (/live)."""
    from ..automation.config import get_or_create_automation_config, resolve_agent_llm_config
    from ..models import AIDecisionLog, PaperPosition

    rt_cfg = resolve_runtime_settings(db)
    auto_cfg = get_or_create_automation_config(db)
    auto_mode = str(auto_cfg.mode or "OFF").upper()
    is_live_mode = auto_mode in ("LIVE", "SEMI_AUTO_LIVE")
    execution_venue = "MEXC_LIVE" if is_live_mode else "PAPER"

    open_pos_count = (
        db.query(PaperPosition)
        .filter(PaperPosition.status.in_(["OPEN", "PARTIAL"]))
        .count()
    )
    pending_pos_count = (
        db.query(PaperPosition)
        .filter(PaperPosition.status == "PENDING")
        .count()
    )
    pending_approvals = (
        db.query(AIDecisionLog)
        .filter(AIDecisionLog.execution_status == "PENDING_APPROVAL")
        .count()
    )
    llm_active = resolve_active_llm_config(db)
    entry_llm = resolve_agent_llm_config(db, "entry_agent", cfg=auto_cfg)
    pm_crit_llm = resolve_agent_llm_config(db, "position_manager", cfg=auto_cfg)
    pm_rout_llm = resolve_agent_llm_config(db, "position_manager_routine", cfg=auto_cfg)

    def _fmt_pm(prov: Optional[str], mid: Optional[str]) -> str:
        p = str(prov or "").strip()
        m = str(mid or "").strip()
        if p and m:
            return f"{p} / {m}"
        return m or p or "-"

    active_model_label = _fmt_pm(llm_active.get("provider"), llm_active.get("model_id"))
    triage_mid = str(rt_cfg.get("autopilot_triage_model_id") or "").strip()
    if triage_mid:
        triage_row = db.query(AIModel).filter(AIModel.model_id == triage_mid).first()
        triage_prov = triage_row.provider if triage_row else llm_active.get("provider")
        triage_model_label = _fmt_pm(triage_prov, triage_mid)
    else:
        triage_model_label = active_model_label
    entry_model_label = _fmt_pm(entry_llm.get("provider"), entry_llm.get("model_id"))
    pm_crit_model_label = _fmt_pm(pm_crit_llm.get("provider"), pm_crit_llm.get("model_id"))
    pm_rout_model_label = _fmt_pm(pm_rout_llm.get("provider"), pm_rout_llm.get("model_id"))

    snap = agent_hub.snapshot()
    radar_active = is_event_radar_active(rt_cfg)
    radar_status = event_radar.get_status(active=radar_active)
    btc_alert = get_active_btc_reversal_alert(
        max_age_seconds=float(rt_cfg.get("btc_reversal_alert_ttl_minutes", 45)) * 60.0
    )

    for ag in snap["agents"]:
        aid = ag["id"]
        if aid == "btc_radar":
            ag["model"] = "System"
            if btc_alert:
                ag["state"] = "ALERT"
                ag["task"] = f"BTC Reversal {btc_alert.get('direction', '')} ({btc_alert.get('move_pct', 0):+.2f}%)"
            elif ag.get("state") == "ALERT":
                ag["state"] = "IDLE"
                ag["task"] = "Standby"
                ag["symbol"] = ""
            ag["meta"] = {**(ag.get("meta") or {}), "guard_enabled": bool(rt_cfg.get("btc_reversal_guard_enabled", True))}
        elif aid == "event_radar":
            ag["model"] = triage_model_label if radar_active else "System"
            if not radar_active:
                ag["state"] = "OFF"
                ag["task"] = "Nonaktif (Mode tidak pakai Event Radar)"
            ag["meta"] = {**(ag.get("meta") or {}), **radar_status}
        elif aid == "autopilot":
            pmode = str(rt_cfg.get("pair_selection_mode") or "AI_AUTOPILOT").upper()
            is_hybrid = is_event_radar_active(rt_cfg)
            if pmode == "CUSTOM":
                sel_n = len(rt_cfg.get("selected_pairs") or [])
                routing_on = bool(rt_cfg.get("manual_ai_routing", True))
                ag["name"] = "Pair Manual"
                ag["role"] = f"{sel_n} Pair Pilihan" + (" • Routing AI 1 strategi/pair" if routing_on else " • Semua strategi aktif")
                ag["model"] = triage_model_label if routing_on else "System"
            elif is_hybrid:
                ag["name"] = "Autopilot Hybrid"
                ag["role"] = "Stage 1/2 Triage + Hybrid Radar"
                ag["model"] = triage_model_label
            else:
                ag["name"] = "Autopilot Hunter"
                ag["role"] = "Stage 1/2 Pair Triage & Auto Scan"
                ag["model"] = triage_model_label
            ag["meta"] = {
                **(ag.get("meta") or {}),
                "pair_mode": pmode,
                "hybrid_radar": is_hybrid,
                "auto_scan": bool(rt_cfg.get("auto_scan_enabled")),
                "interval_min": int(rt_cfg.get("scan_interval_minutes") or 15),
                "scan_running": bool(scan_pipeline.is_running),
            }
            if scan_pipeline.is_running and ag["state"] == "IDLE":
                ag["state"] = "WORKING"
                ag["task"] = (scan_pipeline.current_progress or {}).get("stage_label") or "Scanning..."
        elif aid == "analyzer":
            ag["model"] = active_model_label
            if scan_pipeline.is_running and ag["state"] == "IDLE":
                ag["state"] = "WORKING"
                ag["task"] = (scan_pipeline.current_progress or {}).get("stage_label") or "Menganalisa setup..."
        elif aid == "entry_agent":
            ag["model"] = entry_model_label
            if not auto_cfg.enabled or auto_mode == "OFF":
                ag["state"] = "OFF"
                ag["task"] = "Automation OFF"
            elif auto_cfg.kill_switch_active:
                # Dicek sebelum reset OFF->IDLE supaya kill switch tidak tertutup status lama.
                ag["state"] = "ALERT"
                ag["task"] = "Kill Switch Aktif (0 token AI)"
            elif ag["state"] in ("OFF", "ALERT"):
                ag["state"] = "IDLE"
                ag["task"] = "Standby"
        elif aid == "risk_broker":
            ag["model"] = "System"
            ag["meta"] = {
                **(ag.get("meta") or {}),
                "venue": execution_venue,
                "mode": auto_mode,
                "kill_switch": bool(auto_cfg.kill_switch_active),
                "open_positions": open_pos_count,
                "pending_orders": pending_pos_count,
                "phase6_live_locked": True,
            }
            if auto_cfg.kill_switch_active:
                ag["state"] = "ALERT"
                ag["task"] = "EMERGENCY KILL SWITCH AKTIF"
            elif not auto_cfg.enabled or auto_mode == "OFF":
                ag["state"] = "OFF"
                ag["task"] = "Automation OFF"
            elif is_live_mode:
                ag["state"] = "LOCKED"
                ag["task"] = f"{auto_mode} (Phase 6 Live Terkunci)"
            elif ag["state"] in ("OFF", "ALERT", "LOCKED"):
                ag["state"] = "IDLE"
                ag["task"] = "Standby"
        elif aid == "position_manager_routine":
            ag["model"] = pm_rout_model_label
            ag["meta"] = {
                **(ag.get("meta") or {}),
                "open_positions": open_pos_count,
                "pending_orders": pending_pos_count,
                "poll_seconds": int(auto_cfg.position_manager_poll_seconds or 60),
            }
            if not auto_cfg.enabled or auto_mode == "OFF":
                ag["state"] = "OFF"
                ag["task"] = "Automation OFF"
            elif ag["state"] == "OFF":
                ag["state"] = "IDLE"
                ag["task"] = "Standby"
        elif aid == "position_manager_critical":
            ag["model"] = pm_crit_model_label
            ag["meta"] = {
                **(ag.get("meta") or {}),
                "open_positions": open_pos_count,
                "pending_orders": pending_pos_count,
            }
            if not auto_cfg.enabled or auto_mode == "OFF":
                ag["state"] = "OFF"
                ag["task"] = "Automation OFF"
            elif ag["state"] == "OFF":
                ag["state"] = "IDLE"
                ag["task"] = "Standby"
        elif aid == "telegram_bot":
            ag["model"] = "System"
            tg_on = bool(rt_cfg.get("telegram_enabled"))
            tg_new = bool(rt_cfg.get("telegram_notify_new_setup", True))
            tg_entry = bool(rt_cfg.get("telegram_notify_entry_hit", True))
            tg_bep = bool(rt_cfg.get("telegram_notify_tp50_bep", True))
            tg_tpsl = bool(rt_cfg.get("telegram_notify_tp_sl", True))
            active_flags = []
            if tg_new:
                active_flags.append("Setup")
            if tg_entry:
                active_flags.append("Entry")
            if tg_bep:
                active_flags.append("BEP")
            if tg_tpsl:
                active_flags.append("TP/SL")
            is_semi = auto_mode in ("SEMI_AUTO", "SEMI_AUTO_LIVE")
            ag["meta"] = {
                **(ag.get("meta") or {}),
                "telegram_enabled": tg_on,
                "notify_new_setup": tg_new,
                "notify_entry_hit": tg_entry,
                "notify_tp50_bep": tg_bep,
                "notify_tp_sl": tg_tpsl,
                "active_flags": active_flags,
                "semi_auto_approval": is_semi,
                "pending_approvals": pending_approvals,
            }
            if not tg_on:
                ag["state"] = "OFF"
                ag["task"] = "Telegram Nonaktif" + (" (Approval tetap aktif di Web)" if is_semi else "")
                ag["role"] = "Nonaktif di Scanner Settings"
            else:
                flags_txt = ", ".join(active_flags) if active_flags else "Tidak ada notif scanner"
                semi_txt = " + Approval Semi-Auto" if is_semi else ""
                ag["role"] = f"Aktif: {flags_txt}{semi_txt}"
                if pending_approvals > 0 and ag["state"] == "IDLE":
                    ag["state"] = "WARNING"
                    ag["task"] = f"{pending_approvals} approval menunggu konfirmasi"

    snap["system"] = {
        "automation_enabled": bool(auto_cfg.enabled),
        "automation_mode": auto_mode,
        "execution_venue": execution_venue,
        "phase6_live_locked": True,
        "kill_switch_active": bool(auto_cfg.kill_switch_active),
        "pair_selection_mode": rt_cfg.get("pair_selection_mode"),
        "hybrid_radar_enabled": is_event_radar_active(rt_cfg),
        "quiet_market_mode_enabled": bool(rt_cfg.get("quiet_market_mode_enabled")),
        "quiet_market_overrides": rt_cfg.get("quiet_market_overrides") or {},
        "auto_scan_enabled": bool(rt_cfg.get("auto_scan_enabled")),
        "scan_interval_minutes": int(rt_cfg.get("scan_interval_minutes") or 15),
        "open_positions_count": open_pos_count,
        "pending_orders_count": pending_pos_count,
        "pending_approvals_count": pending_approvals,
        "telegram_enabled": bool(rt_cfg.get("telegram_enabled")),
        "telegram_notify_new_setup": bool(rt_cfg.get("telegram_notify_new_setup", True)),
        "telegram_notify_entry_hit": bool(rt_cfg.get("telegram_notify_entry_hit", True)),
        "telegram_notify_tp50_bep": bool(rt_cfg.get("telegram_notify_tp50_bep", True)),
        "telegram_notify_tp_sl": bool(rt_cfg.get("telegram_notify_tp_sl", True)),
        "ws_clients": ws_manager.active_connections_count,
    }
    return snap


@app.get("/live", include_in_schema=False)
def serve_live_office_page():
    """Serve 2D Pixel Live AI Office visualization page."""
    live_file = FRONTEND_DIR / "live_office.html"
    if live_file.exists():
        return FileResponse(str(live_file), headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Halaman /live tidak ditemukan.")


@app.get("/automation", include_in_schema=False)
def serve_automation_page():
    """Serve AI Automation Control Center page."""
    auto_file = FRONTEND_DIR / "automation.html"
    if auto_file.exists():
        return FileResponse(str(auto_file), headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Halaman /automation tidak ditemukan.")


@app.get("/automation/guide", include_in_schema=False)
def serve_automation_guide_page():
    """Serve AI Automation Feature Guide / Info page."""
    guide_file = FRONTEND_DIR / "automation-guide.html"
    if guide_file.exists():
        return FileResponse(str(guide_file), headers={"Cache-Control": "no-store"})
    raise HTTPException(status_code=404, detail="Halaman /automation/guide tidak ditemukan.")
