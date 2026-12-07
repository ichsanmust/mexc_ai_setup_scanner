"""Outcome tracker checking live MEXC prices & candles for OPEN setups."""

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import logging
import time
from typing import Any

from sqlalchemy import desc
from sqlalchemy.orm import Session

from ..config import settings
from ..models import AutomationConfig, OrderExecution, PaperPosition, TradeSetup, utcnow
from ..scanner.mexc_private import MexcPrivateClient, MexcPrivateError
from ..scanner.mexc_public import MexcPublicClient
from ..web.ws_manager import ws_manager
from .order_sizing import compute_bep_price_with_buffer, compute_partial_close_vol, compute_tp50_price
from .runtime_settings import resolve_runtime_settings
from .telegram_notifier import (
    notify_mexc_entry_hit,
    notify_mexc_position_closed,
    notify_mexc_tp50_bep,
)

log = logging.getLogger(__name__)

# Shared async lock to prevent race conditions between REST tracker loop, manual checks, and WS triggers
tracker_sync_lock = asyncio.Lock()

PNL_TRACKED_STATUSES = ("ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN")


def _to_utc_ts(dt: datetime) -> int:
    """Convert naive (UTC) or aware datetime to integer epoch seconds."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def _from_utc_ts(ts: int) -> datetime:
    """Convert integer UTC epoch seconds to naive UTC datetime matching DB columns."""
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(tzinfo=None)


def compute_pnl_pct(
    decision: str,
    entry: float,
    tp: float,
    sl: float,
    price: float | None,
) -> float | None:
    """Pnl Persentase: progres harga dari Entry.

    Positif = menuju TP (100 = TP tercapai). Negatif = menuju SL (-100 = SL tercapai).
    """
    if price is None or price <= 0 or entry <= 0:
        return None
    is_long = decision != "SHORT"
    if is_long:
        move = price - entry
        to_tp, to_sl = tp - entry, entry - sl
    else:
        move = entry - price
        to_tp, to_sl = entry - tp, sl - entry
    if move >= 0:
        return round(move / to_tp * 100.0, 4) if to_tp > 0 else None
    return round(move / to_sl * 100.0, 4) if to_sl > 0 else None


def ensure_created_history(setup: TradeSetup) -> list[dict[str, Any]]:
    """Ensure setup.status_history starts with initial system-created Entry/SL/TP baseline."""
    hist = list(setup.status_history or [])
    if any(isinstance(h, dict) and h.get("event") == "CREATED" for h in hist):
        return hist
    ai_pay = setup.ai_payload if isinstance(setup.ai_payload, dict) else {}
    init_entry = float(ai_pay.get("entry_price") or setup.entry_price)
    init_sl = float(ai_pay.get("stop_loss") or setup.stop_loss)
    init_tp = float(ai_pay.get("take_profit") or setup.take_profit)
    created_dt = setup.created_at or utcnow()
    created_item: dict[str, Any] = {
        "at": created_dt.isoformat(),
        "event": "CREATED",
        "status": "OPEN",
        "price": round(init_entry, 8),
        "stop_loss": round(init_sl, 8),
        "take_profit": round(init_tp, 8),
        "note": (
            f"Setup dibuat oleh sistem (AI {setup.entry_type}) — "
            f"Entry: {init_entry:g}, SL: {init_sl:g}, TP: {init_tp:g}"
        ),
    }
    return [created_item, *hist]


def _append_setup_history(
    setup: TradeSetup,
    *,
    event: str,
    status: str,
    price: float | None = None,
    note: str = "",
    at_dt: datetime | None = None,
) -> None:
    """Append an event entry onto setup.status_history with copy reassignment for ORM tracking."""
    dt = at_dt or utcnow()
    entry: dict[str, Any] = {
        "at": dt.isoformat(),
        "event": event,
        "status": status,
        "price": round(float(price), 8) if price is not None else None,
        "stop_loss": float(setup.stop_loss),
        "take_profit": float(setup.take_profit),
        "note": note,
    }
    setup.status_history = [*ensure_created_history(setup), entry]


def compute_mexc_position_pnl(
    *,
    side: str,
    hold_vol: float,
    entry_price: float,
    fair_price: float | None,
    contract_size: float | None,
    margin_usdt: float | None,
    mexc_unrealized_fallback: float | None = None,
) -> tuple[float | None, float | None]:
    """Compute MEXC-style (unrealized_pnl_usdt, unrealized_roe_pct) using Fair Price (F)."""
    upnl: float | None = None
    if (
        fair_price is not None
        and fair_price > 0
        and entry_price > 0
        and hold_vol > 0
        and contract_size is not None
        and contract_size > 0
    ):
        qty_coin = hold_vol * contract_size
        if str(side or "").upper() in ("OPEN_SHORT", "SHORT"):
            upnl = (entry_price - fair_price) * qty_coin
        else:
            upnl = (fair_price - entry_price) * qty_coin
    elif mexc_unrealized_fallback is not None:
        try:
            upnl = float(mexc_unrealized_fallback)
        except (TypeError, ValueError):
            upnl = None

    if upnl is None:
        return None, None

    roe_pct: float | None = None
    if margin_usdt is not None and margin_usdt > 0:
        roe_pct = (upnl / margin_usdt) * 100.0
    return round(upnl, 8), (round(roe_pct, 4) if roe_pct is not None else None)


def _get_tracking_since_dt(setup: TradeSetup) -> tuple[datetime, bool]:
    """Return (since_dt, is_reactivated) so extended/reset/manual-entry setups aren't killed by stale candles."""
    if setup.status == "MANUAL_TAKEN" and setup.manual_action_at:
        return setup.manual_action_at, True
    if setup.status in ("EXTENDED", "OPEN", "ENTRY_HIT") and isinstance(setup.status_history, list):
        rearm_events = ("MANUAL_ENTRY_HIT",) if setup.status == "ENTRY_HIT" else ("EXTENDED", "RESET_OPEN")
        for h in reversed(setup.status_history):
            if isinstance(h, dict) and h.get("event") in rearm_events and h.get("at"):
                try:
                    ev_dt = datetime.fromisoformat(str(h["at"]).replace("Z", "+00:00"))
                    if ev_dt.tzinfo is not None:
                        ev_dt = ev_dt.astimezone(timezone.utc).replace(tzinfo=None)
                    return ev_dt, True
                except ValueError:
                    break
    return setup.created_at, False


