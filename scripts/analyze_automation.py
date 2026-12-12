"""Read-only audit of AI Automation (PAPER): does the Entry Agent / Position Manager add value over the scanner?

Replays on real 5m candles (MEXC public klines, or Gate.io as cross-check):
  1. Entry Agent  : setups APPROVED vs SKIPPED (LLM) vs rejected by the Risk Engine, all setups and the subset that
                    passes today's scanner rules (Router strategy + BTC SOFT alignment + BTC Intraday Gate).
  2. Position Mgr : actual R of each closed paper position vs holding to the initial SL / TP (TP capped at --tp-cap R),
                    split by the actions the manager took (MOVE_SL to BEP / profit lock / loss zone, PARTIAL_CLOSE, ...).
  3. Watch-list   : cancelled LIMIT orders per trigger (what if left open) and BTC_SHOCK on open positions
                    (close at the trigger price vs hold).
  4. Go/No-Go     : closed paper trades and profit factor in R (target: 50+ trades, PF > 1.2).

Usage (from project root):
    .venv/bin/python -m scripts.analyze_automation --start 2026-12-12
    .venv/bin/python -m scripts.analyze_automation --start 2026-12-07 --end 2026-12-12 --source gate

Nothing is written to the database. Candles come from public market-data endpoints only. R values exclude fees
(actual R adds fees back) so actual and hold are compared on the same basis.
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import sys
import time
from typing import Any, Iterable, Optional

import httpx

from scripts.replay_setups import replay_setup, summarize

CANDLE_SEC = 300
MAX_HOLD_AFTER_FILL_SEC = 48 * 3600
ROUTER_STRATEGIES = {"TREND_PULLBACK", "INTRADAY_BREAKOUT_RETEST", "SWING_TREND_PULLBACK"}
GATE_EXEMPT_STRATEGIES = {"SWING_CONTRARIAN_SQUEEZE", "SCALP_LIQUIDITY_SWEEP_REVERSAL", "MEAN_REVERSION_SCALP"}
BEP_ZONE_MAX_LOCK_R = 0.25


def _ts(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


# ---------------------------------------------------------------- pure helpers (unit-tested)


def entry_group(last_log: dict[str, Any]) -> str:
    """APPROVE (executed) / SKIP_LLM / SKIP_FAILSAFE / RISK_REJECT from the setup's last ENTRY decision log."""
    action = str(last_log.get("action") or "").upper()
    status = str(last_log.get("status") or "").upper()
    if action == "SKIP":
        return "SKIP_FAILSAFE" if str(last_log.get("reasoning") or "").startswith("Fail-safe") else "SKIP_LLM"
    if status in ("EXECUTED", "PENDING_APPROVAL"):
        return "APPROVE"
    return "RISK_REJECT"


def sl_lock_r(direction: str, entry: float, initial_sl: float, new_sl: float) -> Optional[float]:
    """R locked by a stop relative to entry (initial risk = 1R): 0 = BEP, negative = loss zone."""
    risk = abs(entry - initial_sl)
    if risk <= 0:
        return None
    move = (new_sl - entry) if str(direction).upper() == "LONG" else (entry - new_sl)
    return move / risk


def classify_move_sl(direction: str, entry: float, initial_sl: float, new_sl: float) -> str:
    """MOVE_SL_LOSS (< -0.05R), MOVE_SL_BEP (up to BEP_ZONE_MAX_LOCK_R) or MOVE_SL_PROFIT."""
    lock = sl_lock_r(direction, entry, initial_sl, new_sl)
    if lock is None:
        return "MOVE_SL_UNKNOWN"
    if lock < -0.05:
        return "MOVE_SL_LOSS"
    if lock <= BEP_ZONE_MAX_LOCK_R:
        return "MOVE_SL_BEP"
    return "MOVE_SL_PROFIT"


def capped_tp(direction: str, entry: float, sl: float, tp: float, cap_r: Optional[float]) -> float:
    risk = abs(entry - sl)
    if not cap_r or risk <= 0 or abs(tp - entry) / risk <= cap_r:
        return tp
    return entry + cap_r * risk if str(direction).upper() == "LONG" else entry - cap_r * risk


