"""Event-driven background scheduler for autonomous AI Position Manager (PAPER & SEMI_AUTO)."""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from ..core.agent_activity import agent_hub, emit_agent_event, iso_in_seconds
from ..core.market_mover import LATEST_BTC_MOVER_KEY
from ..core.runtime_settings import resolve_runtime_settings
from ..database import SessionLocal
from ..models import AppSetting, PaperPosition, TradeSetup, utcnow
from ..scanner.mexc_public import MexcPublicClient
from .config import get_or_create_automation_config
from .paper_broker import ACTIVE_PAPER_STATUSES, PaperBroker
from .position_manager import (
    CRITICAL_TRIGGERS,
    DRAWDOWN_MILESTONE_SL_PCT,
    PositionTrigger,
    compute_position_progress,
    detect_pending_order_trigger,
    detect_position_trigger,
    manage_paper_position,
)

log = logging.getLogger(__name__)

# In-memory trigger deduplication: position_id -> (signature, triggered_at)
# Prevents spamming the LLM on every 60s tick for the exact same milestone or candle bucket.
_last_trigger_state: dict[int, tuple[str, datetime]] = {}


def clear_scheduler_trigger_cache() -> None:
    """Reset in-memory trigger deduplication state (useful for tests or account reset)."""
    _last_trigger_state.clear()


def _get_active_btc_reversal_direction(db: Session) -> Optional[str]:
    from ..core.runtime_settings import resolve_runtime_settings

    ttl_sec = float(resolve_runtime_settings(db).get("btc_reversal_alert_ttl_minutes", 45)) * 60.0
    # 1. Check live in-memory BTC Intraday Reversal Radar alert (strictly TTL-gated by user setting!)
    try:
        from ..web import dashboard as dash_mod

        getter = getattr(dash_mod, "get_active_btc_reversal_alert", None)
        live_alert = getter(max_age_seconds=ttl_sec) if callable(getter) else None
        if isinstance(live_alert, dict) and live_alert.get("direction"):
            return str(live_alert["direction"]).strip().upper()
    except Exception:
        pass

    # 2. Fallback to persisted latest_btc_market_mover JSON in AppSetting ONLY if fresh (<= ttl_sec)
    row = db.query(AppSetting).filter(AppSetting.key == LATEST_BTC_MOVER_KEY).first()
    if not row or not row.value:
        return None
    try:
        data = json.loads(row.value)
        if not isinstance(data, dict):
            return None
        upd_str = data.get("updated_at")
        if upd_str:
            upd_dt = datetime.fromisoformat(str(upd_str).replace("Z", "+00:00")).replace(tzinfo=None)
            if (utcnow() - upd_dt).total_seconds() > ttl_sec:
                return None
        alert = data.get("reversal_alert")
        if isinstance(alert, dict) and alert.get("direction"):
            return str(alert["direction"]).strip().upper()
    except Exception:
        pass
    return None


