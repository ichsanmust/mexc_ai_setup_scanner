"""REST API endpoints for Automation Config, Kill Switch, Portfolio State, AI Decision Audit Logs, and Circuit Events."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import desc
from sqlalchemy.orm import Session

from ..automation.config import (
    AGENT_MODEL_FIELD_BY_ROLE,
    get_losing_streak_reduce_after,
    get_losing_streak_size_multiplier,
    get_or_create_automation_config,
    get_semi_auto_reject_cooldown_minutes,
    resolve_agent_llm_config,
    set_kill_switch,
    update_automation_config,
)
from ..automation.entry_agent import approve_and_route_setup
from ..automation.execution_router import ExecutionRouter
from ..automation.paper_broker import PaperBroker
from ..automation.portfolio_state import build_portfolio_state
from ..automation.position_manager import (
    PositionTrigger,
    compute_ai_vs_static_comparison,
    compute_counterfactual_comparison,
    manage_paper_position,
)
from ..automation.reconciler import reconcile_mexc_positions
from ..automation.scheduler import clear_scheduler_trigger_cache, run_position_manager_cycle
from ..automation.shadow_metrics import compute_shadow_readiness, get_paper_epoch, resolve_since, set_paper_epoch
from ..automation.telegram_bot import (
    approve_pending_decision,
    emergency_close_all_positions,
    fetch_live_symbol_price,
    handle_telegram_update,
    reject_pending_decision,
    sync_web_decision_to_telegram,
)
from ..core.runtime_settings import resolve_runtime_settings
from ..core.telegram_notifier import send_telegram_message
from ..database import get_db
from ..models import AIDecisionLog, AutomationConfig, PaperOrder, PaperPosition, RiskCircuitEvent, TradeSetup, utcnow
from ..web.ws_manager import ws_manager
from ..schemas import (
    AIDecisionLogListResponse,
    AIDecisionLogOut,
    AutomationConfigOut,
    AutomationConfigUpdate,
    KillSwitchRequest,
    PaperOrderListResponse,
    PaperOrderOut,
    PaperPositionActionRequest,
    PaperPositionListResponse,
    PaperPositionOut,
    PaperTickRequest,
    ResolvedAgentModelOut,
    RiskCircuitEventListResponse,
    RiskCircuitEventOut,
)

router = APIRouter(prefix="/api/automation", tags=["automation"])


def _serialize_config(db: Session, cfg: AutomationConfig) -> AutomationConfigOut:
    resolved_models: dict[str, ResolvedAgentModelOut] = {}
    for role, field_name in AGENT_MODEL_FIELD_BY_ROLE.items():
        llm_cfg = resolve_agent_llm_config(db, role, cfg=cfg)
        override_val = getattr(cfg, field_name, None)
        resolved_models[role] = ResolvedAgentModelOut(
            provider=llm_cfg.get("provider", "commandcode"),
            model_id=llm_cfg.get("model_id", ""),
            model_name=llm_cfg.get("model_name", llm_cfg.get("model_id", "")),
            is_override=bool(override_val and str(override_val).strip()),
        )

    base = AutomationConfigOut.model_validate(cfg)
    base.resolved_models = resolved_models
    base.semi_auto_reject_cooldown_minutes = get_semi_auto_reject_cooldown_minutes(db)
    base.losing_streak_reduce_after = get_losing_streak_reduce_after(db)
    base.losing_streak_size_multiplier = get_losing_streak_size_multiplier(db)
    return base


@router.get("/config", response_model=AutomationConfigOut)
def get_automation_config(db: Session = Depends(get_db)):
    """Read current automation configuration, guardrails, and resolved per-role AI models."""
    cfg = get_or_create_automation_config(db)
    return _serialize_config(db, cfg)


@router.post("/config", response_model=AutomationConfigOut)
def save_automation_config(payload: AutomationConfigUpdate, db: Session = Depends(get_db)):
    """Update automation mode, hard risk limits, and optional per-agent model overrides."""
    try:
        cfg = update_automation_config(db, payload.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    ws_manager.broadcast_from_sync("config_updated", {"source": "automation"})
    return _serialize_config(db, cfg)


@router.post("/kill-switch", response_model=AutomationConfigOut)
def toggle_kill_switch(payload: KillSwitchRequest, db: Session = Depends(get_db)):
    """Activate or release the global emergency Kill Switch."""
    cfg = set_kill_switch(db, active=payload.active, reason=payload.reason)
    ws_manager.broadcast_from_sync("config_updated", {"source": "kill_switch"})
    return _serialize_config(db, cfg)


@router.get("/portfolio-state")
def get_portfolio_state(db: Session = Depends(get_db)):
    """Return current normalized portfolio & risk state snapshot."""
    cfg = get_or_create_automation_config(db)
    snapshot = build_portfolio_state(db, mode=cfg.mode)
    return snapshot.to_dict()


@router.get("/decisions", response_model=AIDecisionLogListResponse)
def list_ai_decision_logs(
    decision_type: Optional[str] = Query(default=None),
    symbol: Optional[str] = Query(default=None),
    position_id: Optional[str] = Query(default=None),
    execution_status: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD (inklusif)"),
    date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD (inklusif)"),
    tz_offset_minutes: int = Query(default=-420, alias="tz_offset", ge=-840, le=840),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List immutable AI decision audit logs with optional filters and timezone-aware date range."""
    q = db.query(AIDecisionLog)
    if decision_type:
        q = q.filter(AIDecisionLog.decision_type == decision_type.strip().upper())
    if symbol:
        q = q.filter(AIDecisionLog.symbol.ilike(f"%{symbol.strip().upper()}%"))
    if position_id:
        q = q.filter(AIDecisionLog.position_id == position_id.strip())
    if execution_status:
        q = q.filter(AIDecisionLog.execution_status == execution_status.strip().upper())
    if date_from:
        try:
            # Convert local YYYY-MM-DD 00:00:00 (e.g. WIB tz_offset=-420 -> -7h) to naive UTC
            dt_from_utc = datetime.strptime(date_from.strip()[:10], "%Y-%m-%d") + timedelta(minutes=tz_offset_minutes)
            q = q.filter(AIDecisionLog.created_at >= dt_from_utc)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to_utc = (
                datetime.strptime(date_to.strip()[:10], "%Y-%m-%d")
                + timedelta(days=1)
                + timedelta(minutes=tz_offset_minutes)
            )
            q = q.filter(AIDecisionLog.created_at < dt_to_utc)
        except ValueError:
            pass

    total = q.count()
    rows = (
        q.order_by(desc(AIDecisionLog.created_at), desc(AIDecisionLog.id))
        .offset(offset)
        .limit(limit)
        .all()
    )
    return AIDecisionLogListResponse(
        total=total,
        items=[AIDecisionLogOut.model_validate(r) for r in rows],
    )