def hold_outcome(
    candles: list[dict[str, Any]],
    *,
    direction: str,
    entry: float,
    stop_loss: float,
    take_profit: float,
    start_ts: int,
    need_fill: bool = False,
    expires_ts: Optional[int] = None,
) -> tuple[str, float]:
    """Hold from start_ts until SL / TP (same candle = SL) / 48h timeout. need_fill=True waits for the LIMIT first."""
    is_long = str(direction).upper() == "LONG"
    risk = abs(entry - stop_loss)
    if not candles or risk <= 0:
        return ("NO_DATA", 0.0)
    filled: Optional[int] = None if need_fill else start_ts
    last = entry
    for c in candles:
        t = int(c["time"])
        if t + CANDLE_SEC <= start_ts:
            continue
        hi, lo, last = float(c["high"]), float(c["low"]), float(c["close"])
        if filled is None:
            if expires_ts is not None and t > expires_ts:
                return ("NO_FILL", 0.0)
            if (lo <= entry) if is_long else (hi >= entry):
                filled = t
            else:
                continue
        if (lo <= stop_loss) if is_long else (hi >= stop_loss):
            return ("SL", -1.0)
        if (hi >= take_profit) if is_long else (lo <= take_profit):
            return ("TP", round(abs(take_profit - entry) / risk, 3))
        if t - filled > MAX_HOLD_AFTER_FILL_SEC:
            return ("TIMEOUT", round(((last - entry) if is_long else (entry - last)) / risk, 3))
    if filled is None:
        return ("NO_FILL", 0.0)
    return ("OPEN", round(((last - entry) if is_long else (entry - last)) / risk, 3))


def profit_factor(values: Iterable[float]) -> float:
    vals = list(values)
    gw = sum(v for v in vals if v > 0)
    gl = -sum(v for v in vals if v < 0)
    if gl <= 0:
        return float("inf") if gw > 0 else 0.0
    return round(gw / gl, 2)


def go_no_go(closed_r: list[float], *, min_trades: int = 50, min_pf: float = 1.2) -> dict[str, Any]:
    """Paper Go/No-Go gate from the plan: 50+ closed trades and profit factor (in R) > 1.2."""
    pf = profit_factor(closed_r)
    n = len(closed_r)
    return {
        "closed_trades": n,
        "pf_r": pf,
        "sum_r": round(sum(closed_r), 2),
        "enough_trades": n >= min_trades,
        "pf_ok": pf > min_pf,
        "go": n >= min_trades and pf > min_pf,
    }


# ---------------------------------------------------------------- data loading