def evaluate_setup_trace(
    setup: TradeSetup,
    last_price: float | None,
    candles_since_open: list[dict[str, Any]],
    now: datetime | None = None,
    candle_interval: str = "Min1",
    bep_suggest_tp_pct: int = 50,
) -> dict[str, Any]:
    """Chronologically evaluate a setup against candles and live ticker, capturing entry/missed-TP/TP-milestone trace."""
    current_time = now or utcnow()
    base_entry = float(setup.entry_price)
    eff_entry = (
        float(setup.manual_entry_price)
        if setup.manual_entry_price is not None and float(setup.manual_entry_price) > 0
        else base_entry
    )
    entry = eff_entry
    sl = float(setup.stop_loss)
    tp = float(setup.take_profit)
    bep_price = (
        float(setup.sl_bep_price)
        if setup.sl_bep_price is not None and float(setup.sl_bep_price) > 0
        else None
    )
    tp_milestone_price: float | None = None
    if bep_suggest_tp_pct and bep_suggest_tp_pct > 0 and eff_entry > 0:
        tp_milestone_price = round(eff_entry + (float(bep_suggest_tp_pct) / 100.0) * (tp - eff_entry), 8)
    direction = setup.decision
    already_entered = (
        setup.status in ("ENTRY_HIT", "MANUAL_TAKEN")
        or setup.entry_hit_at is not None
        or setup.manual_action_at is not None
        or setup.entry_type == "MARKET"
    )
    entry_touched = already_entered

    detected_entry_dt: datetime | None = (
        current_time if (setup.status in ("OPEN", "EXTENDED") and setup.entry_type == "MARKET") else None
    )
    detected_missed_tp_dt: datetime | None = None
    detected_missed_tp_price: float | None = None
    detected_tp50_dt: datetime | None = None
    detected_tp50_price: float | None = None

    def _result(
        new_status: str | None,
        resolved_price: float | None,
        resolved_dt: datetime | None,
        entry_hit_dt: datetime | None = None,
    ) -> dict[str, Any]:
        return {
            "new_status": new_status,
            "resolved_price": resolved_price,
            "resolved_dt": resolved_dt,
            "entry_hit_dt": entry_hit_dt,
            "missed_tp_dt": detected_missed_tp_dt,
            "missed_tp_price": detected_missed_tp_price,
            "tp50_hit_dt": detected_tp50_dt,
            "tp50_hit_price": detected_tp50_price,
        }

    since_dt, is_reactivated = _get_tracking_since_dt(setup)
    since_ts = _to_utc_ts(since_dt)
    bep_ts = _to_utc_ts(setup.sl_bep_at) if setup.sl_bep_at else since_ts

    # If SL was edited manually, never let older candles (including the in-progress candle that
    # started before the edit) retroactively trigger HIT_SL against the newly moved SL.
    sl_updated_ts: int | None = None
    if isinstance(setup.status_history, list):
        for h in reversed(setup.status_history):
            if isinstance(h, dict) and h.get("event") == "SL_UPDATED" and h.get("at"):
                try:
                    ev_dt = datetime.fromisoformat(str(h["at"]).replace("Z", "+00:00"))
                    if ev_dt.tzinfo is not None:
                        ev_dt = ev_dt.astimezone(timezone.utc).replace(tzinfo=None)
                    sl_updated_ts = _to_utc_ts(ev_dt)
                    break
                except ValueError:
                    break

    # After a manual reset-to-OPEN (or an EXTENDED re-arm), the setup must be re-entered
    # from the reset moment: a historical TP/SL touch must not resolve it again.
    reset_ts = since_ts if is_reactivated else None
    previous_missed_tp_dt = setup.missed_tp_at
    previous_missed_tp_price = (
        float(setup.missed_tp_price) if setup.missed_tp_price is not None else None
    )

    def _prev_missed_tp_valid() -> bool:
        if previous_missed_tp_dt is None:
            return False
        return reset_ts is None or _to_utc_ts(previous_missed_tp_dt) >= reset_ts

    for candle in sorted(candles_since_open, key=lambda c: int(c["time"])):
        c_ts = int(candle["time"])
        if is_reactivated or candle_interval != "Min1":
            if c_ts < since_ts:
                continue
        elif c_ts < since_ts - 60:
            continue
        if reset_ts is not None and c_ts < reset_ts:
            continue
        c_dt = _from_utc_ts(c_ts)
        high = float(candle["high"])
        low = float(candle["low"])
        bep_active = bep_price is not None and c_ts >= bep_ts
        sl_active = sl_updated_ts is None or c_ts >= sl_updated_ts

        if direction == "LONG":
            entered_this_candle = False
            if not entry_touched and low <= entry:
                entry_touched = True
                entered_this_candle = True
                detected_entry_dt = c_dt
            if not entry_touched and high >= tp and detected_missed_tp_dt is None:
                detected_missed_tp_dt = c_dt
                detected_missed_tp_price = tp
            if not entry_touched and _prev_missed_tp_valid() and detected_missed_tp_dt is None:
                detected_missed_tp_dt = previous_missed_tp_dt
                detected_missed_tp_price = previous_missed_tp_price or tp
            # Entry-first: SL/BEP/TP only count once price has re-touched Entry after the reset.
            hit_bep = bep_active and low <= bep_price and entry_touched
            hit_sl = sl_active and low <= sl and entry_touched
            # On coarse candles (> Min1), don't assume LIMIT entry filled before TP inside the same bar
            allow_tp = entry_touched and not (entered_this_candle and candle_interval != "Min1")
            if (
                tp_milestone_price is not None
                and allow_tp
                and detected_tp50_dt is None
                and high >= tp_milestone_price
            ):
                detected_tp50_dt = c_dt
                detected_tp50_price = tp_milestone_price
            hit_tp = high >= tp and allow_tp
            if hit_bep:
                return _result("BEP", bep_price, c_dt, detected_entry_dt)
            if hit_sl and hit_tp:
                return _result("HIT_SL", sl, c_dt, detected_entry_dt)
            if hit_sl:
                return _result("HIT_SL", sl, c_dt, detected_entry_dt)
            if hit_tp:
                return _result("HIT_TP", tp, c_dt, detected_entry_dt)
        elif direction == "SHORT":
            entered_this_candle = False
            if not entry_touched and high >= entry:
                entry_touched = True
                entered_this_candle = True
                detected_entry_dt = c_dt
            if not entry_touched and low <= tp and detected_missed_tp_dt is None:
                detected_missed_tp_dt = c_dt
                detected_missed_tp_price = tp
            if not entry_touched and _prev_missed_tp_valid() and detected_missed_tp_dt is None:
                detected_missed_tp_dt = previous_missed_tp_dt
                detected_missed_tp_price = previous_missed_tp_price or tp
            # Entry-first: SL/BEP/TP only count once price has re-touched Entry after the reset.
            hit_bep = bep_active and high >= bep_price and entry_touched
            hit_sl = sl_active and high >= sl and entry_touched
            allow_tp = entry_touched and not (entered_this_candle and candle_interval != "Min1")
            if (
                tp_milestone_price is not None
                and allow_tp
                and detected_tp50_dt is None
                and low <= tp_milestone_price
            ):
                detected_tp50_dt = c_dt
                detected_tp50_price = tp_milestone_price
            hit_tp = low <= tp and allow_tp
            if hit_bep:
                return _result("BEP", bep_price, c_dt, detected_entry_dt)
            if hit_sl and hit_tp:
                return _result("HIT_SL", sl, c_dt, detected_entry_dt)
            if hit_sl:
                return _result("HIT_SL", sl, c_dt, detected_entry_dt)
            if hit_tp:
                return _result("HIT_TP", tp, c_dt, detected_entry_dt)

    # Check live ticker lastPrice (catches movement between candle buckets)
    if last_price is not None and last_price > 0:
        if direction == "LONG":
            sl_before_entry = last_price <= sl and not entry_touched and detected_entry_dt is None
            if sl_before_entry:
                return _result("HIT_SL", last_price, current_time, None)
            if not entry_touched and last_price <= entry:
                entry_touched = True
                detected_entry_dt = detected_entry_dt or current_time
            if not entry_touched and last_price >= tp and detected_missed_tp_dt is None:
                detected_missed_tp_dt = current_time
                detected_missed_tp_price = last_price
            if not entry_touched and _prev_missed_tp_valid() and detected_missed_tp_dt is None:
                detected_missed_tp_dt = previous_missed_tp_dt
                detected_missed_tp_price = previous_missed_tp_price or tp
            if (
                tp_milestone_price is not None
                and entry_touched
                and detected_tp50_dt is None
                and last_price >= tp_milestone_price
            ):
                detected_tp50_dt = current_time
                detected_tp50_price = tp_milestone_price
            if bep_price is not None and last_price <= bep_price and entry_touched:
                return _result("BEP", last_price, current_time, detected_entry_dt)
            if last_price <= sl and entry_touched:
                return _result("HIT_SL", last_price, current_time, detected_entry_dt)
            if last_price >= tp and entry_touched:
                return _result("HIT_TP", last_price, current_time, detected_entry_dt)
        elif direction == "SHORT":
            sl_before_entry = last_price >= sl and not entry_touched and detected_entry_dt is None
            if sl_before_entry:
                return _result("HIT_SL", last_price, current_time, None)
            if not entry_touched and last_price >= entry:
                entry_touched = True
                detected_entry_dt = detected_entry_dt or current_time
            if not entry_touched and last_price <= tp and detected_missed_tp_dt is None:
                detected_missed_tp_dt = current_time
                detected_missed_tp_price = last_price
            if not entry_touched and _prev_missed_tp_valid() and detected_missed_tp_dt is None:
                detected_missed_tp_dt = previous_missed_tp_dt
                detected_missed_tp_price = previous_missed_tp_price or tp
            if (
                tp_milestone_price is not None
                and entry_touched
                and detected_tp50_dt is None
                and last_price <= tp_milestone_price
            ):
                detected_tp50_dt = current_time
                detected_tp50_price = tp_milestone_price
            if bep_price is not None and last_price >= bep_price and entry_touched:
                return _result("BEP", last_price, current_time, detected_entry_dt)
            if last_price >= sl and entry_touched:
                return _result("HIT_SL", last_price, current_time, detected_entry_dt)
            if last_price <= tp and entry_touched:
                return _result("HIT_TP", last_price, current_time, detected_entry_dt)

    if setup.expires_at:
        exp_ts = _to_utc_ts(setup.expires_at)
        now_ts = _to_utc_ts(current_time)
        if now_ts >= exp_ts:
            return _result("EXPIRED", last_price, current_time, detected_entry_dt)

    if setup.status == "OPEN" and entry_touched:
        return _result("ENTRY_HIT", None, None, detected_entry_dt or current_time)

    return _result(None, None, None, detected_entry_dt)