@router.get("/circuit-events", response_model=RiskCircuitEventListResponse)
def list_circuit_events(
    active_only: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List risk circuit breaker events (optionally filtered to currently active pauses) with pagination."""
    q = db.query(RiskCircuitEvent)
    if active_only:
        now = utcnow()
        q = q.filter(
            RiskCircuitEvent.resolved_at.is_(None),
            (RiskCircuitEvent.paused_until.is_(None)) | (RiskCircuitEvent.paused_until > now),
        )
    total = q.count()
    rows = (
        q.order_by(desc(RiskCircuitEvent.created_at), desc(RiskCircuitEvent.id))
        .offset(offset)
        .limit(limit)
        .all()
    )
    return RiskCircuitEventListResponse(
        total=total,
        items=[RiskCircuitEventOut.model_validate(r) for r in rows],
    )


@router.post("/circuit-events/{event_id}/resolve", response_model=RiskCircuitEventOut)
def resolve_circuit_event(event_id: int, db: Session = Depends(get_db)):
    """Manually resolve an active risk circuit breaker event."""
    ev = db.get(RiskCircuitEvent, event_id)
    if ev is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Circuit event tidak ditemukan")
    if ev.resolved_at is None:
        ev.resolved_at = utcnow()
        db.add(ev)
        db.commit()
        db.refresh(ev)
    return RiskCircuitEventOut.model_validate(ev)


@router.get("/paper/summary")
def get_paper_summary(db: Session = Depends(get_db)):
    """Return Paper / Shadow Trading virtual equity, winrate, profit factor, drawdown, and equity curve."""
    cfg = get_or_create_automation_config(db)
    return PaperBroker.compute_account_summary(db, cfg)


@router.get("/paper/positions", response_model=PaperPositionListResponse)
def list_paper_positions(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    symbol: Optional[str] = Query(default=None),
    direction: Optional[str] = Query(default=None),
    date_from: Optional[str] = Query(default=None, description="YYYY-MM-DD (inklusif)"),
    date_to: Optional[str] = Query(default=None, description="YYYY-MM-DD (inklusif)"),
    tz_offset_minutes: int = Query(default=-420, alias="tz_offset", ge=-840, le=840),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List virtual paper positions with optional symbol, direction, status, and date range filters."""
    q = db.query(PaperPosition)
    if status_filter:
        q = q.filter(PaperPosition.status == status_filter.strip().upper())
    if symbol:
        sym_q = symbol.strip().upper()
        q = q.filter(PaperPosition.symbol.ilike(f"%{sym_q}%"))
    if direction:
        q = q.filter(PaperPosition.direction == direction.strip().upper())
    if date_from:
        try:
            dt_from_utc = datetime.strptime(date_from.strip()[:10], "%Y-%m-%d") + timedelta(minutes=tz_offset_minutes)
            q = q.filter(PaperPosition.created_at >= dt_from_utc)
        except ValueError:
            pass
    if date_to:
        try:
            dt_to_utc = (
                datetime.strptime(date_to.strip()[:10], "%Y-%m-%d")
                + timedelta(days=1)
                + timedelta(minutes=tz_offset_minutes)
            )
            q = q.filter(PaperPosition.created_at < dt_to_utc)
        except ValueError:
            pass
    total = q.count()
    rows = (
        q.order_by(desc(PaperPosition.created_at), desc(PaperPosition.id))
        .offset(offset)
        .limit(limit)
        .all()
    )
    return PaperPositionListResponse(
        total=total,
        items=[PaperPositionOut.model_validate(r) for r in rows],
    )


@router.get("/paper/orders", response_model=PaperOrderListResponse)
def list_paper_orders(
    position_id: Optional[int] = Query(default=None),
    symbol: Optional[str] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
):
    """List virtual paper orders (fills, partial closes, SL updates, triggers)."""
    q = db.query(PaperOrder)
    if position_id is not None:
        q = q.filter(PaperOrder.position_id == position_id)
    if symbol:
        q = q.filter(PaperOrder.symbol == symbol.strip().upper())
    total = q.count()
    rows = (
        q.order_by(desc(PaperOrder.created_at), desc(PaperOrder.id))
        .offset(offset)
        .limit(limit)
        .all()
    )
    return PaperOrderListResponse(
        total=total,
        items=[PaperOrderOut.model_validate(r) for r in rows],
    )


@router.post("/paper/tick")
def evaluate_paper_tick(payload: PaperTickRequest, db: Session = Depends(get_db)):
    """Evaluate pending/open paper positions for a symbol against a price or candle high/low."""
    cfg = get_or_create_automation_config(db)
    stats = PaperBroker.evaluate_price_tick(
        db,
        cfg,
        payload.symbol,
        payload.price,
        high=payload.high,
        low=payload.low,
    )
    return {"symbol": payload.symbol.upper(), "price": payload.price, **stats}


@router.post("/paper/positions/{position_id}/action")
def execute_paper_position_action(
    position_id: int,
    payload: PaperPositionActionRequest,
    db: Session = Depends(get_db),
):
    """Route a position management action through HardRiskEngine onto a PaperPosition."""
    outcome = ExecutionRouter.route_position_action(
        db,
        paper_position_id=position_id,
        action=payload.action,
        mark_price=payload.mark_price,
        new_stop_loss=payload.new_stop_loss,
        partial_close_pct=payload.partial_close_pct,
        severe_invalidation=payload.severe_invalidation,
        reasoning=payload.reasoning,
    )
    return outcome.to_dict()


@router.get("/paper/positions/{position_id}/audit-chart")
async def get_paper_position_audit_chart(
    position_id: int,
    interval: str = Query(default="Min15"),
    limit: int = Query(default=250, ge=30, le=500),
    db: Session = Depends(get_db),
):
    """Return candlestick OHLCV + level lines + AI action & execution markers for interactive Audit Chart."""
    from datetime import timezone
    from ..scanner.mexc_public import INTERVAL_SECONDS_MAP, MexcPublicClient

    pos = db.get(PaperPosition, position_id)
    if pos is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"PaperPosition #{position_id} tidak ditemukan")

    allowed_intervals = {"Min1", "Min5", "Min15", "Min60", "Hour4"}
    eff_interval = interval if interval in allowed_intervals else "Min15"
    step_sec = INTERVAL_SECONDS_MAP.get(eff_interval, 900)

    def _to_ts(dt: Optional[datetime]) -> int:
        if dt is None:
            return int(datetime.now(timezone.utc).timestamp())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())

    pos_key = f"paper:{pos.id}"
    orders = (
        db.query(PaperOrder)
        .filter(PaperOrder.position_id == pos.id)
        .order_by(PaperOrder.created_at.asc(), PaperOrder.id.asc())
        .all()
    )
    decisions = (
        db.query(AIDecisionLog)
        .filter(AIDecisionLog.position_id == pos_key)
        .order_by(AIDecisionLog.created_at.asc(), AIDecisionLog.id.asc())
        .all()
    )

    linked_setup = db.get(TradeSetup, pos.setup_id) if pos.setup_id else None
    original_tp = (
        float(linked_setup.take_profit)
        if linked_setup and linked_setup.take_profit is not None
        else float(pos.take_profit or 0.0)
    )

    now_ts = int(datetime.now(timezone.utc).timestamp())
    start_ref = _to_ts(pos.opened_at or pos.created_at)
    end_ref = _to_ts(pos.closed_at) if pos.closed_at else now_ts
    # Pad window so context before entry & after close is visible
    fetch_start = max(0, start_ref - step_sec * 40)
    fetch_end = min(now_ts, end_ref + step_sec * 25) if pos.closed_at else now_ts

    rt_cfg = resolve_runtime_settings(db)
    pub = MexcPublicClient(
        base_url=rt_cfg.get("mexc_base_url") or None,
        proxy_url=rt_cfg.get("mexc_proxy_url") or None,
    )
    candles: list[dict] = []
    try:
        candles = await pub.get_kline(
            pos.symbol,
            interval=eff_interval,
            limit=limit,
            start_ts=fetch_start,
            end_ts=fetch_end,
        )
    except Exception:
        candles = []
    finally:
        if hasattr(pub, "aclose"):
            await pub.aclose()
        elif hasattr(pub, "close"):
            await pub.close()

    def _nearest_candle_close(ts: int, fallback: float) -> float:
        if not candles:
            return fallback
        best = candles[0]
        best_diff = abs(int(best["time"]) - ts)
        for c in candles:
            diff = abs(int(c["time"]) - ts)
            if diff < best_diff:
                best = c
                best_diff = diff
        return float(best.get("close") or fallback)

    entry_px = float(pos.avg_entry_price or pos.requested_entry_price or 0.0)
    events: list[dict] = []

    # 1. Executed PaperOrder events (exact fill prices, SL moves, partial closes, TP triggers)
    for o in orders:
        ts = _to_ts(o.created_at)
        act = str(o.action or "").upper()
        px = float(o.fill_price or o.requested_price or 0.0)
        if px <= 0:
            px = _nearest_candle_close(ts, entry_px)

        if act in ("OPEN", "OPEN_ORDER", "LIMIT_FILL"):
            kind = "ENTRY"
        elif act == "MOVE_SL":
            kind = "MOVE_SL"
        elif act == "PARTIAL_CLOSE":
            kind = "PARTIAL_CLOSE"
        elif act in ("EXTEND_TP", "REMOVE_TP"):
            kind = "TP_UPDATE"
            px = _nearest_candle_close(ts, entry_px)
        elif act in ("CLOSE_NOW", "SL_TRIGGER", "TP_TRIGGER", "CANCEL_ORDER"):
            kind = "CLOSE"
        else:
            kind = "ORDER"

        events.append(
            {
                "id": f"order:{o.id}",
                "source": "ORDER",
                "kind": kind,
                "action": act,
                "time_ts": ts,
                "time_iso": o.created_at.isoformat() if o.created_at else None,
                "price": round(px, 8),
                "qty": float(o.qty or 0.0),
                "pnl_usdt": float(o.realized_pnl_usdt or 0.0),
                "status": o.status,
                "decision_role": "Entry Approval" if kind == "ENTRY" else "PaperBroker / System",
                "trigger_type": None,
                "model_used": None,
                "provider_used": None,
                "confidence": None,
                "reasoning": o.notes or f"{act} @ {px:g}",
                "is_routine_or_blocked": False,
            }
        )

    # 2. AI Decision Audit Log events (for reasoning, HOLD, REJECTED, PENDING_APPROVAL)
    for d in decisions:
        ts = _to_ts(d.created_at)
        snap = d.input_snapshot_json if isinstance(d.input_snapshot_json, dict) else {}
        pos_snap = snap.get("position") if isinstance(snap.get("position"), dict) else {}
        trig_snap = snap.get("trigger") if isinstance(snap.get("trigger"), dict) else {}
        params = snap.get("pending_action_params") if isinstance(snap.get("pending_action_params"), dict) else {}
        act = str(d.ai_action or "").upper()
        exec_st = str(d.execution_status or "").upper()
        dtype = str(d.decision_type or "").upper()
        trig_type = str(trig_snap.get("trigger_type") or "").upper() or None
        is_crit = bool(trig_snap.get("is_critical"))

        if dtype == "ENTRY":
            dec_role = "Entry Approval"
        elif dtype == "POSITION_MGMT":
            dec_role = "Position Manager (Kritikal)" if is_crit else "Position Manager (Rutin)"
        else:
            dec_role = dtype or "AI Agent"

        # Determine most meaningful price on chart for this AI decision
        if act == "MOVE_SL" and params.get("new_stop_loss"):
            px = float(params["new_stop_loss"])
        elif params.get("mark_price"):
            px = float(params["mark_price"])
        elif pos_snap.get("current_price"):
            px = float(pos_snap["current_price"])
        else:
            px = _nearest_candle_close(ts, entry_px)

        is_routine_or_blocked = act == "HOLD" or exec_st in ("REJECTED", "SKIPPED", "FAILED")
        # Skip duplicate executed ENTRY/MOVE_SL/PARTIAL_CLOSE/CLOSE_NOW if PaperOrder already marks it,
        # OR attach AI metadata to matching order event within 90s!
        if exec_st == "EXECUTED" and act in ("OPEN_ORDER", "MOVE_SL", "PARTIAL_CLOSE", "CLOSE_NOW", "CANCEL_ORDER"):
            matched_order = None
            for ev in events:
                if ev["source"] == "ORDER" and abs(ev["time_ts"] - ts) <= 90:
                    if (act == "OPEN_ORDER" and ev["kind"] == "ENTRY") or (ev["action"] == act):
                        matched_order = ev
                        break
            if matched_order is not None:
                matched_order["decision_role"] = dec_role
                matched_order["trigger_type"] = trig_type
                matched_order["model_used"] = d.model_used
                matched_order["provider_used"] = d.provider_used
                matched_order["confidence"] = float(d.confidence) if d.confidence is not None else None
                if d.reasoning:
                    matched_order["reasoning"] = d.reasoning
                continue

        events.append(
            {
                "id": f"decision:{d.id}",
                "source": "AI_DECISION",
                "kind": "AI_BLOCKED" if exec_st in ("REJECTED", "FAILED") else ("AI_HOLD" if act == "HOLD" else "AI_PENDING"),
                "action": act,
                "time_ts": ts,
                "time_iso": d.created_at.isoformat() if d.created_at else None,
                "price": round(px, 8),
                "qty": None,
                "pnl_usdt": None,
                "status": exec_st,
                "decision_role": dec_role,
                "trigger_type": trig_type,
                "model_used": d.model_used,
                "provider_used": d.provider_used,
                "confidence": float(d.confidence) if d.confidence is not None else None,
                "reasoning": d.risk_reject_reason or d.reasoning or "-",
                "is_routine_or_blocked": is_routine_or_blocked,
            }
        )

    events.sort(key=lambda e: (e["time_ts"], 0 if e["source"] == "ORDER" else 1))

    pos_out = PaperPositionOut.model_validate(pos).model_dump()
    pos_out["original_take_profit"] = original_tp
    return {
        "position": pos_out,
        "interval": eff_interval,
        "candles": candles,
        "events": events,
    }