def load_data(start: datetime, end: datetime) -> dict[str, Any]:
    from app.core.market_mover import detect_btc_intraday_reversal
    from app.core.runtime_settings import resolve_runtime_settings
    from app.database import SessionLocal
    from app.models import AIDecisionLog, PaperOrder, PaperPosition, TradeSetup
    from app.scanner.features import btc_alignment_for

    db = SessionLocal()
    try:
        rt = resolve_runtime_settings(db)
        neutral_min = int(rt.get("btc_alignment_neutral_min_confidence", 0) or 0)
        gate_thr = float(rt.get("btc_reversal_gate_pct_threshold", 1.0) or 1.0)
        setups: dict[int, dict[str, Any]] = {}
        for s in db.query(TradeSetup).filter(TradeSetup.created_at >= start, TradeSetup.created_at < end).all():
            snap = s.features_snapshot if isinstance(s.features_snapshot, dict) else json.loads(s.features_snapshot or "{}")
            btc = (snap.get("market_context") or {}).get("btc") or {}
            align = btc_alignment_for(s.decision, (btc.get("htf") or {}).get("ema_bias"))
            gate_hit = False
            if btc.get("ltf") and s.strategy_used not in GATE_EXEMPT_STRATEGIES:
                try:
                    rev = detect_btc_intraday_reversal(btc.get("ltf"), btc.get("htf"), pct_threshold=gate_thr).get("direction")
                    gate_hit = (s.decision == "SHORT" and rev == "UP") or (s.decision == "LONG" and rev == "DOWN")
                except Exception:
                    gate_hit = False
            align_ok = align == "ALIGNED" or (align in ("NEUTRAL", "UNKNOWN") and int(s.confidence or 0) >= neutral_min)
            setups[s.id] = {
                "id": s.id, "symbol": s.symbol, "strategy": s.strategy_used, "decision": s.decision,
                "entry_type": s.entry_type, "entry_price": float(s.entry_price), "stop_loss": float(s.stop_loss),
                "take_profit": float(s.take_profit), "created_at": s.created_at, "expires_at": s.expires_at,
                "new_rules": s.strategy_used in ROUTER_STRATEGIES and align_ok and not gate_hit,
            }
        ids = list(setups)
        entry_logs: dict[int, dict[str, Any]] = {}
        pm_logs: list[dict[str, Any]] = []
        if ids:
            for log in (
                db.query(AIDecisionLog)
                .filter(AIDecisionLog.decision_type == "ENTRY", AIDecisionLog.setup_id.in_(ids))
                .order_by(AIDecisionLog.id.asc())
                .all()
            ):
                entry_logs[log.setup_id] = {"action": log.ai_action, "status": log.execution_status, "reasoning": log.reasoning or ""}
        positions = []
        orders: dict[int, list[dict[str, Any]]] = defaultdict(list)
        pos_rows = db.query(PaperPosition).filter(PaperPosition.setup_id.in_(ids)).all() if ids else []
        for p in pos_rows:
            positions.append(
                {
                    "id": p.id, "setup_id": p.setup_id, "symbol": p.symbol, "direction": p.direction,
                    "status": p.status, "close_reason": p.close_reason,
                    "entry": float(p.avg_entry_price or p.requested_entry_price),
                    "requested_entry": float(p.requested_entry_price), "initial_sl": float(p.initial_stop_loss),
                    "risk_usdt": float(p.risk_usdt or 0), "pnl_usdt": float(p.realized_pnl_usdt or 0),
                    "fee_usdt": float(p.total_fee_usdt or 0), "opened_at": p.opened_at, "closed_at": p.closed_at,
                    "created_at": p.created_at,
                }
            )
        pos_ids = [p["id"] for p in positions]
        if pos_ids:
            for o in db.query(PaperOrder).filter(PaperOrder.position_id.in_(pos_ids)).order_by(PaperOrder.id.asc()).all():
                orders[o.position_id].append(
                    {"action": o.action, "price": float(o.requested_price or 0), "notes": o.notes or ""}
                )
            keys = [f"paper:{i}" for i in pos_ids]
            for log in (
                db.query(AIDecisionLog)
                .filter(AIDecisionLog.decision_type == "POSITION_MGMT", AIDecisionLog.position_id.in_(keys))
                .order_by(AIDecisionLog.id.asc())
                .all()
            ):
                snap = log.input_snapshot_json if isinstance(log.input_snapshot_json, dict) else {}
                pm_logs.append(
                    {
                        "position_id": int(str(log.position_id).split(":")[1]), "action": log.ai_action,
                        "status": log.execution_status, "trigger": (snap.get("trigger") or {}).get("trigger_type"),
                        "position": snap.get("position") or {},
                    }
                )
        return {"setups": setups, "entry_logs": entry_logs, "positions": positions, "orders": orders,
                "pm_logs": pm_logs, "mexc_base_url": rt.get("mexc_base_url") or "https://contract.mexc.com"}
    finally:
        db.close()


async def fetch_symbol_candles(ranges: dict[str, tuple[int, int]], source: str, mexc_base: str) -> dict[str, list]:
    """5m candles per symbol over [start, end] with paging and retries (public endpoints only)."""
    out: dict[str, list] = {}
    sem = asyncio.Semaphore(2)
    async with httpx.AsyncClient(timeout=30) as client:

        async def page(sym: str, a: int, b: int) -> list[dict[str, Any]]:
            rows: dict[int, dict[str, Any]] = {}
            t = a
            while t < b:
                e = min(b, t + 1900 * CANDLE_SEC)
                for _attempt in range(6):
                    try:
                        if source == "gate":
                            r = await client.get(
                                "https://api.gateio.ws/api/v4/futures/usdt/candlesticks",
                                params={"contract": sym, "interval": "5m", "from": t, "to": e},
                            )
                            data = r.json() if r.status_code == 200 else []
                            for x in data:
                                rows[int(x["t"])] = {"time": int(x["t"]), "high": float(x["h"]), "low": float(x["l"]), "close": float(x["c"])}
                            break
                        r = await client.get(
                            f"{mexc_base.rstrip('/')}/api/v1/contract/kline/{sym}",
                            params={"interval": "Min5", "start": t, "end": e},
                        )
                        d = (r.json() or {}).get("data") or {}
                        if isinstance(d, dict) and d.get("time"):
                            for i, ts_ in enumerate(d["time"]):
                                rows[int(ts_)] = {"time": int(ts_), "high": float(d["high"][i]), "low": float(d["low"][i]), "close": float(d["close"][i])}
                            break
                    except Exception:
                        pass
                    await asyncio.sleep(2)
                await asyncio.sleep(0.3)
                t = e
            return [rows[k] for k in sorted(rows)]

        async def one(sym: str) -> None:
            async with sem:
                out[sym] = await page(sym, *ranges[sym])

        await asyncio.gather(*(one(s) for s in ranges))
    return out


# ---------------------------------------------------------------- report


