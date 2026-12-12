"""Replay every trade_setup against real 5m candles to measure what the scanner's levels would have done.

Unlike scripts.analyze_setups (which reads tracked statuses), this replays the pure geometry for ALL
setups, including ones the Entry Agent skipped or cancelled (MANUAL_SKIPPED), so the scanner itself can
be judged:  entry fill -> SL or TP first (same candle = SL, conservative), 48h timeout after fill.

Usage (from project root):
    .venv/bin/python -m scripts.replay_setups --days 14
    .venv/bin/python -m scripts.replay_setups --start 2026-12-04 --end 2026-12-12 --csv replay.csv
    .venv/bin/python -m scripts.replay_setups --days 14 --source gate     # if MEXC is blocked locally

Read-only: nothing is written to the database. Candles come from public market-data endpoints only.
Fees are ignored; Gate.io prices are a close proxy for MEXC, not identical.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import sys
import time
from typing import Any, Callable, Optional

import httpx

from app.scanner.features import btc_alignment_for

CANDLE_SEC = 300
MAX_HOLD_AFTER_FILL_SEC = 48 * 3600
LOOKAHEAD_SEC = 72 * 3600


def _ts(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp())


def replay_setup(
    setup: dict[str, Any],
    candles: list[dict[str, Any]],
    *,
    tp_rr_cap: Optional[float] = None,
) -> dict[str, Any]:
    """Replay one setup on 5m candles. Returns outcome (TP/SL/TIMEOUT/OPEN/NO_FILL/NO_DATA), R and MFE in R."""
    if not candles:
        return {"outcome": "NO_DATA", "r": 0.0, "mfe_r": 0.0, "filled": False}
    is_long = setup["decision"] == "LONG"
    entry = float(setup["entry_price"])
    sl = float(setup["stop_loss"])
    tp = float(setup["take_profit"])
    risk = abs(entry - sl)
    if risk <= 0:
        return {"outcome": "NO_DATA", "r": 0.0, "mfe_r": 0.0, "filled": False}
    if tp_rr_cap is not None and tp_rr_cap > 0 and abs(tp - entry) / risk > tp_rr_cap:
        tp = entry + tp_rr_cap * risk if is_long else entry - tp_rr_cap * risk
    created = _ts(setup["created_at"])
    expires = _ts(setup["expires_at"])

    filled_at: Optional[int] = None
    mfe = 0.0
    last_close = entry
    for c in candles:
        t = int(c["time"])
        if t + CANDLE_SEC <= created:
            continue
        hi, lo, last_close = float(c["high"]), float(c["low"]), float(c["close"])
        if filled_at is None:
            if t > expires:
                break
            touched = (lo <= entry) if is_long else (hi >= entry)
            if setup.get("entry_type") == "MARKET" or touched:
                filled_at = t
            else:
                continue
        mfe = max(mfe, ((hi - entry) if is_long else (entry - lo)) / risk)
        if (lo <= sl) if is_long else (hi >= sl):
            return {"outcome": "SL", "r": -1.0, "mfe_r": round(mfe, 3), "filled": True}
        if (hi >= tp) if is_long else (lo <= tp):
            return {"outcome": "TP", "r": round(abs(tp - entry) / risk, 3), "mfe_r": round(mfe, 3), "filled": True}
        if t - filled_at > MAX_HOLD_AFTER_FILL_SEC:
            r = ((last_close - entry) if is_long else (entry - last_close)) / risk
            return {"outcome": "TIMEOUT", "r": round(r, 3), "mfe_r": round(mfe, 3), "filled": True}
    if filled_at is None:
        return {"outcome": "NO_FILL", "r": 0.0, "mfe_r": 0.0, "filled": False}
    r = ((last_close - entry) if is_long else (entry - last_close)) / risk
    return {"outcome": "OPEN", "r": round(r, 3), "mfe_r": round(mfe, 3), "filled": True}


def setup_btc_alignment(features_snapshot: Any, decision: str) -> str:
    """ALIGNED / AGAINST / NEUTRAL / UNKNOWN vs BTC HTF ema_bias stored in the setup's snapshot."""
    snap = features_snapshot if isinstance(features_snapshot, dict) else json.loads(features_snapshot or "{}")
    btc_htf = (((snap.get("market_context") or {}).get("btc") or {}).get("htf") or {}).get("ema_bias")
    return btc_alignment_for(decision, btc_htf)


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate replay results (filled trades only) into win rate, sum/avg R and profit factor."""
    filled = [r for r in results if r["filled"]]
    wins = sum(1 for r in filled if r["outcome"] == "TP")
    losses = sum(1 for r in filled if r["outcome"] == "SL")
    gross_win = sum(r["r"] for r in filled if r["r"] > 0)
    gross_loss = -sum(r["r"] for r in filled if r["r"] < 0)
    return {
        "n": len(results),
        "filled": len(filled),
        "tp": wins,
        "sl": losses,
        "win_pct": round(100.0 * wins / (wins + losses), 1) if (wins + losses) else 0.0,
        "sum_r": round(sum(r["r"] for r in filled), 2),
        "avg_r": round(sum(r["r"] for r in filled) / len(filled), 3) if filled else 0.0,
        "pf": round(gross_win / gross_loss, 2) if gross_loss > 0 else (float("inf") if gross_win > 0 else 0.0),
    }


async def _fetch_mexc(symbol: str, start: int, end: int) -> list[dict[str, Any]]:
    from app.scanner.mexc_public import MexcPublicClient

    async with MexcPublicClient() as mexc:
        return await mexc.get_kline(symbol, interval="Min5", limit=1000, start_ts=start, end_ts=end)


async def _fetch_gate(client: httpx.AsyncClient, symbol: str, start: int, end: int) -> list[dict[str, Any]]:
    resp = await client.get(
        "https://api.gateio.ws/api/v4/futures/usdt/candlesticks",
        params={"contract": symbol, "interval": "5m", "from": start, "to": end},
    )
    if resp.status_code != 200:
        return []
    return [
        {"time": int(x["t"]), "open": float(x["o"]), "high": float(x["h"]), "low": float(x["l"]), "close": float(x["c"])}
        for x in resp.json()
    ]


async def fetch_candles(rows: list[dict[str, Any]], source: str) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    sem = asyncio.Semaphore(4)
    now = int(time.time())
    async with httpx.AsyncClient(timeout=20) as client:

        async def one(r: dict[str, Any]) -> None:
            start = _ts(r["created_at"]) - CANDLE_SEC
            end = min(now, start + LOOKAHEAD_SEC)
            async with sem:
                try:
                    if source == "gate":
                        out[r["id"]] = await _fetch_gate(client, r["symbol"], start, end)
                    else:
                        out[r["id"]] = await _fetch_mexc(r["symbol"], start, end)
                except Exception as exc:  # network/symbol issues -> NO_DATA, keep going
                    print(f"  ! {r['symbol']} #{r['id']}: {exc}", file=sys.stderr)
                    out[r["id"]] = []

        await asyncio.gather(*(one(r) for r in rows))
    return out


def load_setup_rows(start: datetime, end: datetime) -> list[dict[str, Any]]:
    from app.database import SessionLocal
    from app.models import ScanRun, TradeSetup

    db = SessionLocal()
    try:
        q = (
            db.query(TradeSetup, ScanRun.settings_snapshot)
            .outerjoin(ScanRun, ScanRun.id == TradeSetup.scan_run_id)
            .filter(TradeSetup.created_at >= start, TradeSetup.created_at < end)
            .order_by(TradeSetup.id.asc())
        )
        rows = []
        for s, run_snap in q.all():
            run_snap = run_snap if isinstance(run_snap, dict) else json.loads(run_snap or "{}")
            rows.append(
                {
                    "id": s.id,
                    "symbol": s.symbol,
                    "strategy": s.strategy_used,
                    "decision": s.decision,
                    "entry_type": s.entry_type,
                    "entry_price": float(s.entry_price),
                    "stop_loss": float(s.stop_loss),
                    "take_profit": float(s.take_profit),
                    "rr": float(s.risk_reward_ratio or 0),
                    "confidence": s.confidence,
                    "status": s.status,
                    "model": s.llm_model,
                    "mode": run_snap.get("pair_selection_mode"),
                    "created_at": s.created_at,
                    "expires_at": s.expires_at,
                    "btc_alignment": setup_btc_alignment(s.features_snapshot, s.decision),
                }
            )
        return rows
    finally:
        db.close()


def _print_group(title: str, rows: list[dict[str, Any]], results: dict[int, dict[str, Any]], key: Callable) -> None:
    groups: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[key(r)].append(results[r["id"]])
    print(f"\n== {title}")
    for k in sorted(groups, key=str):
        s = summarize(groups[k])
        print(
            f"  {str(k):32s} n={s['n']:3d} fill={s['filled']:3d} TP={s['tp']:3d} SL={s['sl']:3d} "
            f"win={s['win_pct']:5.1f}% sumR={s['sum_r']:+7.2f} avgR={s['avg_r']:+.3f} PF={s['pf']}"
        )


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--start", type=str, default=None, help="YYYY-MM-DD (UTC)")
    ap.add_argument("--end", type=str, default=None, help="YYYY-MM-DD (UTC, exclusive)")
    ap.add_argument("--source", choices=["mexc", "gate"], default="mexc")
    ap.add_argument("--tp-caps", type=str, default="1.5,2.0", help="TP caps in R to compare, e.g. 1.5,2,3")
    ap.add_argument("--csv", type=str, default=None)
    args = ap.parse_args(argv)

    end = datetime.strptime(args.end, "%Y-%m-%d") if args.end else datetime.utcnow()
    start = datetime.strptime(args.start, "%Y-%m-%d") if args.start else end - timedelta(days=args.days)
    rows = load_setup_rows(start, end)
    print(f"Replay {len(rows)} setup ({start:%Y-%m-%d} .. {end:%Y-%m-%d}) via {args.source} 5m candles")
    if not rows:
        return 0
    candles = asyncio.run(fetch_candles(rows, args.source))
    results = {r["id"]: replay_setup(r, candles.get(r["id"], [])) for r in rows}

    overall = summarize(list(results.values()))
    print(f"\nALL: {overall}")
    _print_group("Strategi", rows, results, lambda r: r["strategy"])
    _print_group("Arah", rows, results, lambda r: r["decision"])
    _print_group("Searah BTC HTF", rows, results, lambda r: r["btc_alignment"])
    _print_group("Mode scan", rows, results, lambda r: r["mode"])
    _print_group("Model", rows, results, lambda r: r["model"])
    _print_group("Confidence", rows, results, lambda r: (int(r["confidence"] or 0) // 5) * 5)

    print("\n== Varian TP cap (entry & SL sama)")
    caps = [float(x) for x in args.tp_caps.split(",") if x.strip()]
    for cap in caps:
        res = [replay_setup(r, candles.get(r["id"], []), tp_rr_cap=cap) for r in rows]
        print(f"  TP <= {cap:g}R: {summarize(res)}")

    if args.csv:
        with open(args.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "symbol", "strategy", "decision", "mode", "btc_alignment", "confidence", "rr", "status", "outcome", "r", "mfe_r"])
            for r in rows:
                res = results[r["id"]]
                w.writerow([r["id"], r["symbol"], r["strategy"], r["decision"], r["mode"], r["btc_alignment"],
                            r["confidence"], r["rr"], r["status"], res["outcome"], res["r"], res["mfe_r"]])
        print(f"\nCSV: {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