@router.post("/paper/positions/{position_id}/cancel")
def cancel_single_paper_order(
    position_id: int,
    reason: str = Query(default="MANUAL_CANCEL"),
    db: Session = Depends(get_db),
):
    """Cancel a single PENDING limit paper order and release frozen margin."""
    try:
        pos = PaperBroker.cancel_pending_position(db, position_id, reason=reason)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return PaperPositionOut.model_validate(pos)


@router.post("/paper/reset")
def reset_paper_account(db: Session = Depends(get_db)):
    """Reset all virtual paper positions and orders back to initial balance."""
    clear_scheduler_trigger_cache()
    return PaperBroker.reset_account(db)


@router.post("/entry-agent/evaluate/{setup_id}")
async def evaluate_setup_with_entry_agent(
    setup_id: int,
    current_price: Optional[float] = Query(default=None, gt=0),
    spread_pct: Optional[float] = Query(default=None, ge=0),
    db: Session = Depends(get_db),
):
    """Trigger the portfolio-aware Entry Approval Agent on an existing TradeSetup."""
    setup = db.get(TradeSetup, setup_id)
    if setup is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Setup tidak ditemukan")
    outcome = await approve_and_route_setup(
        db,
        setup,
        current_price=current_price,
        spread_pct=spread_pct,
    )
    if outcome is None:
        return {
            "execution_status": "SKIPPED",
            "reason": "Automasi nonaktif (mode OFF atau enabled=false)",
        }
    return outcome.to_dict()


