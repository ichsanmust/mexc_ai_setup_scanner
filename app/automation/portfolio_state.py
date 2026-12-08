"""Real-time portfolio state snapshot builder for Hard Risk Engine and AI Agents."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import AutomationConfig, OrderExecution, PaperPosition, RiskCircuitEvent, TradeSetup, utcnow

OPEN_ORDER_STATUSES = ("FILLED", "PARTIAL")
LOSS_CLOSE_REASONS = {"HIT_SL", "CLOSED_MANUAL_CL", "LIQUIDATED", "SL"}


@dataclass
class OpenPositionSnapshot:
    """Normalized open position representation (MEXC live or future Paper position)."""

    position_id: str
    setup_id: Optional[int]
    symbol: str
    direction: str  # LONG | SHORT
    entry_price: float
    stop_loss: float
    take_profit: float
    margin_usdt: float
    risk_usdt: float
    unrealized_pnl_usdt: float
    realized_pnl_usdt: float
    remaining_pct: float
    opened_at: Optional[datetime]
    source: str = "MEXC"  # MEXC | PAPER

    def to_dict(self) -> dict[str, Any]:
        return {
            "position_id": self.position_id,
            "setup_id": self.setup_id,
            "symbol": self.symbol,
            "direction": self.direction,
            "entry_price": self.entry_price,
            "stop_loss": self.stop_loss,
            "take_profit": self.take_profit,
            "margin_usdt": self.margin_usdt,
            "risk_usdt": self.risk_usdt,
            "unrealized_pnl_usdt": self.unrealized_pnl_usdt,
            "realized_pnl_usdt": self.realized_pnl_usdt,
            "remaining_pct": self.remaining_pct,
            "opened_at": self.opened_at.isoformat() if self.opened_at else None,
            "source": self.source,
        }


@dataclass
class PortfolioStateSnapshot:
    """Point-in-time portfolio & risk state consumed by HardRiskEngine and AI Agents."""

    captured_at: datetime
    mode: str
    equity_usdt: float = 0.0
    available_balance_usdt: float = 0.0
    used_margin_usdt: float = 0.0
    open_positions: list[OpenPositionSnapshot] = field(default_factory=list)
    pending_limit_count: int = 0
    pending_symbols: set[str] = field(default_factory=set)
    daily_realized_pnl_usdt: float = 0.0
    daily_unrealized_pnl_usdt: float = 0.0
    daily_total_pnl_usdt: float = 0.0
    daily_pnl_pct: float = 0.0
    consecutive_losses: int = 0
    recent_sl_by_symbol: dict[str, datetime] = field(default_factory=dict)
    active_circuit_events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def open_positions_count(self) -> int:
        return len(self.open_positions)

    @property
    def long_count(self) -> int:
        return sum(1 for p in self.open_positions if p.direction == "LONG")

    @property
    def short_count(self) -> int:
        return sum(1 for p in self.open_positions if p.direction == "SHORT")

    @property
    def open_symbols(self) -> set[str]:
        return {p.symbol.upper() for p in self.open_positions}

    @property
    def active_symbols(self) -> set[str]:
        return self.open_symbols | {s.upper() for s in self.pending_symbols}

    def to_dict(self) -> dict[str, Any]:
        return {
            "captured_at": self.captured_at.isoformat(),
            "mode": self.mode,
            "equity_usdt": round(self.equity_usdt, 4),
            "available_balance_usdt": round(self.available_balance_usdt, 4),
            "used_margin_usdt": round(self.used_margin_usdt, 4),
            "open_positions_count": self.open_positions_count,
            "long_count": self.long_count,
            "short_count": self.short_count,
            "pending_limit_count": self.pending_limit_count,
            "open_positions": [p.to_dict() for p in self.open_positions],
            "daily_realized_pnl_usdt": round(self.daily_realized_pnl_usdt, 4),
            "daily_unrealized_pnl_usdt": round(self.daily_unrealized_pnl_usdt, 4),
            "daily_total_pnl_usdt": round(self.daily_total_pnl_usdt, 4),
            "daily_pnl_pct": round(self.daily_pnl_pct, 4),
            "consecutive_losses": self.consecutive_losses,
            "active_circuit_events": self.active_circuit_events,
        }


def _side_to_direction(side: str) -> str:
    s = str(side or "").upper()
    return "SHORT" if "SHORT" in s else "LONG"


def _is_order_loss(order: OrderExecution) -> bool:
    if order.realized_pnl_usdt is not None:
        try:
            pnl = float(order.realized_pnl_usdt)
            if pnl < 0:
                return True
            if pnl > 0:
                return False
        except (TypeError, ValueError):
            pass
    reason = str(order.close_reason or "").strip().upper()
    return reason in LOSS_CLOSE_REASONS


def _is_paper_loss(pos: PaperPosition) -> bool:
    if pos.realized_pnl_usdt is not None:
        pnl = float(pos.realized_pnl_usdt)
        if pnl < 0:
            return True
        if pnl > 0:
            return False
    return str(pos.close_reason or "").strip().upper() in LOSS_CLOSE_REASONS


def _build_paper_portfolio_state(
    db: Session,
    *,
    ref_now: datetime,
    utc_day_start: datetime,
    recent_sl_lookback_hours: int,
    active_circuit_events: list[dict[str, Any]],
    mode: str = "PAPER",
) -> PortfolioStateSnapshot:
    cfg = db.query(AutomationConfig).order_by(AutomationConfig.id.asc()).first()
    initial_balance = float(cfg.paper_initial_balance_usdt) if cfg and cfg.paper_initial_balance_usdt else 1000.0

    all_paper = db.query(PaperPosition).order_by(PaperPosition.created_at.asc()).all()
    open_positions: list[OpenPositionSnapshot] = []
    pending_limit_count = 0
    pending_symbols: set[str] = set()
    used_margin = 0.0
    frozen_margin = 0.0
    total_realized = 0.0
    daily_realized = 0.0
    daily_unrealized = 0.0

    for p in all_paper:
        total_realized += float(p.realized_pnl_usdt or 0.0)
        if p.status == "PENDING":
            pending_limit_count += 1
            if p.symbol:
                pending_symbols.add(str(p.symbol).upper())
            frozen_margin += float(p.margin_usdt or 0.0)
        elif p.status in ("OPEN", "PARTIAL"):
            margin = float(p.margin_usdt or 0.0)
            upnl = float(p.unrealized_pnl_usdt or 0.0)
            used_margin += margin
            daily_unrealized += upnl
            init_q = float(p.initial_qty or 0.0)
            rem_q = float(p.remaining_qty or 0.0)
            rem_pct = round((rem_q / init_q) * 100.0, 1) if init_q > 0 else 100.0
            open_positions.append(
                OpenPositionSnapshot(
                    position_id=f"paper:{p.id}",
                    setup_id=p.setup_id,
                    symbol=str(p.symbol or "").upper(),
                    direction=str(p.direction or "LONG").upper(),
                    entry_price=float(p.avg_entry_price or p.requested_entry_price or 0.0),
                    stop_loss=float(p.stop_loss or 0.0),
                    take_profit=float(p.take_profit or 0.0),
                    margin_usdt=margin,
                    risk_usdt=float(p.risk_usdt or 0.0),
                    unrealized_pnl_usdt=upnl,
                    realized_pnl_usdt=float(p.realized_pnl_usdt or 0.0),
                    remaining_pct=rem_pct,
                    opened_at=p.opened_at or p.created_at,
                    source="PAPER",
                )
            )
        elif p.status == "CLOSED" and p.closed_at is not None and p.closed_at >= utc_day_start:
            daily_realized += float(p.realized_pnl_usdt or 0.0)

    equity_usdt = initial_balance + total_realized + daily_unrealized
    available_balance = max(0.0, equity_usdt - used_margin - frozen_margin)
    daily_total_pnl = daily_realized + daily_unrealized
    start_of_day_equity = equity_usdt - daily_total_pnl
    if equity_usdt > 0 and start_of_day_equity > 0:
        daily_pnl_pct = (daily_total_pnl / start_of_day_equity) * 100.0
    elif equity_usdt > 0:
        daily_pnl_pct = (daily_total_pnl / equity_usdt) * 100.0
    else:
        daily_pnl_pct = 0.0

    closed_paper = (
        db.query(PaperPosition)
        .filter(PaperPosition.status == "CLOSED")
        .order_by(PaperPosition.closed_at.desc(), PaperPosition.id.desc())
        .limit(20)
        .all()
    )
    consecutive_losses = 0
    for p in closed_paper:
        if _is_paper_loss(p):
            consecutive_losses += 1
        else:
            break

    sl_cutoff = ref_now - timedelta(hours=max(1, int(recent_sl_lookback_hours)))
    recent_sl_by_symbol: dict[str, datetime] = {}
    for p in closed_paper:
        ts = p.closed_at or p.updated_at
        if ts is None or ts < sl_cutoff or not _is_paper_loss(p):
            continue
        sym = str(p.symbol or "").upper()
        if sym and (sym not in recent_sl_by_symbol or ts > recent_sl_by_symbol[sym]):
            recent_sl_by_symbol[sym] = ts

    return PortfolioStateSnapshot(
        captured_at=ref_now,
        mode=mode,
        equity_usdt=equity_usdt,
        available_balance_usdt=available_balance,
        used_margin_usdt=used_margin,
        open_positions=open_positions,
        pending_limit_count=pending_limit_count,
        pending_symbols=pending_symbols,
        daily_realized_pnl_usdt=daily_realized,
        daily_unrealized_pnl_usdt=daily_unrealized,
        daily_total_pnl_usdt=daily_total_pnl,
        daily_pnl_pct=daily_pnl_pct,
        consecutive_losses=consecutive_losses,
        recent_sl_by_symbol=recent_sl_by_symbol,
        active_circuit_events=active_circuit_events,
    )


def build_portfolio_state(
    db: Session,
    *,
    account_balance: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
    mode: str = "OFF",
    recent_sl_lookback_hours: int = 24,
) -> PortfolioStateSnapshot:
    """Build a unified portfolio & risk state snapshot from MySQL and optional live balance."""
    ref_now = now or utcnow()
    utc_day_start = ref_now.replace(hour=0, minute=0, second=0, microsecond=0)
    eff_mode = str(mode or "OFF").upper()

    # Fetch active unresolved circuit breaker events first (shared by PAPER and LIVE)
    raw_events = (
        db.query(RiskCircuitEvent)
        .filter(RiskCircuitEvent.resolved_at.is_(None))
        .order_by(RiskCircuitEvent.created_at.desc())
        .limit(20)
        .all()
    )
    active_circuit_events: list[dict[str, Any]] = []
    for ev in raw_events:
        if ev.paused_until is not None and ev.paused_until <= ref_now:
            continue
        active_circuit_events.append(
            {
                "id": ev.id,
                "event_type": ev.event_type,
                "trigger_value": float(ev.trigger_value) if ev.trigger_value is not None else None,
                "threshold_value": float(ev.threshold_value) if ev.threshold_value is not None else None,
                "paused_until": ev.paused_until.isoformat() if ev.paused_until else None,
                "notes": ev.notes,
                "created_at": ev.created_at.isoformat() if ev.created_at else None,
            }
        )

    if eff_mode in ("PAPER", "SEMI_AUTO") and account_balance is None:
        return _build_paper_portfolio_state(
            db,
            ref_now=ref_now,
            utc_day_start=utc_day_start,
            recent_sl_lookback_hours=recent_sl_lookback_hours,
            active_circuit_events=active_circuit_events,
            mode=eff_mode,
        )

    # 1. Open positions & pending limits from OrderExecution
    active_orders = (
        db.query(OrderExecution)
        .filter(OrderExecution.status.in_(("FILLED", "PARTIAL", "LIMIT_PENDING")))
        .order_by(OrderExecution.created_at.asc())
        .all()
    )

    open_positions: list[OpenPositionSnapshot] = []
    pending_limit_count = 0
    pending_symbols: set[str] = set()
    used_margin_from_orders = 0.0
    unrealized_from_orders = 0.0

    for order in active_orders:
        st = str(order.status or "").upper()
        if st == "LIMIT_PENDING":
            pending_limit_count += 1
            if order.symbol:
                pending_symbols.add(str(order.symbol).upper())
            continue
        if st not in OPEN_ORDER_STATUSES:
            continue

        margin = float(order.live_margin_usdt or order.margin_usdt or 0.0)
        upnl = float(order.live_unrealized_pnl_usdt or 0.0)
        rpnl = float(order.live_realized_pnl_usdt or 0.0)
        used_margin_from_orders += margin
        unrealized_from_orders += upnl

        open_positions.append(
            OpenPositionSnapshot(
                position_id=f"mexc:{order.id}",
                setup_id=order.setup_id,
                symbol=str(order.symbol or "").upper(),
                direction=_side_to_direction(order.side),
                entry_price=float(order.avg_fill_price or order.entry_price or 0.0),
                stop_loss=float(order.stop_loss or 0.0),
                take_profit=float(order.take_profit or 0.0),
                margin_usdt=margin,
                risk_usdt=float(order.risk_usdt or 0.0),
                unrealized_pnl_usdt=upnl,
                realized_pnl_usdt=rpnl,
                remaining_pct=float(order.remaining_pct if order.remaining_pct is not None else 100.0),
                opened_at=order.filled_at or order.created_at,
                source="MEXC",
            )
        )

    # 2. Daily realized PnL (UTC day)
    closed_today = (
        db.query(OrderExecution)
        .filter(
            OrderExecution.status == "CLOSED",
            OrderExecution.closed_at.is_not(None),
            OrderExecution.closed_at >= utc_day_start,
        )
        .all()
    )
    daily_realized_pnl = sum(float(o.realized_pnl_usdt or 0.0) for o in closed_today)

    # 3. Balance / Equity resolution
    bal = account_balance or {}
    equity_usdt = float(bal.get("equity") or 0.0)
    available_balance_usdt = float(bal.get("available_balance") or 0.0)
    used_margin_usdt = float(bal.get("position_margin") or used_margin_from_orders)
    daily_unrealized_pnl = (
        float(bal["unrealized_pnl"])
        if "unrealized_pnl" in bal and bal["unrealized_pnl"] is not None
        else unrealized_from_orders
    )
    daily_total_pnl = daily_realized_pnl + daily_unrealized_pnl

    # Compute daily PnL % relative to estimated start-of-day equity
    start_of_day_equity = equity_usdt - daily_total_pnl
    if equity_usdt > 0 and start_of_day_equity > 0:
        daily_pnl_pct = (daily_total_pnl / start_of_day_equity) * 100.0
    elif equity_usdt > 0:
        daily_pnl_pct = (daily_total_pnl / equity_usdt) * 100.0
    else:
        daily_pnl_pct = 0.0

    # 4. Consecutive losses (prefer live closed orders; fallback to resolved setups)
    recent_closed_orders = (
        db.query(OrderExecution)
        .filter(OrderExecution.status == "CLOSED")
        .order_by(OrderExecution.closed_at.desc(), OrderExecution.id.desc())
        .limit(20)
        .all()
    )
    consecutive_losses = 0
    if recent_closed_orders:
        for order in recent_closed_orders:
            if _is_order_loss(order):
                consecutive_losses += 1
            else:
                break
    else:
        recent_resolved_setups = (
            db.query(TradeSetup)
            .filter(TradeSetup.status.in_(("HIT_TP", "HIT_SL", "BEP", "CLOSED_MANUAL_TP", "CLOSED_MANUAL_CL")))
            .order_by(TradeSetup.resolved_at.desc(), TradeSetup.id.desc())
            .limit(20)
            .all()
        )
        for setup in recent_resolved_setups:
            if setup.status in ("HIT_SL", "CLOSED_MANUAL_CL"):
                consecutive_losses += 1
            else:
                break

    # 5. Recent SL timestamp per symbol
    sl_cutoff = ref_now - timedelta(hours=max(1, int(recent_sl_lookback_hours)))
    recent_sl_by_symbol: dict[str, datetime] = {}

    for order in recent_closed_orders:
        ts = order.closed_at or order.updated_at
        if ts is None or ts < sl_cutoff or not _is_order_loss(order):
            continue
        sym = str(order.symbol or "").upper()
        if sym and (sym not in recent_sl_by_symbol or ts > recent_sl_by_symbol[sym]):
            recent_sl_by_symbol[sym] = ts

    recent_sl_setups = (
        db.query(TradeSetup)
        .filter(
            TradeSetup.status.in_(("HIT_SL", "CLOSED_MANUAL_CL")),
            TradeSetup.resolved_at.is_not(None),
            TradeSetup.resolved_at >= sl_cutoff,
        )
        .all()
    )
    for setup in recent_sl_setups:
        ts = setup.resolved_at
        if ts is None:
            continue
        sym = str(setup.symbol or "").upper()
        if sym and (sym not in recent_sl_by_symbol or ts > recent_sl_by_symbol[sym]):
            recent_sl_by_symbol[sym] = ts

    return PortfolioStateSnapshot(
        captured_at=ref_now,
        mode=eff_mode,
        equity_usdt=equity_usdt,
        available_balance_usdt=available_balance_usdt,
        used_margin_usdt=used_margin_usdt,
        open_positions=open_positions,
        pending_limit_count=pending_limit_count,
        pending_symbols=pending_symbols,
        daily_realized_pnl_usdt=daily_realized_pnl,
        daily_unrealized_pnl_usdt=daily_unrealized_pnl,
        daily_total_pnl_usdt=daily_total_pnl,
        daily_pnl_pct=daily_pnl_pct,
        consecutive_losses=consecutive_losses,
        recent_sl_by_symbol=recent_sl_by_symbol,
        active_circuit_events=active_circuit_events,
    )