def evaluate_setup_against_market(
    setup: TradeSetup,
    last_price: float | None,
    candles_since_open: list[dict[str, Any]],
    now: datetime | None = None,
    candle_interval: str = "Min1",
) -> tuple[str | None, float | None]:
    """Determine if an active setup reached ENTRY_HIT, HIT_TP, HIT_SL, or EXPIRED.

    Returns (new_status, resolved_price) or (None, None) if unchanged.
    """
    trace = evaluate_setup_trace(
        setup,
        last_price=last_price,
        candles_since_open=candles_since_open,
        now=now,
        candle_interval=candle_interval,
    )
    return trace["new_status"], trace["resolved_price"]


def _select_kline_params(oldest_since: datetime, now: datetime) -> tuple[str, int]:
    """Pick the finest candle resolution covering oldest active setup since-timestamp."""
    age_seconds = max(0, _to_utc_ts(now) - _to_utc_ts(oldest_since))
    age_mins = age_seconds // 60 + 2
    if age_mins <= 480:
        return "Min1", min(500, max(60, age_mins + 5))
    if age_mins <= 2400:
        return "Min5", min(500, max(60, age_mins // 5 + 5))
    return "Min15", min(750, max(60, age_mins // 15 + 5))


def _classify_mexc_close(
    setup: TradeSetup,
    order: OrderExecution,
    close_price: float,
    realized_pnl: float,
    fee_usdt: float,
) -> tuple[str, str]:
    """Map a closed MEXC Futures position into (close_reason, trade_setup_status)."""
    is_long = setup.decision != "SHORT"
    tp = float(order.take_profit)
    sl = float(order.stop_loss)
    bep = float(setup.sl_bep_price) if setup.sl_bep_price is not None else None

    if bep is not None and bep > 0:
        if abs(close_price - bep) / bep <= 0.0025 or abs(realized_pnl) <= max(fee_usdt * 2.0, 0.02):
            return "BEP_HIT", "BEP"

    if is_long:
        if close_price >= tp * 0.998:
            return "TP_HIT", "HIT_TP"
        if close_price <= sl * 1.002:
            return "SL_HIT", "HIT_SL"
    else:
        if close_price <= tp * 1.002:
            return "TP_HIT", "HIT_TP"
        if close_price >= sl * 0.998:
            return "SL_HIT", "HIT_SL"

    if realized_pnl >= 0:
        return "MANUAL_CLOSE", "CLOSED_MANUAL_TP"
    return "MANUAL_CLOSE", "CLOSED_MANUAL_CL"


async def _sync_mexc_orders_for_setups(
    db: Session,
    open_setups: list[TradeSetup],
    tickers: dict[str, dict[str, Any]],
    rt_cfg: dict[str, Any],
    now: datetime,
    stats: dict[str, int],
    bep_suggest_tp_pct: int,
    private_client: MexcPrivateClient | None = None,
) -> set[int]:
    """Synchronize active MEXC order_executions as source of truth for linked setups.

    Returns the set of setup IDs managed by active MEXC orders (which should skip local candle simulation).
    """
    setup_by_id = {s.id: s for s in open_setups}
    if not setup_by_id:
        return set()

    active_orders = (
        db.query(OrderExecution)
        .filter(
            OrderExecution.setup_id.in_(list(setup_by_id.keys())),
            OrderExecution.status.in_(("LIMIT_PENDING", "FILLED", "PARTIAL")),
        )
        .order_by(desc(OrderExecution.created_at))
        .all()
    )
    if not active_orders:
        return set()

    latest_order_by_setup: dict[int, OrderExecution] = {}
    for o in active_orders:
        if o.setup_id not in latest_order_by_setup:
            latest_order_by_setup[o.setup_id] = o

    mexc_private_enabled = bool(rt_cfg.get("mexc_private_enabled", True))
    if not mexc_private_enabled:
        return set()
    mexc_trading_enabled = bool(rt_cfg.get("mexc_trading_enabled", False))
    client = private_client or MexcPrivateClient(
        api_key=str(rt_cfg.get("mexc_api_key") or ""),
        api_secret=str(rt_cfg.get("mexc_api_secret") or ""),
        base_url=str(rt_cfg.get("mexc_base_url") or ""),
        proxy_url=str(rt_cfg.get("mexc_proxy_url") or ""),
    )
    if not client.is_configured:
        return set()

    managed_ids: set[int] = set()
    has_filled = any(o.status in ("FILLED", "PARTIAL") for o in latest_order_by_setup.values())

    async with client:
        open_positions: list[dict[str, Any]] = []
        if has_filled:
            try:
                open_positions = await client.get_open_positions()
            except Exception as exc:
                log.warning("Tracker failed to fetch MEXC open positions: %s", exc)
                # Keep filled setups protected from conflicting local simulation while API is unreachable
                return set(latest_order_by_setup.keys())

        open_pos_map: dict[tuple[str, int], dict[str, Any]] = {}
        for pos in open_positions:
            if not isinstance(pos, dict):
                continue
            sym = str(pos.get("symbol") or "").upper()
            pos_type = int(pos.get("positionType") or 0)
            hold_vol = float(pos.get("holdVol") or 0.0)
            if sym and pos_type in (1, 2) and hold_vol > 0:
                open_pos_map[(sym, pos_type)] = pos

        for setup_id, order in latest_order_by_setup.items():
            setup = setup_by_id[setup_id]
            ticker = tickers.get(setup.symbol, {})
            last_price = float(ticker["lastPrice"]) if ticker.get("lastPrice") else None

            if order.status == "LIMIT_PENDING" and order.mexc_order_id:
                try:
                    info = await client.get_order(order.mexc_order_id)
                except Exception as exc:
                    log.warning("Tracker failed to check MEXC order %s: %s", order.mexc_order_id, exc)
                    managed_ids.add(setup_id)
                    continue

                state = int(info.get("state") or 0) if isinstance(info, dict) else 0
                if state == 3:
                    fill_px = float(info.get("dealAvgPrice") or order.entry_price)
                    order.status = "FILLED"
                    order.avg_fill_price = Decimal(f"{fill_px:.8f}")
                    order.filled_at = now
                    order.updated_at = now
                    raw = dict(order.raw_response or {})
                    raw["order_filled"] = info
                    order.raw_response = raw

                    setup.manual_entry_price = Decimal(f"{fill_px:.8f}")
                    setup.entry_hit_at = setup.entry_hit_at or now
                    if setup.status == "OPEN":
                        setup.status = "ENTRY_HIT"
                        stats["entry_hit"] += 1
                    _append_setup_history(
                        setup,
                        event="MEXC_ORDER_FILLED",
                        status=setup.status,
                        price=fill_px,
                        note=f"MEXC LIMIT Order terisi @ {fill_px:g} (id={order.mexc_order_id})",
                        at_dt=now,
                    )
                    await notify_mexc_entry_hit(
                        rt_cfg,
                        symbol=setup.symbol,
                        decision=setup.decision,
                        strategy=setup.strategy_used,
                        fill_price=fill_px,
                        stop_loss=float(order.stop_loss or setup.stop_loss),
                        take_profit=float(order.take_profit or setup.take_profit),
                        order_id=order.mexc_order_id,
                    )

                    # Opsi B: Handle Auto TP50+BEP vs Auto SL->BEP only once LIMIT entry is filled
                    raw_mode = (getattr(order, "auto_tp50_mode", None) or "").strip().upper()
                    auto_mode = raw_mode if raw_mode in ("SL_BEP_ONLY", "TP50_AND_BEP") else ("TP50_AND_BEP" if order.auto_tp50_bep else "NONE")
                    if auto_mode in ("SL_BEP_ONLY", "TP50_AND_BEP") and mexc_trading_enabled:
                        try:
                            detail = await client.get_contract_detail(order.symbol)
                            price_unit = float(detail.get("priceUnit") or 0.0001)
                            vol_unit = float(detail.get("volUnit") or 1.0)
                            min_vol = float(detail.get("minVol") or 1.0)
                            tp_pct = bep_suggest_tp_pct if bep_suggest_tp_pct > 0 else 50
                            tp50_px = compute_tp50_price(fill_px, float(order.take_profit), price_unit, tp_pct=tp_pct)
                            order.tp50_target_price = Decimal(f"{tp50_px:.8f}")

                            if auto_mode == "TP50_AND_BEP" and not order.tp50_order_id:
                                close_vol = compute_partial_close_vol(float(order.vol), vol_unit, min_vol)
                                if close_vol > 0:
                                    close_side_int = 4 if order.side == "OPEN_LONG" else 2
                                    open_type_int = 1 if order.open_type == "ISOLATED" else 2
                                    tp50_resp = await client.submit_order(
                                        symbol=order.symbol,
                                        price=tp50_px,
                                        vol=close_vol,
                                        side=close_side_int,
                                        order_type=1,  # LIMIT close
                                        open_type=open_type_int,
                                        leverage=int(order.leverage),
                                        external_oid=f"tp50_{setup.id}_{int(time.time() * 1000)}",
                                    )
                                    tp50_oid = (
                                        str(tp50_resp.get("orderId") or tp50_resp.get("data") or tp50_resp)
                                        if isinstance(tp50_resp, dict)
                                        else str(tp50_resp)
                                    )
                                    order.tp50_order_id = tp50_oid
                                    _append_setup_history(
                                        setup,
                                        event="MEXC_TP50_ORDER_PLACED",
                                        status=setup.status,
                                        price=tp50_px,
                                        note=f"Auto Partial TP 50% Limit dipasang di MEXC @ {tp50_px:g} ({close_vol:g} kontrak, id={tp50_oid})",
                                        at_dt=now,
                                    )
                                else:
                                    _append_setup_history(
                                        setup,
                                        event="MEXC_TP50_ORDER_PLACED",
                                        status=setup.status,
                                        price=tp50_px,
                                        note=f"Vol ({float(order.vol):g} kontrak) terlalu kecil untuk dibagi 50% — Auto SL→BEP tetap aktif @ {tp50_px:g}",
                                        at_dt=now,
                                    )
                            elif auto_mode == "SL_BEP_ONLY":
                                _append_setup_history(
                                    setup,
                                    event="MEXC_AUTO_BEP_ARMED",
                                    status=setup.status,
                                    price=tp50_px,
                                    note=f"Auto SL→BEP aktif (tanpa Limit Partial TP) — target TP {tp_pct}% @ {tp50_px:g}",
                                    at_dt=now,
                                )
                        except Exception as tp50_exc:
                            log.warning("Tracker failed to arm Auto TP50/BEP for %s: %s", order.symbol, tp50_exc)

                    setup.updated_at = now
                    managed_ids.add(setup_id)
                elif state in (4, 5):
                    order.status = "CANCELED"
                    order.updated_at = now
                    _append_setup_history(
                        setup,
                        event="MEXC_ORDER_CANCELED",
                        status=setup.status,
                        price=float(order.entry_price),
                        note=f"MEXC LIMIT Order dibatalkan/kedaluwarsa di MEXC (state={state}, id={order.mexc_order_id})",
                        at_dt=now,
                    )
                    setup.updated_at = now
                    # Order is no longer active; allow setup to fall back to normal tracking
                else:
                    # Still LIMIT_PENDING on MEXC; do not let local candle simulation mark ENTRY_HIT
                    managed_ids.add(setup_id)
                continue

            if order.status in ("FILLED", "PARTIAL"):
                managed_ids.add(setup_id)
                expected_pos_type = 1 if order.side == "OPEN_LONG" else 2
                active_pos = open_pos_map.get((order.symbol.upper(), expected_pos_type))

                if active_pos is not None:
                    # Position still open on MEXC -> update live unrealized progress & BEP milestone
                    eff_entry = float(order.avg_fill_price or setup.manual_entry_price or setup.entry_price)
                    pnl_pct = compute_pnl_pct(
                        setup.decision,
                        eff_entry,
                        float(setup.take_profit),
                        float(setup.stop_loss),
                        last_price,
                    )
                    setup.unrealized_pnl_pct = Decimal(f"{pnl_pct:.4f}") if pnl_pct is not None else None

                    # 1) Sync live remaining holdVol, margin (im), realized PNL, & unrealized PNL (Fair Price F)
                    partial_just_detected = False
                    curr_hold_vol = float(active_pos.get("holdVol") or 0.0)
                    raw_meta = dict(order.raw_response or {})
                    raw_meta_changed = False
                    orig_vol = float(order.vol or 0.0)
                    last_synced_vol = float(raw_meta.get("synced_hold_vol") or orig_vol)
                    if curr_hold_vol > 0 and last_synced_vol > 0 and curr_hold_vol < last_synced_vol - 1e-9:
                        partial_just_detected = True
                        reduced_vol = last_synced_vol - curr_hold_vol
                        reduced_pct = round((reduced_vol / orig_vol) * 100.0, 1) if orig_vol > 0 else 0.0
                        rem_pct = round((curr_hold_vol / orig_vol) * 100.0, 1) if orig_vol > 0 else 0.0
                        raw_meta["synced_hold_vol"] = curr_hold_vol
                        raw_meta_changed = True
                        order.status = "PARTIAL"
                        order.updated_at = now
                        px_note = f" @ ~{last_price:g}" if last_price else ""
                        _append_setup_history(
                            setup,
                            event="MEXC_PARTIAL_CLOSE",
                            status=setup.status,
                            price=last_price,
                            note=(
                                f"Partial close di MEXC: -{reduced_vol:g} kontrak ({reduced_pct}%){px_note} "
                                f"• Sisa posisi: {curr_hold_vol:g} kontrak ({rem_pct}%)"
                            ),
                            at_dt=now,
                        )
                        setup.updated_at = now
                    elif curr_hold_vol > 0 and raw_meta.get("synced_hold_vol") != curr_hold_vol:
                        raw_meta["synced_hold_vol"] = curr_hold_vol
                        raw_meta_changed = True

                    # Sync live margin (im), realized PNL (realised), contract_size, and Unrealized PNL (Fair Price F)
                    contract_size_val = raw_meta.get("contract_size")
                    try:
                        contract_size = float(contract_size_val) if contract_size_val is not None else None
                        if contract_size is not None and contract_size <= 0:
                            contract_size = None
                    except (TypeError, ValueError):
                        contract_size = None
                    if contract_size is None:
                        try:
                            detail = await client.get_contract_detail(order.symbol)
                            cs_fetched = float(detail.get("contractSize") or 0.0) if isinstance(detail, dict) else 0.0
                            if cs_fetched > 0:
                                contract_size = cs_fetched
                                raw_meta["contract_size"] = cs_fetched
                                raw_meta_changed = True
                        except Exception as cs_exc:
                            log.debug("Tracker could not fetch contractSize for %s: %s", order.symbol, cs_exc)

                    live_margin = float(
                        active_pos.get("im")
                        or active_pos.get("oim")
                        or order.margin_usdt
                        or 0.0
                    )
                    if live_margin > 0 and raw_meta.get("synced_margin_usdt") != round(live_margin, 8):
                        raw_meta["synced_margin_usdt"] = round(live_margin, 8)
                        raw_meta_changed = True

                    if active_pos.get("realised") is not None:
                        try:
                            live_realised = round(float(active_pos["realised"]), 8)
                            if raw_meta.get("synced_realized_pnl_usdt") != live_realised:
                                raw_meta["synced_realized_pnl_usdt"] = live_realised
                                raw_meta_changed = True
                        except (TypeError, ValueError):
                            pass

                    fair_price_raw = ticker.get("fairPrice") or ticker.get("lastPrice")
                    try:
                        fair_price = float(fair_price_raw) if fair_price_raw is not None else None
                        if fair_price is not None and fair_price <= 0:
                            fair_price = None
                    except (TypeError, ValueError):
                        fair_price = None

                    pos_avg_entry = float(
                        active_pos.get("holdAvgPrice")
                        or active_pos.get("openAvgPrice")
                        or eff_entry
                    )
                    mexc_upnl_fb = (
                        active_pos.get("unrealised")
                        if active_pos.get("unrealised") is not None
                        else active_pos.get("unrealizedPnl")
                    )
                    upnl_usdt, roe_pct = compute_mexc_position_pnl(
                        side=order.side,
                        hold_vol=curr_hold_vol,
                        entry_price=pos_avg_entry,
                        fair_price=fair_price,
                        contract_size=contract_size,
                        margin_usdt=live_margin if live_margin > 0 else None,
                        mexc_unrealized_fallback=mexc_upnl_fb,
                    )
                    if upnl_usdt is not None and raw_meta.get("synced_unrealized_pnl_usdt") != upnl_usdt:
                        raw_meta["synced_unrealized_pnl_usdt"] = upnl_usdt
                        raw_meta_changed = True
                    if roe_pct is not None and raw_meta.get("synced_unrealized_roe_pct") != roe_pct:
                        raw_meta["synced_unrealized_roe_pct"] = roe_pct
                        raw_meta_changed = True
                    if fair_price is not None and raw_meta.get("synced_fair_price") != round(fair_price, 8):
                        raw_meta["synced_fair_price"] = round(fair_price, 8)
                        raw_meta_changed = True

                    if raw_meta_changed:
                        order.raw_response = raw_meta

                    # 2) Sync Stop Loss moved to BEP directly from MEXC app/web
                    try:
                        stop_orders = await client.get_stop_orders(order.symbol, is_finished=0)
                    except Exception as exc:
                        log.debug("Tracker could not fetch MEXC stop orders for %s: %s", order.symbol, exc)
                        stop_orders = []

                    matched_stop = None
                    for so in stop_orders:
                        if not isinstance(so, dict):
                            continue
                        so_pos_type = int(so.get("positionType") or 0)
                        if so_pos_type in (0, expected_pos_type):
                            matched_stop = so
                            break

                    if matched_stop is not None:
                        so_id = str(matched_stop.get("id") or matched_stop.get("orderId") or "")
                        if so_id and not order.mexc_stop_order_id:
                            order.mexc_stop_order_id = so_id
                        mexc_sl = float(matched_stop.get("stopLossPrice") or 0.0)
                        if mexc_sl > 0:
                            is_long = setup.decision != "SHORT"
                            tp_val = float(setup.take_profit)
                            is_bep_or_profit_lock = (
                                (is_long and mexc_sl >= eff_entry * 0.999 and mexc_sl < tp_val)
                                or (not is_long and mexc_sl <= eff_entry * 1.001 and mexc_sl > tp_val)
                            )
                            if abs(float(order.stop_loss) - mexc_sl) > 1e-9:
                                order.stop_loss = Decimal(f"{mexc_sl:.8f}")
                                order.updated_at = now
                            if is_bep_or_profit_lock:
                                prev_bep = float(setup.sl_bep_price) if setup.sl_bep_price is not None else None
                                if prev_bep is None or abs(prev_bep - mexc_sl) / max(mexc_sl, 1e-9) > 0.0005:
                                    setup.sl_bep_price = Decimal(f"{mexc_sl:.8f}")
                                    setup.sl_bep_at = setup.sl_bep_at or now
                                    _append_setup_history(
                                        setup,
                                        event="SL_MOVED_TO_BEP",
                                        status=setup.status,
                                        price=mexc_sl,
                                        note=(
                                            f"SL dipindahkan ke BEP di MEXC ({mexc_sl:g}) — otomatis tersinkron ke App "
                                            f"(SL awal tetap {float(setup.stop_loss):g})"
                                        ),
                                        at_dt=now,
                                    )
                                    setup.updated_at = now

                    # 3) Auto move SL -> BEP (+0.1% fee buffer) once TP target reached (both SL_BEP_ONLY & TP50_AND_BEP)
                    raw_active_mode = (getattr(order, "auto_tp50_mode", None) or "").strip().upper()
                    active_auto_mode = raw_active_mode if raw_active_mode in ("SL_BEP_ONLY", "TP50_AND_BEP") else ("TP50_AND_BEP" if order.auto_tp50_bep else "NONE")
                    if (
                        active_auto_mode in ("SL_BEP_ONLY", "TP50_AND_BEP")
                        and order.auto_tp50_executed_at is None
                        and mexc_trading_enabled
                    ):
                        tp50_target = (
                            float(order.tp50_target_price)
                            if order.tp50_target_price is not None
                            else None
                        )
                        is_long = setup.decision != "SHORT"
                        tp50_filled = partial_just_detected
                        if not tp50_filled and order.tp50_order_id:
                            try:
                                tp50_info = await client.get_order(order.tp50_order_id)
                                if isinstance(tp50_info, dict) and int(tp50_info.get("state") or 0) == 3:
                                    tp50_filled = True
                            except Exception as exc:
                                log.debug("Tracker could not check TP50 order %s: %s", order.tp50_order_id, exc)

                        price_hit_tp50 = False
                        if tp50_target is not None and last_price is not None and last_price > 0:
                            price_hit_tp50 = (
                                (is_long and last_price >= tp50_target)
                                or (not is_long and last_price <= tp50_target)
                            )

                        if tp50_filled or price_hit_tp50:
                            # If user already moved SL to BEP manually (via App or MEXC), respect their SL and mark done
                            if setup.sl_bep_price is not None:
                                order.auto_tp50_executed_at = now
                                order.updated_at = now
                            else:
                                try:
                                    detail = await client.get_contract_detail(order.symbol)
                                    price_unit = float(detail.get("priceUnit") or 0.0001)
                                except Exception:
                                    price_unit = 0.0001
                                bep_px = compute_bep_price_with_buffer(setup.decision, eff_entry, price_unit, fee_buffer_pct=0.1)
                                # Verify current live price is safely beyond BEP before updating MEXC stop-order
                                price_safe_for_bep = (
                                    last_price is None
                                    or (is_long and last_price > bep_px)
                                    or (not is_long and last_price < bep_px)
                                )
                                stop_oid = order.mexc_stop_order_id
                                if not stop_oid and matched_stop is not None:
                                    stop_oid = str(matched_stop.get("id") or matched_stop.get("orderId") or "")
                                if stop_oid and price_safe_for_bep:
                                    try:
                                        await client.change_stop_order_price(
                                            stop_order_id=stop_oid,
                                            stop_loss_price=bep_px,
                                            take_profit_price=float(order.take_profit),
                                        )
                                        order.auto_tp50_executed_at = now
                                        order.stop_loss = Decimal(f"{bep_px:.8f}")
                                        order.updated_at = now
                                        setup.sl_bep_price = Decimal(f"{bep_px:.8f}")
                                        setup.sl_bep_at = setup.sl_bep_at or now
                                        _append_setup_history(
                                            setup,
                                            event="AUTO_SL_MOVED_TO_BEP",
                                            status=setup.status,
                                            price=bep_px,
                                            note=(
                                                f"Auto TP 50% tercapai — SL otomatis dipindahkan ke BEP+fee ({bep_px:g}) di MEXC"
                                            ),
                                            at_dt=now,
                                        )
                                        setup.updated_at = now
                                        await notify_mexc_tp50_bep(
                                            rt_cfg,
                                            symbol=setup.symbol,
                                            decision=setup.decision,
                                            event_label="AUTO SL→BEP",
                                            price=float(last_price or bep_px),
                                            bep_price=bep_px,
                                            pct=bep_suggest_tp_pct if bep_suggest_tp_pct > 0 else 50,
                                        )
                                    except Exception as bep_exc:
                                        log.warning("Tracker failed Auto SL->BEP on MEXC for %s: %s", order.symbol, bep_exc)

                    if (
                        bep_suggest_tp_pct > 0
                        and pnl_pct is not None
                        and pnl_pct >= bep_suggest_tp_pct
                        and setup.tp50_hit_at is None
                        and last_price is not None
                    ):
                        setup.tp50_hit_at = now
                        setup.tp50_hit_price = Decimal(f"{last_price:.8f}")
                        setup.tp50_hit_pct = bep_suggest_tp_pct
                        stats["tp50_hit"] += 1
                        _append_setup_history(
                            setup,
                            event="TP_MILESTONE_HIT",
                            status=setup.status,
                            price=last_price,
                            note=f"Posisi MEXC mencapai ≥{bep_suggest_tp_pct}% menuju TP ({last_price:g}) — Saran pindahkan SL ke BEP",
                            at_dt=now,
                        )
                        setup.updated_at = now
                        await notify_mexc_tp50_bep(
                            rt_cfg,
                            symbol=setup.symbol,
                            decision=setup.decision,
                            event_label="TP50 MILESTONE",
                            price=float(last_price),
                            bep_price=(float(setup.sl_bep_price) if setup.sl_bep_price is not None else None),
                            pct=bep_suggest_tp_pct,
                        )
                    continue

                # Position no longer open on MEXC -> fetch closed position history & resolve setup
                hist_pos: dict[str, Any] | None = None
                try:
                    hist_list = await client.get_history_positions(order.symbol, page_size=10)
                    for item in hist_list:
                        if not isinstance(item, dict):
                            continue
                        if int(item.get("positionType") or 0) == expected_pos_type:
                            hist_pos = item
                            break
                except Exception as exc:
                    log.warning("Tracker failed to fetch MEXC history positions for %s: %s", order.symbol, exc)

                close_px = float(
                    (hist_pos.get("closeAvgPrice") if hist_pos else None)
                    or last_price
                    or order.entry_price
                )
                realized_pnl = float(
                    (hist_pos.get("realised") if hist_pos and hist_pos.get("realised") is not None else None)
                    or (hist_pos.get("closeProfitLoss") if hist_pos else 0.0)
                    or 0.0
                )
                fee_usdt = abs(float((hist_pos.get("totalFee") if hist_pos else 0.0) or 0.0))

                close_reason, new_status = _classify_mexc_close(setup, order, close_px, realized_pnl, fee_usdt)

                order.status = "CLOSED"
                order.avg_close_price = Decimal(f"{close_px:.8f}")
                order.realized_pnl_usdt = Decimal(f"{realized_pnl:.8f}")
                order.fee_usdt = Decimal(f"{fee_usdt:.8f}")
                order.close_reason = close_reason
                order.closed_at = now
                order.updated_at = now
                # Best-effort cleanup of any unexecuted Auto TP 50% Limit order on MEXC
                if order.tp50_order_id and order.auto_tp50_executed_at is None and mexc_trading_enabled:
                    try:
                        await client.cancel_order(order.tp50_order_id)
                    except Exception as cancel_exc:
                        log.debug("Could not cancel remaining TP50 order %s: %s", order.tp50_order_id, cancel_exc)
                raw = dict(order.raw_response or {})
                raw["closed_position"] = hist_pos
                raw["synced_hold_vol"] = 0.0
                raw["synced_unrealized_pnl_usdt"] = None
                raw["synced_unrealized_roe_pct"] = None
                raw["synced_fair_price"] = None
                order.raw_response = raw

                setup.status = new_status
                setup.resolved_price = Decimal(f"{close_px:.8f}")
                setup.resolved_at = now
                setup.unrealized_pnl_pct = None
                setup.updated_at = now

                if new_status == "HIT_TP":
                    stats["hit_tp"] += 1
                elif new_status == "HIT_SL":
                    stats["hit_sl"] += 1
                elif new_status == "BEP":
                    stats["hit_bep"] += 1

                _append_setup_history(
                    setup,
                    event="MEXC_POSITION_CLOSED",
                    status=new_status,
                    price=close_px,
                    note=(
                        f"Posisi MEXC tertutup ({close_reason}) @ {close_px:g} | "
                        f"Realized PnL: {realized_pnl:+.4f} USDT | Fee: {fee_usdt:.4f} USDT"
                    ),
                    at_dt=now,
                )
                await notify_mexc_position_closed(
                    rt_cfg,
                    symbol=setup.symbol,
                    decision=setup.decision,
                    new_status=new_status,
                    close_reason=close_reason,
                    close_price=close_px,
                    realized_pnl=realized_pnl,
                    fee_usdt=fee_usdt,
                )

    return managed_ids


def _get_automation_paper_managed_setup_ids(
    db: Session,
    open_setups: list[TradeSetup],
) -> set[int]:
    """Return setup IDs currently managed by AI Automation PaperBroker.

    When AI Automation is enabled in PAPER or SEMI_AUTO mode, PaperBroker +
    Position Manager act as the Single Source of Truth for linked setups and
    push lifecycle transitions back to `trade_setups` via `setup_sync`.
    Skipping those setups here prevents double tracking or conflicting status.
    """
    if not open_setups:
        return set()
    try:
        cfg = db.query(AutomationConfig).first()
    except Exception:
        return set()
    if not cfg or not cfg.enabled:
        return set()
    if str(cfg.mode or "").upper() not in ("PAPER", "SEMI_AUTO"):
        return set()

    open_ids = [s.id for s in open_setups if s.id is not None]
    if not open_ids:
        return set()

    rows = (
        db.query(PaperPosition.setup_id)
        .filter(
            PaperPosition.setup_id.in_(open_ids),
            PaperPosition.status.in_(("PENDING", "OPEN", "PARTIAL")),
        )
        .all()
    )
    return {int(r[0]) for r in rows if r[0] is not None}


async def check_open_setups(
    db: Session,
    mexc_client: MexcPublicClient,
    private_client: MexcPrivateClient | None = None,
) -> dict[str, int]:
    """Evaluate all OPEN, ENTRY_HIT, EXTENDED, and MANUAL_TAKEN setups against live MEXC market data."""
    open_setups = (
        db.query(TradeSetup)
        .filter(TradeSetup.status.in_(["OPEN", "ENTRY_HIT", "MANUAL_TAKEN", "EXTENDED"]))
        .all()
    )
    if not open_setups:
        return {"checked": 0, "entry_hit": 0, "tp50_hit": 0, "hit_tp": 0, "hit_sl": 0, "hit_bep": 0, "expired": 0}

    rt_cfg = resolve_runtime_settings(db)
    bep_suggest_tp_pct = int(rt_cfg.get("bep_suggest_tp_pct", 50))

    tickers = await mexc_client.get_all_tickers()
    now = utcnow()
    stats = {"checked": len(open_setups), "entry_hit": 0, "tp50_hit": 0, "hit_tp": 0, "hit_sl": 0, "hit_bep": 0, "expired": 0}

    # Sync setups with active MEXC order_executions first (MEXC is source of truth)
    mexc_managed_ids = await _sync_mexc_orders_for_setups(
        db=db,
        open_setups=open_setups,
        tickers=tickers,
        rt_cfg=rt_cfg,
        now=now,
        stats=stats,
        bep_suggest_tp_pct=bep_suggest_tp_pct,
        private_client=private_client,
    )

    paper_managed_ids = _get_automation_paper_managed_setup_ids(db, open_setups)
    managed_ids = mexc_managed_ids | paper_managed_ids
    local_setups = [s for s in open_setups if s.id not in managed_ids]

    oldest_by_symbol: dict[str, datetime] = {}
    for setup in local_setups:
        since_dt, _ = _get_tracking_since_dt(setup)
        prev = oldest_by_symbol.get(setup.symbol)
        if prev is None or _to_utc_ts(since_dt) < _to_utc_ts(prev):
            oldest_by_symbol[setup.symbol] = since_dt

    kline_map: dict[str, list[dict[str, Any]]] = {}
    interval_by_symbol: dict[str, str] = {}
    for sym in sorted(oldest_by_symbol):
        interval, limit = _select_kline_params(oldest_by_symbol[sym], now)
        interval_by_symbol[sym] = interval
        try:
            kline_map[sym] = await mexc_client.get_kline(sym, interval=interval, limit=limit)
        except Exception as exc:
            log.warning("Tracker failed to fetch kline for %s: %s", sym, exc)
            kline_map[sym] = []

    for setup in local_setups:
        ticker = tickers.get(setup.symbol, {})
        last_price = float(ticker["lastPrice"]) if ticker.get("lastPrice") else None
        candles = kline_map.get(setup.symbol, [])

        trace = evaluate_setup_trace(
            setup=setup,
            last_price=last_price,
            candles_since_open=candles,
            now=now,
            candle_interval=interval_by_symbol.get(setup.symbol, "Min1"),
            bep_suggest_tp_pct=bep_suggest_tp_pct,
        )

        # Record intermediate events even if overall status remains OPEN
        if trace["missed_tp_dt"] is not None and setup.missed_tp_at is None:
            setup.missed_tp_at = trace["missed_tp_dt"]
            setup.missed_tp_price = (
                Decimal(f"{trace['missed_tp_price']:.8f}")
                if trace["missed_tp_price"] is not None
                else setup.take_profit
            )
            _append_setup_history(
                setup,
                event="TP_BEFORE_ENTRY",
                status=setup.status,
                price=trace["missed_tp_price"],
                note="Harga menembus TP sebelum menyentuh Limit Entry",
                at_dt=trace["missed_tp_dt"],
            )
            setup.updated_at = now

        if setup.status in ("OPEN", "ENTRY_HIT", "EXTENDED") and trace["entry_hit_dt"] is not None and setup.entry_hit_at is None:
            setup.entry_hit_at = trace["entry_hit_dt"]
            eff_entry_px = (
                float(setup.manual_entry_price)
                if setup.manual_entry_price is not None and float(setup.manual_entry_price) > 0
                else float(setup.entry_price)
            )
            entry_lbl = "ME" if setup.manual_entry_price is not None else setup.entry_type
            _append_setup_history(
                setup,
                event="ENTRY_HIT",
                status="EXTENDED" if setup.status == "EXTENDED" else "ENTRY_HIT",
                price=eff_entry_px,
                note=f"Harga menyentuh Entry ({entry_lbl} @ {eff_entry_px:g})",
                at_dt=trace["entry_hit_dt"],
            )
            setup.updated_at = now

        if (
            bep_suggest_tp_pct > 0
            and trace.get("tp50_hit_dt") is not None
            and setup.tp50_hit_at is None
        ):
            tp50_px = trace["tp50_hit_price"]
            setup.tp50_hit_at = trace["tp50_hit_dt"]
            setup.tp50_hit_price = Decimal(f"{tp50_px:.8f}") if tp50_px is not None else None
            setup.tp50_hit_pct = bep_suggest_tp_pct
            _append_setup_history(
                setup,
                event="TP_50_REACHED",
                status=trace["new_status"] if trace["new_status"] == "ENTRY_HIT" else setup.status,
                price=tp50_px,
                note=(
                    f"Sudah mencapai {bep_suggest_tp_pct}% menuju TP ({float(tp50_px):g}) — "
                    "Saran: Pindahkan SL ke BEP"
                    if tp50_px is not None
                    else f"Sudah mencapai {bep_suggest_tp_pct}% menuju TP — Saran: Pindahkan SL ke BEP"
                ),
                at_dt=trace["tp50_hit_dt"],
            )
            stats["tp50_hit"] += 1
            setup.updated_at = now

        new_status = trace["new_status"]
        resolved_price = trace["resolved_price"]
        if new_status:
            setup.status = new_status
            setup.updated_at = now
            if new_status == "ENTRY_HIT":
                stats["entry_hit"] += 1
            else:
                ev_dt = trace["resolved_dt"] or now
                setup.resolved_at = ev_dt
                setup.resolved_price = (
                    Decimal(f"{resolved_price:.8f}") if resolved_price is not None else None
                )
                if new_status == "HIT_TP":
                    stats["hit_tp"] += 1
                    _append_setup_history(
                        setup,
                        event="HIT_TP",
                        status="HIT_TP",
                        price=resolved_price,
                        note="Kena Take Profit (Manual Taken)" if setup.manual_action_at else "Kena Take Profit setelah Entry",
                        at_dt=ev_dt,
                    )
                elif new_status == "HIT_SL":
                    stats["hit_sl"] += 1
                    had_entry = bool(setup.entry_hit_at or setup.manual_action_at)
                    _append_setup_history(
                        setup,
                        event="HIT_SL" if had_entry else "SL_BEFORE_ENTRY",
                        status="HIT_SL",
                        price=resolved_price,
                        note="Kena Stop Loss setelah Entry" if had_entry else "Jebol Stop Loss sebelum menyentuh Entry",
                        at_dt=ev_dt,
                    )
                elif new_status == "BEP":
                    stats["hit_bep"] += 1
                    _append_setup_history(
                        setup,
                        event="HIT_BEP",
                        status="BEP",
                        price=resolved_price,
                        note=f"Kena SL-BEP ({float(resolved_price):g})" if resolved_price is not None else "Kena SL-BEP",
                        at_dt=ev_dt,
                    )
                elif new_status == "EXPIRED":
                    stats["expired"] += 1
                    _append_setup_history(
                        setup,
                        event="EXPIRED",
                        status="EXPIRED",
                        price=resolved_price,
                        note="Setup expired (sempat kena TP tanpa Entry)" if setup.missed_tp_at and not setup.entry_hit_at else "Melewati batas Setup Expiry",
                        at_dt=ev_dt,
                    )

        # Pnl Persentase hanya relevan untuk posisi yang sedang berjalan; direset jika sudah selesai / belum entry.
        if setup.status in PNL_TRACKED_STATUSES:
            eff_entry = (
                float(setup.manual_entry_price) if setup.manual_entry_price is not None else float(setup.entry_price)
            )
            pnl = compute_pnl_pct(
                setup.decision, eff_entry, float(setup.take_profit), float(setup.stop_loss), last_price
            )
            if pnl is not None:
                setup.unrealized_pnl_pct = Decimal(f"{pnl:.4f}")
        else:
            setup.unrealized_pnl_pct = None

    db.commit()
    if any(
        int(stats.get(k, 0) or 0) > 0
        for k in ("hit_tp", "hit_sl", "bep", "expired", "entry_hit", "missed_tp", "mexc_synced")
    ):
        await ws_manager.broadcast("setups_updated", {"source": "tracker", "stats": stats})
    return stats