def _line(label: str, rs: list[dict[str, Any]]) -> str:
    s = summarize(rs)
    return (f"  {label:34s} n={s['n']:3d} fill={s['filled']:3d} TP={s['tp']:3d} SL={s['sl']:3d} "
            f"win={s['win_pct']:5.1f}% sumR={s['sum_r']:+7.2f} avgR={s['avg_r']:+.3f} PF={s['pf']}")


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--start", type=str, default=None, help="YYYY-MM-DD (UTC), e.g. start of a new paper epoch")
    ap.add_argument("--end", type=str, default=None, help="YYYY-MM-DD (UTC, exclusive)")
    ap.add_argument("--source", choices=["mexc", "gate"], default="mexc")
    ap.add_argument("--tp-cap", type=float, default=2.0, help="TP cap in R for the hold baseline (0 = original TP)")
    args = ap.parse_args(argv)

    end = datetime.strptime(args.end, "%Y-%m-%d") if args.end else datetime.utcnow()
    start = datetime.strptime(args.start, "%Y-%m-%d") if args.start else end - timedelta(days=args.days)
    data = load_data(start, end)
    setups, positions = data["setups"], data["positions"]
    cap = args.tp_cap or None
    print(f"Audit AI Automation {start:%Y-%m-%d} .. {end:%Y-%m-%d} via {args.source}: "
          f"{len(setups)} setup, {len(data['entry_logs'])} lewat Entry Agent, {len(positions)} posisi paper")
    if not setups:
        return 0

    now = int(time.time())
    ranges: dict[str, tuple[int, int]] = {}
    for s in setups.values():
        a = _ts(s["created_at"]) - 2 * CANDLE_SEC
        b = min(now, a + 80 * 3600)
        lo, hi = ranges.get(s["symbol"], (a, b))
        ranges[s["symbol"]] = (min(lo, a), max(hi, b))
    candles = asyncio.run(fetch_symbol_candles(ranges, args.source, data["mexc_base_url"]))

    # 1. Entry Agent
    print(f"\n== 1. Entry Agent: replay di candle asli (TP <= {cap or 'asli'}R)")
    for title, flt in (("Semua", lambda s: True), ("Lolos aturan scanner sekarang", lambda s: s["new_rules"]),
                       ("Tidak lolos aturan sekarang", lambda s: not s["new_rules"])):
        print(f" -- {title}")
        groups: dict[str, list] = defaultdict(list)
        for sid, log in data["entry_logs"].items():
            s = setups[sid]
            if not flt(s):
                continue
            res = replay_setup(s, candles.get(s["symbol"], []), tp_rr_cap=cap)
            if res["outcome"] != "NO_DATA":
                groups[entry_group(log)].append(res)
        for g in ("APPROVE", "SKIP_LLM", "SKIP_FAILSAFE", "RISK_REJECT"):
            if groups.get(g):
                print(_line(g, groups[g]))

    # 2. Position Manager
    print(f"\n== 2. Position Manager: aktual vs hold sampai SL/TP awal (TP <= {cap or 'asli'}R)")
    closed_rows = []
    for p in positions:
        if p["status"] != "CLOSED" or not p["opened_at"] or p["risk_usdt"] <= 0:
            continue
        s = setups[p["setup_id"]]
        tp = capped_tp(p["direction"], p["entry"], p["initial_sl"], s["take_profit"], cap)
        hold = hold_outcome(candles.get(p["symbol"], []), direction=p["direction"], entry=p["entry"],
                            stop_loss=p["initial_sl"], take_profit=tp, start_ts=_ts(p["opened_at"]))
        tags = set()
        for o in data["orders"].get(p["id"], []):
            if o["action"] == "MOVE_SL" and "Auto SL->BEP" not in o["notes"]:
                tags.add(classify_move_sl(p["direction"], p["entry"], p["initial_sl"], o["price"]))
            elif o["action"] in ("PARTIAL_CLOSE", "CLOSE_NOW"):
                tags.add(o["action"])
        actual = (p["pnl_usdt"] + p["fee_usdt"]) / p["risk_usdt"]
        closed_rows.append({"p": p, "actual": actual, "net_r": p["pnl_usdt"] / p["risk_usdt"], "hold": hold, "tags": tags,
                            "new": s["new_rules"]})

    def pm_line(label: str, rows: list[dict[str, Any]]) -> None:
        rows = [r for r in rows if r["hold"][0] != "NO_DATA"]
        if not rows:
            return
        a = sum(r["actual"] for r in rows)
        h = sum(r["hold"][1] for r in rows)
        print(f"  {label:40s} n={len(rows):3d} aktual={a:+7.2f}R hold={h:+7.2f}R selisih={a - h:+7.2f}R")

    pm_line("Semua closed", closed_rows)
    pm_line("Tanpa aksi PM", [r for r in closed_rows if not r["tags"] and r["p"]["close_reason"] != "MANUAL_CLOSE"])
    pm_line("MOVE_SL ke BEP tanpa partial", [r for r in closed_rows if "MOVE_SL_BEP" in r["tags"] and "PARTIAL_CLOSE" not in r["tags"]])
    for tag in ("MOVE_SL_PROFIT", "MOVE_SL_LOSS", "PARTIAL_CLOSE"):
        pm_line(f"Ada {tag}", [r for r in closed_rows if tag in r["tags"]])
    pm_line("CLOSE_NOW oleh PM (AI_CLOSE)", [r for r in closed_rows if r["p"]["close_reason"] == "AI_CLOSE"])
    pm_line("MANUAL_CLOSE (user)", [r for r in closed_rows if r["p"]["close_reason"] == "MANUAL_CLOSE"])
    pm_line("Lolos aturan scanner sekarang", [r for r in closed_rows if r["new"]])

    # 3. Watch-list (P4): cancels per trigger & BTC_SHOCK on open positions
    print("\n== 3. Pantauan: order dibatalkan (jika dibiarkan) & BTC_SHOCK pada posisi terbuka")
    cancel_trigger: dict[int, str] = {}
    for log in data["pm_logs"]:
        if log["action"] == "CANCEL_ORDER" and log["status"] == "EXECUTED":
            cancel_trigger.setdefault(log["position_id"], log["trigger"] or "-")
    by_trig: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for p in positions:
        if p["status"] != "CANCELED":
            continue
        s = setups[p["setup_id"]]
        tp = capped_tp(p["direction"], p["requested_entry"], p["initial_sl"], s["take_profit"], cap)
        res = hold_outcome(candles.get(p["symbol"], []), direction=p["direction"], entry=p["requested_entry"],
                           stop_loss=p["initial_sl"], take_profit=tp, start_ts=_ts(p["closed_at"] or p["created_at"]),
                           need_fill=True, expires_ts=_ts(s["expires_at"]) if s["expires_at"] else None)
        if res[0] != "NO_DATA":
            by_trig[cancel_trigger.get(p["id"], p["close_reason"] or "-")].append(res)
    for trig, rs in sorted(by_trig.items()):
        outs = defaultdict(int)
        for o, _ in rs:
            outs[o] += 1
        print(f"  CANCEL {trig:24s} n={len(rs):3d} jika dibiarkan={sum(r for _, r in rs):+6.2f}R {dict(outs)} "
              "(positif = pembatalan merugikan)")
    seen: set[int] = set()
    close_sum = hold_sum = 0.0
    n_shock = 0
    closed_by_id = {r["p"]["id"]: r for r in closed_rows}
    for log in data["pm_logs"]:
        pos = log["position"]
        if log["trigger"] != "BTC_SHOCK" or pos.get("order_lifecycle") != "ACTIVE_POSITION" or log["position_id"] in seen:
            continue
        row = closed_by_id.get(log["position_id"])
        if row is None or row["hold"][0] == "NO_DATA":
            continue
        seen.add(log["position_id"])
        e, sl0, cp = float(pos["entry_price"]), float(pos["initial_stop_loss"]), float(pos["current_price"])
        lock = sl_lock_r(row["p"]["direction"], e, sl0, cp)
        close_sum += lock or 0.0
        hold_sum += row["hold"][1]
        n_shock += 1
    if n_shock:
        print(f"  BTC_SHOCK posisi terbuka n={n_shock}: tutup di harga pemicu={close_sum:+.2f}R vs hold={hold_sum:+.2f}R")

    # 4. Go/No-Go
    gng = go_no_go([r["net_r"] for r in closed_rows])
    usd = [r["p"]["pnl_usdt"] for r in closed_rows]
    print("\n== 4. Go/No-Go Paper (syarat: 50+ trade closed & PF > 1.2, diukur dalam R setelah fee)")
    print(f"  closed={gng['closed_trades']} sumR={gng['sum_r']:+.2f} PF(R)={gng['pf_r']} PF(USDT)={profit_factor(usd)} "
          f"-> {'GO' if gng['go'] else 'NO-GO'}"
          f"{'' if gng['enough_trades'] else ' (trade belum cukup)'}{'' if gng['pf_ok'] else ' (PF belum > 1.2)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