def _build_trigger_signature(
    trigger: PositionTrigger,
    *,
    tp_pct: float,
    sl_pct: float,
    invalidation_status: Optional[str],
    btc_rev: Optional[str],
    ref_now: datetime,
) -> str:
    t = trigger.trigger_type
    if t == "PNL_MILESTONE":
        if sl_pct >= DRAWDOWN_MILESTONE_SL_PCT:
            return f"PNL_MILESTONE:DD{int(DRAWDOWN_MILESTONE_SL_PCT)}"
        bucket = 75 if tp_pct >= 75 else (50 if tp_pct >= 50 else 25)
        return f"PNL_MILESTONE:TP{bucket}"
    if t == "CANDLE_CLOSE":
        bucket_15m = int(ref_now.timestamp() // 900)
        return f"CANDLE_CLOSE:{bucket_15m}"
    if t == "INVALIDATION_SIGNAL":
        return f"INVALIDATION:{str(invalidation_status or '').upper()}"
    if t == "BTC_SHOCK":
        return f"BTC_SHOCK:{str(btc_rev or 'MOVE').upper()}"
    return f"{t}:{trigger.detail}"


def _action_cooldown_active(last_action_at: Optional[datetime], cooldown_min: int, ref_now: datetime) -> bool:
    """True while the per-position action cooldown (MOVE_SL / PARTIAL_CLOSE) still blocks a new mutation."""
    if last_action_at is None or cooldown_min <= 0:
        return False
    return (ref_now - last_action_at).total_seconds() / 60.0 < cooldown_min


def _should_fire_trigger(
    position_id: int,
    signature: str,
    *,
    is_critical: bool,
    cooldown_minutes: int,
    ref_now: datetime,
) -> bool:
    prev = _last_trigger_state.get(position_id)
    if prev is None:
        return True
    prev_sig, prev_at = prev
    if prev_sig != signature:
        return True
    # For persistent critical signals:
    # - BTC_SHOCK enters intensive monitoring (~5 min cadence) so AI can track bounces to BEP / tighten SL instead of panic-closing.
    # - Other critical signals (INVALIDATION / DD50) re-check after action cooldown.
    if is_critical:
        elapsed_min = (ref_now - prev_at).total_seconds() / 60.0
        if signature.startswith("BTC_SHOCK:"):
            intensive_min = min(5, max(3, int(cooldown_minutes or 5)))
            if elapsed_min >= intensive_min:
                return True
        elif elapsed_min >= max(5, int(cooldown_minutes or 10)):
            return True
    return False


async def run_position_manager_cycle(
    db: Session,
    *,
    now: Optional[datetime] = None,
    llm_client: Optional[httpx.AsyncClient] = None,
    public_client: Optional[MexcPublicClient] = None,
    force_candle_close: bool = False,
) -> dict[str, Any]:
    """Run one event-driven Position Manager sweep across all active PaperPositions.

    - Consumes 0 LLM tokens when automation is OFF or no position hits a meaningful trigger.
    - Evaluates SL/TP/LIMIT ticks first via PaperBroker before calling AI.
    - Uses 2-tier model routing (routine vs critical) + deduplicates identical triggers.
    """
    ref_now = now or utcnow()
    cfg = get_or_create_automation_config(db)
    mode = str(cfg.mode or "OFF").upper()

    summary: dict[str, Any] = {
        "checked_at": ref_now.isoformat(),
        "mode": mode,
        "enabled": bool(cfg.enabled),
        "positions_checked": 0,
        "triggers_fired": 0,
        "ai_actions": [],
        "skipped_dedup": 0,
        "skipped_candle_close_active": 0,
        "skipped_action_cooldown": 0,
    }

    if not cfg.enabled or mode not in ("PAPER", "SEMI_AUTO"):
        return summary

    # Fetch all active (OPEN / PARTIAL) + PENDING paper positions
    active_and_pending = (
        db.query(PaperPosition)
        .filter(PaperPosition.status.in_(("PENDING", "OPEN", "PARTIAL")))
        .order_by(PaperPosition.created_at.asc())
        .all()
    )
    if not active_and_pending:
        return summary

    # Ensure fresh live price on every poll cycle (skip only if just updated <10s ago, e.g. in unit tests or WS push)
    poll_s = float(cfg.position_manager_poll_seconds or 60)
    stale_limit_s = min(15.0, max(10.0, poll_s * 0.5))
    stale_symbols: set[str] = set()
    for p in active_and_pending:
        age_s = (ref_now - (p.updated_at or p.created_at)).total_seconds() if (p.updated_at or p.created_at) else 999.0
        if p.last_mark_price is None or float(p.last_mark_price) <= 0 or age_s >= stale_limit_s:
            stale_symbols.add(str(p.symbol).upper())

    if stale_symbols:
        own_pub = False
        pub = public_client
        if pub is None:
            rt_cfg = resolve_runtime_settings(db)
            pub = MexcPublicClient(
                base_url=rt_cfg["mexc_base_url"],
                proxy_url=rt_cfg.get("mexc_proxy_url") or None,
            )
            own_pub = True
        try:
            all_tickers: dict[str, Any] = {}
            if hasattr(pub, "get_all_tickers"):
                try:
                    all_tickers = await pub.get_all_tickers() or {}
                except Exception as tk_exc:
                    log.warning("PositionManager scheduler get_all_tickers failed: %s", tk_exc)
            for sym in sorted(stale_symbols):
                try:
                    tk = all_tickers.get(sym)
                    if tk is None and hasattr(pub, "get_ticker"):
                        tk = await pub.get_ticker(sym)
                    lp = float(tk.get("lastPrice") or tk.get("fairPrice") or 0.0) if isinstance(tk, dict) else 0.0
                    if lp > 0:
                        PaperBroker.evaluate_price_tick(db, cfg, sym, lp, now=ref_now)
                except Exception as tk_exc:
                    log.warning("PositionManager scheduler ticker update failed for %s: %s", sym, tk_exc)
        finally:
            if own_pub and hasattr(pub, "close"):
                try:
                    await pub.close()
                except Exception:
                    pass

    # Re-query active (OPEN/PARTIAL) AND PENDING paper positions after price tick evaluation
    monitored_positions = (
        db.query(PaperPosition)
        .filter(PaperPosition.status.in_(("PENDING", *ACTIVE_PAPER_STATUSES)))
        .order_by(PaperPosition.created_at.asc())
        .all()
    )
    if not monitored_positions:
        return summary

    btc_rev = _get_active_btc_reversal_direction(db)
    is_15m_close = force_candle_close or (ref_now.minute % 15 == 0)
    cooldown_min = int(cfg.position_action_cooldown_minutes or 10)

    for pos in monitored_positions:
        summary["positions_checked"] += 1
        mark_px = float(pos.last_mark_price or pos.avg_entry_price or pos.requested_entry_price or 0.0)
        if mark_px <= 0:
            continue

        entry_px = float(pos.avg_entry_price or pos.requested_entry_price)
        init_sl = float(pos.initial_stop_loss)
        tp = float(pos.take_profit)

        inv_status: Optional[str] = None
        setup_expired = False
        setup_skipped = False
        if pos.setup_id:
            setup = db.get(TradeSetup, pos.setup_id)
            if setup is not None:
                inv_status = setup.invalidation_status
                if str(setup.status or "").upper() == "SKIPPED":
                    setup_skipped = True
                if setup.expires_at is not None and ref_now >= setup.expires_at:
                    setup_expired = True

        # If user manually marked linked setup as SKIPPED while LIMIT is still PENDING -> cancel immediately (0 LLM tokens)
        if pos.status == "PENDING" and setup_skipped:
            PaperBroker.cancel_pending_position(db, pos.id, reason="SETUP_SKIPPED", now=ref_now)
            summary["ai_actions"].append(
                {
                    "position_id": pos.id,
                    "symbol": pos.symbol,
                    "trigger": "SETUP_SKIPPED",
                    "action": "CANCEL_ORDER",
                    "execution_status": "EXECUTED",
                    "bep_moved": False,
                }
            )
            continue

        if pos.status == "PENDING":
            waiting_min = max(0.0, (ref_now - (pos.created_at or ref_now)).total_seconds() / 60.0)
            trigger = detect_pending_order_trigger(
                direction=pos.direction,
                entry_price=entry_px,
                stop_loss=init_sl,
                take_profit=tp,
                current_price=mark_px,
                waiting_minutes=waiting_min,
                candle_closed=is_15m_close,
                invalidation_status=inv_status,
                btc_reversal_direction=btc_rev,
                setup_expired=setup_expired,
            )
        else:
            trigger = detect_position_trigger(
                direction=pos.direction,
                entry_price=entry_px,
                stop_loss=init_sl,
                take_profit=tp,
                current_price=mark_px,
                candle_closed=is_15m_close,
                invalidation_status=inv_status,
                btc_reversal_direction=btc_rev,
            )
        if trigger is None:
            continue

        # Call-budget guard: CANDLE_CLOSE on ACTIVE positions produced ~480 HOLD-only LLM calls with ~1% action rate
        # (paper data 4-12 Dec 2026). Keep it for PENDING limit orders only; other triggers still run.
        if trigger.trigger_type == "CANDLE_CLOSE" and pos.status in ACTIVE_PAPER_STATUSES:
            summary["skipped_candle_close_active"] += 1
            continue

        tp_pct, sl_pct = compute_position_progress(pos.direction, entry_px, init_sl, tp, mark_px)
        sig = _build_trigger_signature(
            trigger,
            tp_pct=tp_pct,
            sl_pct=sl_pct,
            invalidation_status=inv_status,
            btc_rev=btc_rev,
            ref_now=ref_now,
        )

        if not _should_fire_trigger(
            pos.id,
            sig,
            is_critical=trigger.is_critical,
            cooldown_minutes=cooldown_min,
            ref_now=ref_now,
        ):
            summary["skipped_dedup"] += 1
            continue

        # Call-budget guard: while the action cooldown is active, a non-critical trigger would only yield a
        # MOVE_SL/PARTIAL_CLOSE that the Risk Engine rejects (45 such rejects in paper data). Skip the LLM call
        # without recording the signature, so the trigger is re-evaluated once the cooldown ends.
        # Critical triggers (BTC_SHOCK, INVALIDATION, MANUAL, ...) are never skipped.
        if (
            pos.status in ACTIVE_PAPER_STATUSES
            and not trigger.is_critical
            and trigger.trigger_type not in CRITICAL_TRIGGERS
            and _action_cooldown_active(pos.last_action_at, cooldown_min, ref_now)
        ):
            summary["skipped_action_cooldown"] += 1
            continue

        _last_trigger_state[pos.id] = (sig, ref_now)
        summary["triggers_fired"] += 1

        try:
            res = await manage_paper_position(
                db,
                pos.id,
                mark_px,
                trigger=trigger,
                client=llm_client,
                now=ref_now,
            )
            summary["ai_actions"].append(
                {
                    "position_id": pos.id,
                    "symbol": pos.symbol,
                    "trigger": trigger.trigger_type,
                    "action": (res.get("decision") or {}).get("action"),
                    "execution_status": (res.get("execution") or {}).get("execution_status"),
                    "bep_moved": res.get("bep_moved", False),
                }
            )
        except Exception as exc:
            log.warning("Auto Position Manager failed for paper #%s (%s): %s", pos.id, pos.symbol, exc)

    return summary


async def position_manager_background_loop(poll_interval_seconds: float = 60.0) -> None:
    """Long-running asyncio background task driving event-driven AI Position Management."""
    default_interval = max(15.0, float(poll_interval_seconds))
    # Short startup grace period so DB & WS initialize cleanly
    await asyncio.sleep(10.0)
    while True:
        sleep_seconds = default_interval
        try:
            db = SessionLocal()
            try:
                cfg = get_or_create_automation_config(db)
                sleep_seconds = max(15.0, min(600.0, float(cfg.position_manager_poll_seconds or default_interval)))
                res = await run_position_manager_cycle(db)
                if cfg.enabled and str(cfg.mode or "OFF").upper() in ("PAPER", "SEMI_AUTO"):
                    agent_hub.set_next_run(
                        "position_manager_routine",
                        iso_in_seconds(sleep_seconds),
                        meta={"open_positions": res.get("positions_checked", 0), "poll_seconds": int(sleep_seconds)},
                        reset_to_idle=(int(res.get("triggers_fired", 0) or 0) == 0),
                    )
                else:
                    emit_agent_event(
                        "position_manager_routine",
                        "OFF",
                        "Automation OFF",
                        clear_next_run=True,
                        log_event=False,
                    )
                if res["triggers_fired"] > 0:
                    log.info(
                        "Auto Position Manager cycle: checked=%s triggers=%s actions=%s",
                        res["positions_checked"],
                        res["triggers_fired"],
                        res["ai_actions"],
                    )
            finally:
                db.close()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Position Manager background loop error: %s", exc)
        await asyncio.sleep(sleep_seconds)
