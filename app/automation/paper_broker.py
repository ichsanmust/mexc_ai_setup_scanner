"""Virtual Paper / Shadow Trading broker simulating MEXC Futures fills, fees, slippage, SL/TP, and equity."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..core.order_sizing import effective_paper_leverage
from ..models import AutomationConfig, PaperOrder, PaperPosition, utcnow
from .setup_sync import sync_setup_from_paper_position

ACTIVE_PAPER_STATUSES = ("OPEN", "PARTIAL")


def _d8(val: float) -> Decimal:
    return Decimal(f"{float(val):.8f}")


def _apply_slippage(price: float, direction: str, is_open: bool, slippage_pct: float) -> float:
    """Apply adverse slippage for market executions (buy higher, sell lower)."""
    if slippage_pct <= 0 or price <= 0:
        return price
    factor = slippage_pct / 100.0
    is_buy = (direction == "LONG" and is_open) or (direction == "SHORT" and not is_open)
    return price * (1.0 + factor) if is_buy else price * (1.0 - factor)


def _compute_raw_pnl(direction: str, entry_price: float, exit_price: float, qty: float) -> float:
    if direction == "LONG":
        return (exit_price - entry_price) * qty
    return (entry_price - exit_price) * qty


def _is_bep_stop(direction: str, entry_price: float, stop_loss: float) -> bool:
    if entry_price <= 0:
        return False
    if direction == "LONG":
        return stop_loss >= entry_price * 0.999
    return stop_loss <= entry_price * 1.001


def _is_profit_lock_stop(direction: str, entry_price: float, stop_loss: float) -> bool:
    if entry_price <= 0:
        return False
    if direction == "LONG":
        return stop_loss >= entry_price * 1.003
    return stop_loss <= entry_price * 0.997


class PaperBroker:
    """Deterministic virtual exchange engine for Shadow / Paper Trading mode."""

    @staticmethod
    def open_position(
        db: Session,
        config: AutomationConfig,
        *,
        symbol: str,
        direction: str,
        entry_type: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        risk_usdt: float,
        leverage: Optional[int] = None,
        current_price: Optional[float] = None,
        setup_id: Optional[int] = None,
        idempotency_key: Optional[str] = None,
        notes: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> tuple[PaperPosition, bool]:
        """Create a new virtual position (immediate MARKET fill or PENDING LIMIT order).

        Returns `(position, created)` where `created=False` indicates idempotent deduplication.
        """
        if idempotency_key:
            existing = (
                db.query(PaperPosition)
                .filter(PaperPosition.idempotency_key == idempotency_key)
                .first()
            )
            if existing is not None:
                return existing, False

        ref_now = now or utcnow()
        sym = str(symbol or "").strip().upper()
        dir_u = str(direction or "").strip().upper()
        etype = str(entry_type or "LIMIT").strip().upper()
        if etype not in ("LIMIT", "MARKET"):
            etype = "LIMIT"

        stop_dist = abs(float(entry_price) - float(stop_loss))
        if stop_dist <= 0 or entry_price <= 0 or risk_usdt <= 0:
            raise ValueError("Parameter entry_price, stop_loss, dan risk_usdt tidak valid untuk PaperBroker.")

        # Liquidation-safe clamp (same rule planned for live): at 50x, 35/61 paper trades of 7-11 Des 2026 would have
        # been liquidated on MEXC before reaching SL.
        eff_lev = effective_paper_leverage(
            leverage or config.paper_default_leverage, sym, float(entry_price), float(stop_loss)
        )
        qty = float(risk_usdt) / stop_dist
        notional = qty * float(entry_price)
        margin_usdt = notional / eff_lev

        taker_fee_pct = float(config.paper_taker_fee_pct or 0.02)
        slippage_pct = float(config.paper_slippage_pct or 0.03)

        # Determine immediate fill: MARKET always fills now; LIMIT fills immediately if price already crossed
        immediate_fill = etype == "MARKET"
        if not immediate_fill and current_price is not None and current_price > 0:
            if (dir_u == "LONG" and current_price <= entry_price) or (
                dir_u == "SHORT" and current_price >= entry_price
            ):
                immediate_fill = True

        side = "OPEN_LONG" if dir_u == "LONG" else "OPEN_SHORT"

        if immediate_fill:
            ref_px = float(current_price) if (etype == "MARKET" and current_price and current_price > 0) else float(entry_price)
            applied_slip = slippage_pct if etype == "MARKET" else 0.0
            fill_px = _apply_slippage(ref_px, dir_u, is_open=True, slippage_pct=applied_slip)
            fee_pct = taker_fee_pct if etype == "MARKET" else float(config.paper_maker_fee_pct or 0.0)
            entry_fee = (qty * fill_px) * (fee_pct / 100.0)

            pos = PaperPosition(
                setup_id=setup_id,
                idempotency_key=idempotency_key,
                symbol=sym,
                direction=dir_u,
                entry_type=etype,
                leverage=eff_lev,
                initial_qty=_d8(qty),
                remaining_qty=_d8(qty),
                margin_usdt=_d8(margin_usdt),
                risk_usdt=_d8(risk_usdt),
                requested_entry_price=_d8(entry_price),
                avg_entry_price=_d8(fill_px),
                stop_loss=_d8(stop_loss),
                initial_stop_loss=_d8(stop_loss),
                take_profit=_d8(take_profit),
                last_mark_price=_d8(fill_px),
                unrealized_pnl_usdt=_d8(0.0),
                realized_pnl_usdt=_d8(-entry_fee),
                total_fee_usdt=_d8(entry_fee),
                status="OPEN",
                opened_at=ref_now,
                notes=notes,
                created_at=ref_now,
                updated_at=ref_now,
            )
            db.add(pos)
            db.flush()

            db.add(
                PaperOrder(
                    position_id=pos.id,
                    setup_id=setup_id,
                    idempotency_key=f"{idempotency_key}:open" if idempotency_key else None,
                    symbol=sym,
                    action="OPEN_ORDER",
                    order_type=etype,
                    side=side,
                    qty=_d8(qty),
                    requested_price=_d8(entry_price),
                    fill_price=_d8(fill_px),
                    slippage_pct=Decimal(f"{applied_slip:.5f}"),
                    fee_usdt=_d8(entry_fee),
                    realized_pnl_usdt=_d8(-entry_fee),
                    status="FILLED",
                    notes=notes,
                    created_at=ref_now,
                )
            )
        else:
            pos = PaperPosition(
                setup_id=setup_id,
                idempotency_key=idempotency_key,
                symbol=sym,
                direction=dir_u,
                entry_type="LIMIT",
                leverage=eff_lev,
                initial_qty=_d8(qty),
                remaining_qty=_d8(qty),
                margin_usdt=_d8(margin_usdt),
                risk_usdt=_d8(risk_usdt),
                requested_entry_price=_d8(entry_price),
                avg_entry_price=None,
                stop_loss=_d8(stop_loss),
                initial_stop_loss=_d8(stop_loss),
                take_profit=_d8(take_profit),
                last_mark_price=_d8(current_price) if (current_price and current_price > 0) else None,
                unrealized_pnl_usdt=_d8(0.0),
                realized_pnl_usdt=_d8(0.0),
                total_fee_usdt=_d8(0.0),
                status="PENDING",
                opened_at=None,
                notes=notes,
                created_at=ref_now,
                updated_at=ref_now,
            )
            db.add(pos)
            db.flush()

            db.add(
                PaperOrder(
                    position_id=pos.id,
                    setup_id=setup_id,
                    idempotency_key=f"{idempotency_key}:open" if idempotency_key else None,
                    symbol=sym,
                    action="OPEN_ORDER",
                    order_type="LIMIT",
                    side=side,
                    qty=_d8(qty),
                    requested_price=_d8(entry_price),
                    fill_price=None,
                    slippage_pct=Decimal("0"),
                    fee_usdt=_d8(0.0),
                    realized_pnl_usdt=_d8(0.0),
                    status="PENDING",
                    notes=notes,
                    created_at=ref_now,
                )
            )

        sync_setup_from_paper_position(db, pos, event_note=notes, now=ref_now)
        db.commit()
        db.refresh(pos)
        return pos, True

    @staticmethod
    def partial_close(
        db: Session,
        config: AutomationConfig,
        position_id: int,
        pct: float,
        mark_price: float,
        *,
        idempotency_key: Optional[str] = None,
        notes: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> PaperPosition:
        """Close `pct%` of an open paper position at `mark_price` with taker fee & slippage."""
        pos = db.get(PaperPosition, position_id)
        if pos is None:
            raise ValueError(f"PaperPosition #{position_id} tidak ditemukan")
        if pos.status not in ACTIVE_PAPER_STATUSES:
            raise ValueError(f"PaperPosition #{position_id} tidak aktif (status={pos.status})")
        if pct <= 0 or pct >= 100:
            raise ValueError("Persentase partial close harus di antara 0 dan 100")

        if idempotency_key:
            dup = db.query(PaperOrder).filter(PaperOrder.idempotency_key == idempotency_key).first()
            if dup is not None:
                return pos

        ref_now = now or utcnow()
        rem_qty = float(pos.remaining_qty)
        close_qty = rem_qty * (float(pct) / 100.0)
        new_rem_qty = max(0.0, rem_qty - close_qty)

        slippage_pct = float(config.paper_slippage_pct or 0.03)
        taker_fee_pct = float(config.paper_taker_fee_pct or 0.02)
        fill_px = _apply_slippage(float(mark_price), pos.direction, is_open=False, slippage_pct=slippage_pct)
        fee = (close_qty * fill_px) * (taker_fee_pct / 100.0)
        entry_px = float(pos.avg_entry_price or pos.requested_entry_price)
        gross_pnl = _compute_raw_pnl(pos.direction, entry_px, fill_px, close_qty)
        net_pnl = gross_pnl - fee

        ratio_left = (new_rem_qty / rem_qty) if rem_qty > 0 else 0.0
        pos.remaining_qty = _d8(new_rem_qty)
        pos.margin_usdt = _d8(float(pos.margin_usdt) * ratio_left)
        pos.realized_pnl_usdt = _d8(float(pos.realized_pnl_usdt) + net_pnl)
        pos.total_fee_usdt = _d8(float(pos.total_fee_usdt) + fee)
        pos.last_mark_price = _d8(mark_price)
        pos.unrealized_pnl_usdt = _d8(_compute_raw_pnl(pos.direction, entry_px, float(mark_price), new_rem_qty))
        pos.status = "PARTIAL"
        pos.last_action_at = ref_now
        pos.updated_at = ref_now

        side = "CLOSE_LONG" if pos.direction == "LONG" else "CLOSE_SHORT"
        db.add(
            PaperOrder(
                position_id=pos.id,
                setup_id=pos.setup_id,
                idempotency_key=idempotency_key,
                symbol=pos.symbol,
                action="PARTIAL_CLOSE",
                order_type="MARKET",
                side=side,
                qty=_d8(close_qty),
                requested_price=_d8(mark_price),
                fill_price=_d8(fill_px),
                slippage_pct=Decimal(f"{slippage_pct:.5f}"),
                fee_usdt=_d8(fee),
                realized_pnl_usdt=_d8(net_pnl),
                status="FILLED",
                notes=notes or f"Partial close {pct:g}%",
                created_at=ref_now,
            )
        )
        sync_setup_from_paper_position(
            db,
            pos,
            event_note=notes or f"Partial close {pct:g}% @ {fill_px:g}",
            partial_closed=True,
            now=ref_now,
        )
        db.commit()
        db.refresh(pos)
        return pos

    @staticmethod
    def move_stop_loss(
        db: Session,
        position_id: int,
        new_stop_loss: float,
        *,
        idempotency_key: Optional[str] = None,
        notes: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> PaperPosition:
        """Update stop_loss of an active paper position and record audit order."""
        pos = db.get(PaperPosition, position_id)
        if pos is None:
            raise ValueError(f"PaperPosition #{position_id} tidak ditemukan")
        if pos.status not in ACTIVE_PAPER_STATUSES:
            raise ValueError(f"PaperPosition #{position_id} tidak aktif (status={pos.status})")

        if idempotency_key:
            dup = db.query(PaperOrder).filter(PaperOrder.idempotency_key == idempotency_key).first()
            if dup is not None:
                return pos

        ref_now = now or utcnow()
        old_sl = float(pos.stop_loss)
        pos.stop_loss = _d8(new_stop_loss)
        pos.last_action_at = ref_now
        pos.updated_at = ref_now

        db.add(
            PaperOrder(
                position_id=pos.id,
                setup_id=pos.setup_id,
                idempotency_key=idempotency_key,
                symbol=pos.symbol,
                action="MOVE_SL",
                order_type="STOP_UPDATE",
                side="UPDATE_SL",
                qty=_d8(0.0),
                requested_price=_d8(new_stop_loss),
                fill_price=_d8(new_stop_loss),
                slippage_pct=Decimal("0"),
                fee_usdt=_d8(0.0),
                realized_pnl_usdt=_d8(0.0),
                status="FILLED",
                notes=notes or f"Move SL {old_sl:g} -> {new_stop_loss:g}",
                created_at=ref_now,
            )
        )
        sync_setup_from_paper_position(
            db,
            pos,
            event_note=notes or f"Move SL {old_sl:g} -> {new_stop_loss:g}",
            sl_moved=True,
            now=ref_now,
        )
        db.commit()
        db.refresh(pos)
        return pos

    @staticmethod
    def update_take_profit(
        db: Session,
        position_id: int,
        new_take_profit: float,
        *,
        idempotency_key: Optional[str] = None,
        notes: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> PaperPosition:
        """Extend Take Profit to a further target, or set 0.0 to remove TP (Open Trailing Runner)."""
        pos = db.get(PaperPosition, position_id)
        if pos is None:
            raise ValueError(f"PaperPosition #{position_id} tidak ditemukan")
        if pos.status not in ACTIVE_PAPER_STATUSES:
            raise ValueError(f"PaperPosition #{position_id} tidak aktif (status={pos.status})")

        if idempotency_key:
            dup = db.query(PaperOrder).filter(PaperOrder.idempotency_key == idempotency_key).first()
            if dup is not None:
                return pos

        ref_now = now or utcnow()
        old_tp = float(pos.take_profit or 0.0)
        target_tp = max(0.0, float(new_take_profit or 0.0))
        is_remove = target_tp <= 0.0
        pos.take_profit = _d8(target_tp)
        pos.last_action_at = ref_now
        pos.updated_at = ref_now

        act_name = "REMOVE_TP" if is_remove else "EXTEND_TP"
        default_note = (
            f"TP dilepas (Open Trailing Runner, sebelumnya {old_tp:g})"
            if is_remove
            else f"TP diperpanjang {old_tp:g} -> {target_tp:g}"
        )
        db.add(
            PaperOrder(
                position_id=pos.id,
                setup_id=pos.setup_id,
                idempotency_key=idempotency_key,
                symbol=pos.symbol,
                action=act_name,
                order_type="TP_UPDATE",
                side="UPDATE_TP",
                qty=_d8(0.0),
                requested_price=_d8(target_tp),
                fill_price=_d8(target_tp),
                slippage_pct=Decimal("0"),
                fee_usdt=_d8(0.0),
                realized_pnl_usdt=_d8(0.0),
                status="FILLED",
                notes=notes or default_note,
                created_at=ref_now,
            )
        )
        sync_setup_from_paper_position(
            db,
            pos,
            tp_updated=True,
            event_note=notes or default_note,
            now=ref_now,
        )
        db.commit()
        db.refresh(pos)
        return pos

    @staticmethod
    def close_position(
        db: Session,
        config: AutomationConfig,
        position_id: int,
        mark_price: float,
        *,
        close_reason: str = "AI_CLOSE",
        action_name: str = "CLOSE_NOW",
        use_maker_fee: bool = False,
        idempotency_key: Optional[str] = None,
        notes: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> PaperPosition:
        """Close the remaining quantity of an open paper position."""
        pos = db.get(PaperPosition, position_id)
        if pos is None:
            raise ValueError(f"PaperPosition #{position_id} tidak ditemukan")
        if pos.status not in ACTIVE_PAPER_STATUSES:
            return pos

        if idempotency_key:
            dup = db.query(PaperOrder).filter(PaperOrder.idempotency_key == idempotency_key).first()
            if dup is not None:
                return pos

        ref_now = now or utcnow()
        close_qty = float(pos.remaining_qty)
        slippage_pct = 0.0 if use_maker_fee else float(config.paper_slippage_pct or 0.03)
        fee_pct = float(config.paper_maker_fee_pct or 0.0) if use_maker_fee else float(config.paper_taker_fee_pct or 0.02)

        fill_px = _apply_slippage(float(mark_price), pos.direction, is_open=False, slippage_pct=slippage_pct)
        fee = (close_qty * fill_px) * (fee_pct / 100.0)
        entry_px = float(pos.avg_entry_price or pos.requested_entry_price)
        gross_pnl = _compute_raw_pnl(pos.direction, entry_px, fill_px, close_qty)
        net_pnl = gross_pnl - fee

        pos.remaining_qty = _d8(0.0)
        pos.margin_usdt = _d8(0.0)
        pos.realized_pnl_usdt = _d8(float(pos.realized_pnl_usdt) + net_pnl)
        pos.total_fee_usdt = _d8(float(pos.total_fee_usdt) + fee)
        pos.unrealized_pnl_usdt = _d8(0.0)
        pos.last_mark_price = _d8(mark_price)
        pos.avg_close_price = _d8(fill_px)
        pos.close_reason = close_reason
        pos.status = "CLOSED"
        pos.closed_at = ref_now
        pos.last_action_at = ref_now
        pos.updated_at = ref_now

        side = "CLOSE_LONG" if pos.direction == "LONG" else "CLOSE_SHORT"
        db.add(
            PaperOrder(
                position_id=pos.id,
                setup_id=pos.setup_id,
                idempotency_key=idempotency_key,
                symbol=pos.symbol,
                action=action_name,
                order_type="LIMIT" if use_maker_fee else "MARKET",
                side=side,
                qty=_d8(close_qty),
                requested_price=_d8(mark_price),
                fill_price=_d8(fill_px),
                slippage_pct=Decimal(f"{slippage_pct:.5f}"),
                fee_usdt=_d8(fee),
                realized_pnl_usdt=_d8(net_pnl),
                status="FILLED",
                notes=notes or f"Closed ({close_reason})",
                created_at=ref_now,
            )
        )
        sync_setup_from_paper_position(
            db,
            pos,
            event_note=notes or f"Closed ({close_reason})",
            now=ref_now,
        )
        db.commit()
        db.refresh(pos)
        return pos

    @staticmethod
    def cancel_pending_position(
        db: Session,
        position_id: int,
        *,
        reason: str = "CANCELED",
        notes: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> PaperPosition:
        """Cancel a PENDING limit paper order."""
        pos = db.get(PaperPosition, position_id)
        if pos is None:
            raise ValueError(f"PaperPosition #{position_id} tidak ditemukan")
        if pos.status != "PENDING":
            return pos
        ref_now = now or utcnow()
        pos.status = "CANCELED"
        pos.close_reason = reason
        pos.closed_at = ref_now
        pos.updated_at = ref_now
        for order in pos.orders:
            if order.status == "PENDING":
                order.status = "CANCELED"
        event_note = f"Canceled ({reason}): {notes}" if notes else f"Canceled ({reason})"
        sync_setup_from_paper_position(db, pos, event_note=event_note[:400], now=ref_now)
        db.commit()
        db.refresh(pos)
        return pos

    @staticmethod
    def evaluate_price_tick(
        db: Session,
        config: AutomationConfig,
        symbol: str,
        price: float,
        *,
        high: Optional[float] = None,
        low: Optional[float] = None,
        now: Optional[datetime] = None,
    ) -> dict[str, int]:
        """Evaluate all PENDING / OPEN / PARTIAL paper positions for `symbol` against live price/candle."""
        sym = str(symbol or "").strip().upper()
        if not sym or price <= 0:
            return {"filled": 0, "hit_tp": 0, "hit_sl": 0, "hit_bep": 0, "updated": 0}

        ref_now = now or utcnow()
        hi = float(high) if (high is not None and high > 0) else float(price)
        lo = float(low) if (low is not None and low > 0) else float(price)
        stats = {"filled": 0, "hit_tp": 0, "hit_sl": 0, "hit_bep": 0, "updated": 0}

        positions = (
            db.query(PaperPosition)
            .filter(
                PaperPosition.symbol == sym,
                PaperPosition.status.in_(("PENDING", "OPEN", "PARTIAL")),
            )
            .all()
        )
        maker_fee_pct = float(config.paper_maker_fee_pct or 0.0)

        for pos in positions:
            if pos.status == "PENDING":
                req_entry = float(pos.requested_entry_price)
                triggered = (pos.direction == "LONG" and lo <= req_entry) or (
                    pos.direction == "SHORT" and hi >= req_entry
                )
                if triggered:
                    qty = float(pos.initial_qty)
                    entry_fee = (qty * req_entry) * (maker_fee_pct / 100.0)
                    pos.avg_entry_price = _d8(req_entry)
                    pos.last_mark_price = _d8(price)
                    pos.total_fee_usdt = _d8(entry_fee)
                    pos.realized_pnl_usdt = _d8(-entry_fee)
                    pos.unrealized_pnl_usdt = _d8(_compute_raw_pnl(pos.direction, req_entry, float(price), qty))
                    pos.status = "OPEN"
                    pos.opened_at = ref_now
                    pos.updated_at = ref_now
                    for order in pos.orders:
                        if order.status == "PENDING":
                            order.status = "FILLED"
                            order.fill_price = _d8(req_entry)
                            order.fee_usdt = _d8(entry_fee)
                            order.realized_pnl_usdt = _d8(-entry_fee)
                    sync_setup_from_paper_position(db, pos, event_note=f"Limit terisi @ {req_entry:g}", now=ref_now)
                    db.commit()
                    stats["filled"] += 1
                else:
                    pos.last_mark_price = _d8(price)
                    pos.updated_at = ref_now
                    db.commit()
                continue

            # Active OPEN / PARTIAL position
            sl = float(pos.stop_loss)
            tp = float(pos.take_profit or 0.0)
            entry_px = float(pos.avg_entry_price or pos.requested_entry_price)

            sl_hit = (pos.direction == "LONG" and lo <= sl) or (pos.direction == "SHORT" and hi >= sl)
            tp_hit = tp > 0 and ((pos.direction == "LONG" and hi >= tp) or (pos.direction == "SHORT" and lo <= tp))

            # Conservative ordering: SL evaluated before TP if both touched in same candle
            if sl_hit:
                if _is_profit_lock_stop(pos.direction, entry_px, sl):
                    reason = "TRAILING_TP"
                    stat_key = "hit_tp"
                elif _is_bep_stop(pos.direction, entry_px, sl):
                    reason = "BEP"
                    stat_key = "hit_bep"
                else:
                    reason = "HIT_SL"
                    stat_key = "hit_sl"
                PaperBroker.close_position(
                    db,
                    config,
                    pos.id,
                    sl,
                    close_reason=reason,
                    action_name="SL_TRIGGER",
                    use_maker_fee=False,
                    notes=f"Paper {reason} triggered @ {sl:g}",
                    now=ref_now,
                )
                stats[stat_key] += 1
            elif tp_hit:
                PaperBroker.close_position(
                    db,
                    config,
                    pos.id,
                    tp,
                    close_reason="HIT_TP",
                    action_name="TP_TRIGGER",
                    use_maker_fee=True,
                    notes=f"Paper HIT_TP triggered @ {tp:g}",
                    now=ref_now,
                )
                stats["hit_tp"] += 1
            else:
                rem_qty = float(pos.remaining_qty)
                pos.last_mark_price = _d8(price)
                pos.unrealized_pnl_usdt = _d8(_compute_raw_pnl(pos.direction, entry_px, float(price), rem_qty))
                pos.updated_at = ref_now
                sync_setup_from_paper_position(db, pos, now=ref_now)
                db.commit()
                stats["updated"] += 1

        return stats

    @staticmethod
    def compute_account_summary(db: Session, config: AutomationConfig) -> dict[str, Any]:
        """Compute virtual equity, winrate, profit factor, max drawdown, and equity curve."""
        initial_balance = float(config.paper_initial_balance_usdt or 1000.0)
        all_positions = db.query(PaperPosition).order_by(PaperPosition.created_at.asc()).all()

        realized_total = 0.0
        unrealized_total = 0.0
        used_margin = 0.0
        frozen_margin = 0.0
        total_fees = 0.0
        open_count = 0
        pending_count = 0
        closed_positions: list[PaperPosition] = []

        for p in all_positions:
            realized_total += float(p.realized_pnl_usdt or 0.0)
            total_fees += float(p.total_fee_usdt or 0.0)
            if p.status in ACTIVE_PAPER_STATUSES:
                open_count += 1
                unrealized_total += float(p.unrealized_pnl_usdt or 0.0)
                used_margin += float(p.margin_usdt or 0.0)
            elif p.status == "PENDING":
                pending_count += 1
                frozen_margin += float(p.margin_usdt or 0.0)
            elif p.status == "CLOSED":
                closed_positions.append(p)

        equity = initial_balance + realized_total + unrealized_total
        available = max(0.0, equity - used_margin - frozen_margin)

        wins = 0
        losses = 0
        bep_count = 0
        gross_profit = 0.0
        gross_loss = 0.0

        closed_sorted = sorted(closed_positions, key=lambda x: x.closed_at or x.updated_at or x.created_at)
        running_equity = initial_balance
        peak_equity = initial_balance
        max_dd_pct = 0.0
        equity_curve: list[dict[str, Any]] = []

        for p in closed_sorted:
            pnl = float(p.realized_pnl_usdt or 0.0)
            if p.close_reason == "BEP" or abs(pnl) <= 0.01:
                bep_count += 1
            elif pnl > 0:
                wins += 1
                gross_profit += pnl
            else:
                losses += 1
                gross_loss += abs(pnl)

            running_equity += pnl
            if running_equity > peak_equity:
                peak_equity = running_equity
            if peak_equity > 0:
                dd = ((peak_equity - running_equity) / peak_equity) * 100.0
                if dd > max_dd_pct:
                    max_dd_pct = dd
            equity_curve.append(
                {
                    "ts": (p.closed_at or p.updated_at or p.created_at).isoformat(),
                    "symbol": p.symbol,
                    "pnl_usdt": round(pnl, 4),
                    "equity_usdt": round(running_equity, 4),
                }
            )

        decided = wins + losses
        winrate_pct = round((wins / decided) * 100.0, 2) if decided > 0 else 0.0
        profit_factor = (
            round(gross_profit / gross_loss, 3)
            if gross_loss > 0
            else (round(gross_profit, 3) if gross_profit > 0 else 0.0)
        )
        return_pct = round(((equity - initial_balance) / initial_balance) * 100.0, 2) if initial_balance > 0 else 0.0

        return {
            "initial_balance_usdt": round(initial_balance, 2),
            "equity_usdt": round(equity, 4),
            "available_balance_usdt": round(available, 4),
            "used_margin_usdt": round(used_margin, 4),
            "frozen_margin_usdt": round(frozen_margin, 4),
            "realized_pnl_usdt": round(realized_total, 4),
            "unrealized_pnl_usdt": round(unrealized_total, 4),
            "total_fee_usdt": round(total_fees, 4),
            "return_pct": return_pct,
            "open_positions_count": open_count,
            "pending_orders_count": pending_count,
            "closed_trades_count": len(closed_positions),
            "wins": wins,
            "losses": losses,
            "bep_count": bep_count,
            "winrate_pct": winrate_pct,
            "profit_factor": profit_factor,
            "max_drawdown_pct": round(max_dd_pct, 2),
            "equity_curve": equity_curve[-100:],
        }

    @staticmethod
    def reset_account(db: Session) -> dict[str, int]:
        """Clear all PaperOrder and PaperPosition rows for a clean virtual account reset."""
        orders_deleted = db.query(PaperOrder).delete()
        positions_deleted = db.query(PaperPosition).delete()
        db.commit()
        return {"orders_deleted": orders_deleted, "positions_deleted": positions_deleted}
