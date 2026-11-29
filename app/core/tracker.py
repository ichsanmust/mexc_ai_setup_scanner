"""Outcome tracker checking live MEXC prices & candles for OPEN setups."""

from datetime import datetime, timezone
from decimal import Decimal
import logging
from typing import Any

from sqlalchemy.orm import Session

from ..models import TradeSetup, utcnow
from ..scanner.mexc_public import MexcPublicClient

log = logging.getLogger(__name__)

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


def _get_tracking_since_dt(setup: TradeSetup) -> tuple[datetime, bool]:
    """Return (since_dt, is_reactivated) so extended/reset setups aren't killed by stale candles."""
    if setup.status == "MANUAL_TAKEN" and setup.manual_action_at:
        return setup.manual_action_at, True
    if setup.status in ("EXTENDED", "OPEN") and isinstance(setup.status_history, list):
        for h in reversed(setup.status_history):
            if isinstance(h, dict) and h.get("event") in ("EXTENDED", "RESET_OPEN") and h.get("at"):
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
) -> dict[str, Any]:
    """Chronologically evaluate a setup against candles and live ticker, capturing entry/missed-TP trace."""
    current_time = now or utcnow()
    entry = float(setup.entry_price)
    sl = float(setup.stop_loss)
    tp = float(setup.take_profit)
    bep_price = (
        float(setup.sl_bep_price)
        if setup.sl_bep_price is not None and float(setup.sl_bep_price) > 0
        else None
    )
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

    since_dt, is_reactivated = _get_tracking_since_dt(setup)
    since_ts = _to_utc_ts(since_dt)
    bep_ts = _to_utc_ts(setup.sl_bep_at) if setup.sl_bep_at else since_ts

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
        bep_active = bep_price is not None and (
            c_ts >= bep_ts if candle_interval != "Min1" else c_ts >= bep_ts - 60
        )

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
            hit_sl = low <= sl and entry_touched
            # On coarse candles (> Min1), don't assume LIMIT entry filled before TP inside the same bar
            allow_tp = entry_touched and not (entered_this_candle and candle_interval != "Min1")
            hit_tp = high >= tp and allow_tp
            if hit_bep:
                return {
                    "new_status": "BEP",
                    "resolved_price": bep_price,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if hit_sl and hit_tp:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": sl,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if hit_sl:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": sl,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if hit_tp:
                return {
                    "new_status": "HIT_TP",
                    "resolved_price": tp,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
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
            hit_sl = high >= sl and entry_touched
            allow_tp = entry_touched and not (entered_this_candle and candle_interval != "Min1")
            hit_tp = low <= tp and allow_tp
            if hit_bep:
                return {
                    "new_status": "BEP",
                    "resolved_price": bep_price,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if hit_sl and hit_tp:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": sl,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if hit_sl:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": sl,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if hit_tp:
                return {
                    "new_status": "HIT_TP",
                    "resolved_price": tp,
                    "resolved_dt": c_dt,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }

    # Check live ticker lastPrice (catches movement between candle buckets)
    if last_price is not None and last_price > 0:
        if direction == "LONG":
            sl_before_entry = last_price <= sl and not entry_touched and detected_entry_dt is None
            if sl_before_entry:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": None,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if not entry_touched and last_price <= entry:
                entry_touched = True
                detected_entry_dt = detected_entry_dt or current_time
            if not entry_touched and last_price >= tp and detected_missed_tp_dt is None:
                detected_missed_tp_dt = current_time
                detected_missed_tp_price = last_price
            if not entry_touched and _prev_missed_tp_valid() and detected_missed_tp_dt is None:
                detected_missed_tp_dt = previous_missed_tp_dt
                detected_missed_tp_price = previous_missed_tp_price or tp
            if bep_price is not None and last_price <= bep_price and entry_touched:
                return {
                    "new_status": "BEP",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if last_price <= sl and entry_touched:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if last_price >= tp and entry_touched:
                return {
                    "new_status": "HIT_TP",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
        elif direction == "SHORT":
            sl_before_entry = last_price >= sl and not entry_touched and detected_entry_dt is None
            if sl_before_entry:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": None,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if not entry_touched and last_price >= entry:
                entry_touched = True
                detected_entry_dt = detected_entry_dt or current_time
            if not entry_touched and last_price <= tp and detected_missed_tp_dt is None:
                detected_missed_tp_dt = current_time
                detected_missed_tp_price = last_price
            if not entry_touched and _prev_missed_tp_valid() and detected_missed_tp_dt is None:
                detected_missed_tp_dt = previous_missed_tp_dt
                detected_missed_tp_price = previous_missed_tp_price or tp
            if bep_price is not None and last_price >= bep_price and entry_touched:
                return {
                    "new_status": "BEP",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if last_price >= sl and entry_touched:
                return {
                    "new_status": "HIT_SL",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }
            if last_price <= tp and entry_touched:
                return {
                    "new_status": "HIT_TP",
                    "resolved_price": last_price,
                    "resolved_dt": current_time,
                    "entry_hit_dt": detected_entry_dt,
                    "missed_tp_dt": detected_missed_tp_dt,
                    "missed_tp_price": detected_missed_tp_price,
                }

    if setup.expires_at:
        exp_ts = _to_utc_ts(setup.expires_at)
        now_ts = _to_utc_ts(current_time)
        if now_ts >= exp_ts:
            return {
                "new_status": "EXPIRED",
                "resolved_price": last_price,
                "resolved_dt": current_time,
                "entry_hit_dt": detected_entry_dt,
                "missed_tp_dt": detected_missed_tp_dt,
                "missed_tp_price": detected_missed_tp_price,
            }

    if setup.status == "OPEN" and entry_touched:
        return {
            "new_status": "ENTRY_HIT",
            "resolved_price": None,
            "resolved_dt": None,
            "entry_hit_dt": detected_entry_dt or current_time,
            "missed_tp_dt": detected_missed_tp_dt,
            "missed_tp_price": detected_missed_tp_price,
        }

    return {
        "new_status": None,
        "resolved_price": None,
        "resolved_dt": None,
        "entry_hit_dt": detected_entry_dt,
        "missed_tp_dt": detected_missed_tp_dt,
        "missed_tp_price": detected_missed_tp_price,
    }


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


async def check_open_setups(db: Session, mexc_client: MexcPublicClient) -> dict[str, int]:
    """Evaluate all OPEN, ENTRY_HIT, EXTENDED, and MANUAL_TAKEN setups against live MEXC market data."""
    open_setups = (
        db.query(TradeSetup)
        .filter(TradeSetup.status.in_(["OPEN", "ENTRY_HIT", "MANUAL_TAKEN", "EXTENDED"]))
        .all()
    )
    if not open_setups:
        return {"checked": 0, "entry_hit": 0, "hit_tp": 0, "hit_sl": 0, "hit_bep": 0, "expired": 0}

    tickers = await mexc_client.get_all_tickers()
    now = utcnow()

    oldest_by_symbol: dict[str, datetime] = {}
    for setup in open_setups:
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

    stats = {"checked": len(open_setups), "entry_hit": 0, "hit_tp": 0, "hit_sl": 0, "hit_bep": 0, "expired": 0}

    for setup in open_setups:
        ticker = tickers.get(setup.symbol, {})
        last_price = float(ticker["lastPrice"]) if ticker.get("lastPrice") else None
        candles = kline_map.get(setup.symbol, [])

        trace = evaluate_setup_trace(
            setup=setup,
            last_price=last_price,
            candles_since_open=candles,
            now=now,
            candle_interval=interval_by_symbol.get(setup.symbol, "Min1"),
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
            _append_setup_history(
                setup,
                event="ENTRY_HIT",
                status="EXTENDED" if setup.status == "EXTENDED" else "ENTRY_HIT",
                price=float(setup.entry_price),
                note=f"Harga menyentuh Entry ({setup.entry_type})",
                at_dt=trace["entry_hit_dt"],
            )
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
    return stats