@router.post("/position-manager/evaluate/{position_id}")
async def evaluate_paper_position_with_ai(
    position_id: int,
    mark_price: float = Query(..., gt=0),
    trigger_type: str = Query(default="MANUAL_TRIGGER"),
    trigger_detail: str = Query(default="Evaluasi manual Position Manager Agent"),
    is_critical: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    """Run AI Position Manager Agent on an active PaperPosition and execute through HardRiskEngine."""
    trig = PositionTrigger(
        trigger_type=trigger_type.strip().upper(),
        detail=trigger_detail.strip(),
        is_critical=is_critical,
    )
    try:
        return await manage_paper_position(db, position_id, mark_price, trigger=trig)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get("/paper/comparison")
def get_paper_ai_vs_static_comparison(db: Session = Depends(get_db)):
    """Compare AI-managed vs untouched filled PaperPositions (USDT + R) within the current paper period."""
    return compute_ai_vs_static_comparison(db, since=resolve_since(db))


@router.get("/paper/readiness")
def get_paper_shadow_readiness(
    since: Optional[datetime] = Query(default=None, description="Override awal periode (UTC); default = epoch paper"),
    db: Session = Depends(get_db),
):
    """Paper shadow readiness: PF/avg R, Go/No-Go gate, SEMI_AUTO approval rate, LLM calls/tokens."""
    return compute_shadow_readiness(db, since=since)


class PaperEpochIn(BaseModel):
    start: Optional[datetime] = None  # UTC; null = hitung seluruh histori
    note: str = Field(default="", max_length=200)
    use_now: bool = False


@router.get("/paper/epoch")
def get_paper_epoch_setting(db: Session = Depends(get_db)):
    ep = get_paper_epoch(db)
    return {"start": ep["start"].isoformat() if ep["start"] else None, "note": ep["note"], "set_at": ep["set_at"]}


@router.post("/paper/epoch")
def save_paper_epoch_setting(payload: PaperEpochIn, db: Session = Depends(get_db)):
    """Start a new paper period for Go/No-Go WITHOUT deleting history (unlike POST /paper/reset)."""
    start = utcnow() if payload.use_now else payload.start
    ep = set_paper_epoch(db, start, payload.note)
    ws_manager.broadcast_from_sync("config_updated", {"source": "automation_epoch"})
    return {"start": ep["start"].isoformat() if ep["start"] else None, "note": ep["note"], "set_at": ep["set_at"]}


@router.post("/paper/counterfactual")
async def run_paper_counterfactual_comparison(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    """On-demand counterfactual What-If simulation: Actual AI-Managed vs Hold-to-Initial-TP/SL on the exact same closed trades."""
    return await compute_counterfactual_comparison(db, limit=limit)


@router.post("/position-manager/run-cycle")
async def trigger_position_manager_cycle(
    force_candle_close: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Run one event-driven Position Manager sweep across all active PaperPositions immediately."""
    return await run_position_manager_cycle(db, force_candle_close=force_candle_close)


@router.post("/reconcile")
async def run_mexc_reconciliation(
    auto_repair_hard_sl: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Run DB vs MEXC reconciliation check (closed sync, orphan detection, exchange-side hard SL guard)."""
    report = await reconcile_mexc_positions(db, auto_repair_hard_sl=auto_repair_hard_sl)
    return report.to_dict()


@router.post("/decisions/prune")
def prune_ai_decision_logs(
    before_date: Optional[str] = Query(default=None, description="YYYY-MM-DD (inclusive, hapus dari tanggal ini ke belakang)"),
    tz_offset: int = Query(default=-420, description="JS getTimezoneOffset minutes (WIB = -420)"),
    keep_pending_approval: bool = Query(default=True),
    dry_run: bool = Query(default=False),
    db: Session = Depends(get_db),
):
    """Preview or batch-delete old AI Decision Audit Logs from `before_date` backwards (safe: only touches ai_decision_logs)."""
    q = db.query(AIDecisionLog.id)
    cutoff_utc: Optional[datetime] = None
    if before_date and before_date.strip():
        try:
            d = datetime.strptime(before_date.strip(), "%Y-%m-%d")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Format before_date tidak valid (wajib YYYY-MM-DD)",
            ) from exc
        # Inclusive through 23:59:59 local date -> strictly < next local midnight in UTC
        cutoff_utc = d + timedelta(days=1) + timedelta(minutes=int(tz_offset))
        q = q.filter(AIDecisionLog.created_at < cutoff_utc)

    if keep_pending_approval:
        q = q.filter(AIDecisionLog.execution_status != "PENDING_APPROVAL")

    matched_ids = [int(r[0]) for r in q.all()]
    total_matched = len(matched_ids)

    if dry_run or total_matched == 0:
        return {
            "dry_run": bool(dry_run),
            "before_date": before_date.strip() if before_date else None,
            "keep_pending_approval": bool(keep_pending_approval),
            "matched_count": total_matched,
            "deleted_count": 0,
        }

    deleted_total = 0
    batch_size = 500
    for i in range(0, total_matched, batch_size):
        chunk = matched_ids[i : i + batch_size]
        deleted_total += (
            db.query(AIDecisionLog)
            .filter(AIDecisionLog.id.in_(chunk))
            .delete(synchronize_session=False)
        )
        db.commit()

    return {
        "dry_run": False,
        "before_date": before_date.strip() if before_date else None,
        "keep_pending_approval": bool(keep_pending_approval),
        "matched_count": total_matched,
        "deleted_count": deleted_total,
    }


@router.post("/decisions/{decision_id}/approve")
async def approve_ai_decision(
    decision_id: int,
    entry_type: Optional[str] = Query(default=None, description="Opsional override untuk ENTRY: LIMIT atau MARKET"),
    db: Session = Depends(get_db),
):
    """Approve a PENDING_APPROVAL AI decision (SEMI_AUTO mode) and sync to Telegram."""
    live_px: Optional[float] = None
    row_peek = db.get(AIDecisionLog, decision_id)
    if row_peek is not None and row_peek.decision_type == "ENTRY":
        live_px = await fetch_live_symbol_price(db, row_peek.symbol)
    try:
        res = approve_pending_decision(
            db,
            decision_id,
            approver="dashboard",
            entry_type_override=entry_type,
            live_price=live_px,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if res.get("execution_status") == "EXECUTED":
        try:
            await sync_web_decision_to_telegram(db, decision_id, verb="APPROVE", result=res)
        except Exception:
            pass
    return res


@router.post("/decisions/{decision_id}/reject")
async def reject_ai_decision(decision_id: int, db: Session = Depends(get_db)):
    """Reject a PENDING_APPROVAL AI decision (SEMI_AUTO mode) and sync to Telegram."""
    try:
        res = reject_pending_decision(db, decision_id, rejector="dashboard")
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    try:
        await sync_web_decision_to_telegram(db, decision_id, verb="REJECT", result=res)
    except Exception:
        pass
    return res


@router.post("/close-all")
def trigger_emergency_close_all(
    reason: str = Query(default="Emergency Close All via Dashboard"),
    db: Session = Depends(get_db),
):
    """Activate Global Kill Switch and close all open paper positions + cancel pending orders."""
    return emergency_close_all_positions(db, reason=reason)


@router.post("/telegram/webhook")
async def handle_telegram_bot_webhook(update: dict, db: Session = Depends(get_db)):
    """Receive Telegram Bot API updates for 2-way remote control & SEMI_AUTO inline approvals."""
    rt_cfg = resolve_runtime_settings(db)
    allowed_chat = str(rt_cfg.get("telegram_chat_id") or "").strip()
    token = str(rt_cfg.get("telegram_bot_token") or "").strip()
    res = handle_telegram_update(db, update, allowed_chat_id=allowed_chat)
    if res.get("handled") and res.get("reply_text") and token and allowed_chat:
        await send_telegram_message(token, allowed_chat, res["reply_text"])
    return res
