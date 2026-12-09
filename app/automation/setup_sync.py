"""Unified synchronization between AI Automation (Paper / Live) and `trade_setups` (Scanner & Chart).

Ensures Single Source of Truth whenever Automation is active:
- Entry Agent SKIP / Risk REJECTED -> TradeSetup becomes MANUAL_SKIPPED
- Paper/Live PENDING               -> TradeSetup stays OPEN
- Paper/Live OPEN (filled)         -> TradeSetup becomes ENTRY_HIT (with live progress % to TP/SL)
- AI MOVE_SL                       -> TradeSetup.sl_bep_price updated (SL line moves on chart)
- AI PARTIAL_CLOSE                 -> TradeSetup records tp50/partial history
- Paper/Live CANCELED              -> TradeSetup becomes MANUAL_SKIPPED
- Paper/Live CLOSED                -> TradeSetup becomes HIT_TP / HIT_SL / BEP / CLOSED_MANUAL_TP / CLOSED_MANUAL_CL
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..core.tracker import compute_pnl_pct, ensure_created_history
from ..models import PaperPosition, TradeSetup, utcnow

log = logging.getLogger(__name__)

FINAL_SETUP_STATUSES = {
    "HIT_TP",
    "HIT_SL",
    "BEP",
    "EXPIRED",
    "SKIPPED",
    "CANCELED",
    "MANUAL_SKIPPED",
    "CLOSED_MANUAL_TP",
    "CLOSED_MANUAL_CL",
}


def _append_history(
    setup: TradeSetup,
    *,
    event: str,
    status: str,
    price: Optional[float],
    note: str,
    now: datetime,
    extra: Optional[dict[str, Any]] = None,
) -> None:
    hist = ensure_created_history(setup)
    item: dict[str, Any] = {
        "at": now.isoformat(),
        "event": event,
        "status": status,
        "price": round(float(price), 8) if price is not None else None,
        "stop_loss": float(setup.stop_loss),
        "take_profit": float(setup.take_profit),
        "note": note,
    }
    if extra:
        item.update(extra)
    hist.append(item)
    setup.status_history = hist


def sync_setup_skipped_by_ai(
    db: Session,
    setup_id: Optional[int],
    *,
    reason: str,
    event: str = "AI_SKIPPED",
    now: Optional[datetime] = None,
) -> Optional[TradeSetup]:
    """Mark a scanner TradeSetup as MANUAL_SKIPPED when Entry Agent skips or Risk Engine rejects it."""
    if not setup_id:
        return None
    setup = db.get(TradeSetup, setup_id)
    if setup is None or setup.status in FINAL_SETUP_STATUSES:
        return setup

    ref_now = now or utcnow()
    setup.status = "MANUAL_SKIPPED"
    setup.resolved_at = ref_now
    setup.unrealized_pnl_pct = None
    setup.updated_at = ref_now
    _append_history(
        setup,
        event=event,
        status="MANUAL_SKIPPED",
        price=float(setup.entry_price),
        note=f"[AI Automation] {reason}"[:400],
        now=ref_now,
    )
    db.add(setup)
    return setup


def _map_paper_close_to_setup_status(pos: PaperPosition) -> str:
    reason = str(pos.close_reason or "").strip().upper()
    if reason in ("HIT_TP", "TRAILING_TP"):
        return "HIT_TP"
    if reason == "HIT_SL":
        return "HIT_SL"
    if reason == "BEP":
        return "BEP"
    pnl = float(pos.realized_pnl_usdt or 0.0)
    if pnl > 0.01:
        return "CLOSED_MANUAL_TP"
    if pnl < -0.01:
        return "CLOSED_MANUAL_CL"
    return "BEP"


def sync_setup_from_paper_position(
    db: Session,
    pos: PaperPosition,
    *,
    event_note: Optional[str] = None,
    sl_moved: bool = False,
    partial_closed: bool = False,
    tp_updated: bool = False,
    now: Optional[datetime] = None,
) -> Optional[TradeSetup]:
    """Synchronize a linked scanner `TradeSetup` to reflect the current `PaperPosition` lifecycle."""
    if not pos.setup_id:
        return None
    setup = db.get(TradeSetup, pos.setup_id)
    if setup is None:
        return None

    ref_now = now or utcnow()
    p_status = str(pos.status or "").upper()
    entry_px = float(pos.avg_entry_price or pos.requested_entry_price or setup.entry_price)
    mark_px = float(pos.last_mark_price) if pos.last_mark_price is not None else None
    sl_px = float(pos.stop_loss or setup.stop_loss)
    tp_px = float(pos.take_profit or setup.take_profit)

    if p_status == "PENDING":
        if setup.status not in FINAL_SETUP_STATUSES:
            setup.status = "OPEN"
            setup.updated_at = ref_now
            if event_note:
                _append_history(
                    setup,
                    event="AI_PAPER_PENDING",
                    status="OPEN",
                    price=entry_px,
                    note=f"[AI Paper] {event_note}"[:400],
                    now=ref_now,
                )
        db.add(setup)
        return setup

    if p_status in ("OPEN", "PARTIAL"):
        was_not_entered = setup.status in ("OPEN", "EXTENDED")
        if tp_updated:
            setup.status = "EXTENDED"
        elif setup.status != "EXTENDED":
            setup.status = "ENTRY_HIT"
        setup.entry_hit_at = setup.entry_hit_at or pos.opened_at or ref_now
        setup.resolved_at = None
        setup.resolved_price = None

        if mark_px is not None and mark_px > 0:
            pnl_pct = compute_pnl_pct(
                decision=setup.decision,
                entry=entry_px,
                tp=float(setup.take_profit),
                sl=sl_px,
                price=mark_px,
            )
            if pnl_pct is not None:
                setup.unrealized_pnl_pct = Decimal(f"{pnl_pct:.4f}")

        if tp_updated:
            is_removed = float(pos.take_profit or 0.0) <= 0.0
            _append_history(
                setup,
                event="AI_REMOVE_TP" if is_removed else "AI_EXTEND_TP",
                status=setup.status,
                price=mark_px or entry_px,
                note=f"[AI Position Manager] {event_note or ('TP dilepas — Open Trailing Runner' if is_removed else f'TP diperpanjang ke {tp_px:g}')}"[:400],
                now=ref_now,
                extra={"new_take_profit": 0.0 if is_removed else round(tp_px, 8)},
            )
        elif sl_moved:
            setup.sl_bep_price = Decimal(f"{sl_px:.8f}")
            setup.sl_bep_at = ref_now
            _append_history(
                setup,
                event="AI_MOVE_SL",
                status=setup.status,
                price=sl_px,
                note=f"[AI Position Manager] {event_note or f'SL digeser ke {sl_px:g}'}"[:400],
                now=ref_now,
                extra={"sl_bep_price": round(sl_px, 8)},
            )
        elif partial_closed:
            init_q = float(pos.initial_qty or 0.0)
            rem_q = float(pos.remaining_qty or 0.0)
            closed_pct = round(max(0.0, min(100.0, (1.0 - (rem_q / init_q)) * 100.0)), 1) if init_q > 0 else 50.0
            setup.tp50_hit_at = ref_now
            setup.tp50_hit_price = Decimal(f"{(mark_px or entry_px):.8f}")
            _append_history(
                setup,
                event="AI_PARTIAL_CLOSE",
                status=setup.status,
                price=mark_px or entry_px,
                note=f"[AI Position Manager] {event_note or f'Partial close dieksekusi (total {closed_pct:g}%)'}"[:400],
                now=ref_now,
                extra={"closed_pct": closed_pct},
            )
        elif was_not_entered:
            _append_history(
                setup,
                event="ENTRY_HIT",
                status="ENTRY_HIT",
                price=entry_px,
                note=f"[AI Paper] {event_note or f'Order terisi @ {entry_px:g}'}"[:400],
                now=ref_now,
            )

        setup.updated_at = ref_now
        db.add(setup)
        return setup

    if p_status == "CANCELED":
        if setup.status != "MANUAL_SKIPPED":
            setup.status = "MANUAL_SKIPPED"
            setup.resolved_at = pos.closed_at or ref_now
            setup.unrealized_pnl_pct = None
            setup.updated_at = ref_now
            reason_lbl = pos.close_reason or "AI_CANCEL"
            _append_history(
                setup,
                event="AI_CANCEL_ORDER",
                status="MANUAL_SKIPPED",
                price=mark_px or entry_px,
                note=f"[AI Automation] Order LIMIT dibatalkan ({reason_lbl}){f': {event_note}' if event_note else ''}"[:400],
                now=ref_now,
            )
            db.add(setup)
        return setup

    if p_status == "CLOSED":
        target_status = _map_paper_close_to_setup_status(pos)
        close_px = float(pos.avg_close_price or mark_px or entry_px)
        pnl_usdt = float(pos.realized_pnl_usdt or 0.0)
        if setup.status != target_status or setup.resolved_at is None:
            setup.status = target_status
            setup.resolved_price = Decimal(f"{close_px:.8f}")
            setup.resolved_at = pos.closed_at or ref_now
            setup.unrealized_pnl_pct = None
            setup.updated_at = ref_now
            _append_history(
                setup,
                event=target_status,
                status=target_status,
                price=close_px,
                note=(
                    f"[AI Paper] Ditutup ({pos.close_reason or target_status}) @ {close_px:g} | "
                    f"rPnL: {pnl_usdt:+.2f} USDT{f' — {event_note}' if event_note else ''}"
                )[:400],
                now=ref_now,
            )
            db.add(setup)
        return setup

    return setup
