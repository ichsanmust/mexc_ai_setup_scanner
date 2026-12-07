"""Periodic MEXC vs Local DB Reconciler with Orphan Detection and Exchange-Side Hard SL Protection."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..core.runtime_settings import resolve_runtime_settings
from ..models import OrderExecution, utcnow
from ..scanner.mexc_private import MexcPrivateClient

log = logging.getLogger(__name__)


@dataclass
class ReconciliationReport:
    """Structured summary of a DB vs MEXC Futures reconciliation pass."""

    checked_at: datetime
    mexc_open_count: int = 0
    local_open_count: int = 0
    closed_locally_synced: list[dict[str, Any]] = field(default_factory=list)
    orphan_exchange_positions: list[dict[str, Any]] = field(default_factory=list)
    missing_hard_sl: list[dict[str, Any]] = field(default_factory=list)
    repaired_hard_sl: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at.isoformat(),
            "mexc_open_count": self.mexc_open_count,
            "local_open_count": self.local_open_count,
            "closed_locally_synced": self.closed_locally_synced,
            "orphan_exchange_positions": self.orphan_exchange_positions,
            "missing_hard_sl": self.missing_hard_sl,
            "repaired_hard_sl": self.repaired_hard_sl,
            "errors": self.errors,
            "healthy": (
                not self.errors
                and not self.orphan_exchange_positions
                and not self.missing_hard_sl
            ),
        }


def _norm_pos_direction(position_type: Any) -> str:
    try:
        pt = int(position_type)
        return "SHORT" if pt == 2 else "LONG"
    except (TypeError, ValueError):
        s = str(position_type or "").upper()
        return "SHORT" if "SHORT" in s else "LONG"


def _order_direction(order: OrderExecution) -> str:
    return "SHORT" if "SHORT" in str(order.side or "").upper() else "LONG"


async def reconcile_mexc_positions(
    db: Session,
    *,
    private_client: Optional[MexcPrivateClient] = None,
    auto_repair_hard_sl: bool = False,
    now: Optional[datetime] = None,
) -> ReconciliationReport:
    """Reconcile local `OrderExecution` rows against actual open positions & stop orders on MEXC.

    Detects:
    1. Positions closed manually on MEXC (or liquidated/SL hit) -> syncs local DB to `CLOSED`.
    2. Orphan positions on MEXC not tracked in local DB -> reports warning for operator/alerting.
    3. Open positions without an active exchange-side Hard SL -> reports and optionally repairs SL.
    """
    ref_now = now or utcnow()
    report = ReconciliationReport(checked_at=ref_now)

    own_client = False
    if private_client is None:
        rt_cfg = resolve_runtime_settings(db)
        if not rt_cfg.get("mexc_private_enabled") or not rt_cfg.get("mexc_api_key") or not rt_cfg.get("mexc_api_secret"):
            report.errors.append("MEXC Private API tidak aktif atau kredensial belum diisi.")
            return report
        private_client = MexcPrivateClient(
            api_key=rt_cfg["mexc_api_key"],
            api_secret=rt_cfg["mexc_api_secret"],
            base_url=rt_cfg["mexc_base_url"],
            proxy_url=rt_cfg.get("mexc_proxy_url") or None,
        )
        own_client = True

    try:
        mexc_positions = await private_client.get_open_positions()
    except Exception as exc:
        report.errors.append(f"Gagal membaca open positions MEXC: {str(exc)[:200]}")
        if own_client and hasattr(private_client, "close"):
            try:
                await private_client.close()
            except Exception:
                pass
        return report

    # Map MEXC open positions by (symbol, direction)
    mexc_map: dict[tuple[str, str], dict[str, Any]] = {}
    for mp in mexc_positions or []:
        if not isinstance(mp, dict):
            continue
        hold_vol = float(mp.get("holdVol") or 0.0)
        if hold_vol <= 0:
            continue
        sym = str(mp.get("symbol") or "").strip().upper()
        direction = _norm_pos_direction(mp.get("positionType"))
        if sym:
            mexc_map[(sym, direction)] = mp

    report.mexc_open_count = len(mexc_map)

    # Fetch active TP/SL stop orders per open symbol on MEXC
    mexc_stop_orders: list[dict[str, Any]] = []
    for open_sym in sorted({sym for (sym, _) in mexc_map.keys()}):
        try:
            so_list = await private_client.get_stop_orders(open_sym)
            if isinstance(so_list, list):
                mexc_stop_orders.extend(so_list)
        except Exception as so_exc:
            report.errors.append(f"Gagal membaca stop orders {open_sym}: {str(so_exc)[:150]}")

    # Map active stop orders that have a stopLossPrice by symbol
    symbols_with_hard_sl: set[str] = set()
    for so in mexc_stop_orders or []:
        if not isinstance(so, dict):
            continue
        sym = str(so.get("symbol") or "").strip().upper()
        sl_px = so.get("stopLossPrice")
        try:
            has_sl = sl_px is not None and float(sl_px) > 0
        except (TypeError, ValueError):
            has_sl = False
        if sym and has_sl:
            symbols_with_hard_sl.add(sym)

    # Fetch local open OrderExecution rows
    local_open = (
        db.query(OrderExecution)
        .filter(OrderExecution.status.in_(("FILLED", "PARTIAL")))
        .all()
    )
    report.local_open_count = len(local_open)
    local_keys: set[tuple[str, str]] = set()

    for order in local_open:
        key = (str(order.symbol or "").upper(), _order_direction(order))
        local_keys.add(key)

        if key not in mexc_map:
            # Position no longer exists on MEXC -> sync local DB to CLOSED
            order.status = "CLOSED"
            order.close_reason = order.close_reason or "EXCHANGE_CLOSED_SYNC"
            order.closed_at = order.closed_at or ref_now
            order.updated_at = ref_now
            db.add(order)
            report.closed_locally_synced.append(
                {
                    "order_id": order.id,
                    "symbol": order.symbol,
                    "direction": key[1],
                    "reason": "Tidak ditemukan di open positions MEXC; disinkronkan ke CLOSED",
                }
            )
            continue

        # Position is open on both MEXC and DB -> verify exchange-side Hard SL!
        sym = key[0]
        if sym not in symbols_with_hard_sl:
            missing_entry = {
                "order_id": order.id,
                "symbol": sym,
                "direction": key[1],
                "expected_stop_loss": float(order.stop_loss or 0.0),
            }
            repaired = False
            if auto_repair_hard_sl and order.mexc_stop_order_id and float(order.stop_loss or 0.0) > 0:
                try:
                    await private_client.change_stop_order_price(
                        stop_order_id=str(order.mexc_stop_order_id),
                        stop_loss_price=float(order.stop_loss),
                        take_profit_price=float(order.take_profit) if order.take_profit else None,
                    )
                    repaired = True
                    report.repaired_hard_sl.append(missing_entry)
                except Exception as rep_exc:
                    report.errors.append(f"Gagal repair hard SL untuk {sym}: {str(rep_exc)[:150]}")
            if not repaired:
                report.missing_hard_sl.append(missing_entry)

    # Detect orphan positions on MEXC not present in local DB
    for (sym, direction), mp in mexc_map.items():
        if (sym, direction) not in local_keys:
            report.orphan_exchange_positions.append(
                {
                    "symbol": sym,
                    "direction": direction,
                    "hold_vol": float(mp.get("holdVol") or 0.0),
                    "open_avg_price": float(mp.get("openAvgPrice") or 0.0),
                    "has_hard_sl": sym in symbols_with_hard_sl,
                }
            )

    if report.closed_locally_synced:
        db.commit()

    if own_client and hasattr(private_client, "close"):
        try:
            await private_client.close()
        except Exception:
            pass

    return report
