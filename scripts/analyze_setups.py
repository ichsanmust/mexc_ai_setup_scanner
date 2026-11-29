"""Read-only analysis of trade_setups outcomes, grouped by strategy and DSS cross state.

Usage (from project root):
    .venv/bin/python -m scripts.analyze_setups --start 2026-11-26 --end 2026-11-29
    .venv/bin/python -m scripts.analyze_setups --start 2026-11-26 --end 2026-11-29 --csv out.csv

Win rate = HIT_TP / (HIT_TP + HIT_SL). EXPIRED, OPEN, EXTENDED, BEP, and MANUAL_* are
reported separately and excluded from win rate. Nothing is written to the database.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from app.database import SessionLocal
from app.models import TradeSetup

CLOSED_WIN = {"HIT_TP"}
CLOSED_LOSS = {"HIT_SL"}


def _parse_date(raw: str) -> datetime:
    return datetime.strptime(raw, "%Y-%m-%d")


def _dss_state(snapshot: dict[str, Any]) -> str:
    """Classify the LTF DSS state at setup creation: cross_up / cross_down / none."""
    ltf = snapshot.get("ltf_15m") or {}
    if ltf.get("dss_cross_up"):
        return "cross_up"
    if ltf.get("dss_cross_down"):
        return "cross_down"
    return "none"


def _dss_aligned(decision: str, state: str) -> str:
    if state == "none":
        return "no_cross"
    if decision == "LONG":
        return "aligned" if state == "cross_up" else "against"
    if decision == "SHORT":
        return "aligned" if state == "cross_down" else "against"
    return "unknown"


def _bucket(counter: dict[str, int]) -> tuple[int, int, int, float | None]:
    wins = counter.get("win", 0)
    losses = counter.get("loss", 0)
    other = counter.get("other", 0)
    closed = wins + losses
    rate = round(wins / closed * 100.0, 1) if closed else None
    return wins, losses, other, rate


def _outcome(status: str) -> str:
    if status in CLOSED_WIN:
        return "win"
    if status in CLOSED_LOSS:
        return "loss"
    return "other"


def load_rows(start: datetime, end: datetime) -> list[dict[str, Any]]:
    db = SessionLocal()
    try:
        setups = (
            db.query(TradeSetup)
            .filter(TradeSetup.created_at >= start, TradeSetup.created_at < end)
            .order_by(TradeSetup.created_at.asc())
            .all()
        )
        rows = []
        for s in setups:
            snap = s.features_snapshot or {}
            ltf = snap.get("ltf_15m") or {}
            htf = snap.get("htf_1h") or {}
            dss_state = _dss_state(snap)
            rows.append(
                {
                    "id": s.id,
                    "created_at": s.created_at.isoformat(sep=" ", timespec="minutes"),
                    "symbol": s.symbol,
                    "strategy": s.strategy_used,
                    "decision": s.decision,
                    "confidence": s.confidence,
                    "rr": float(s.risk_reward_ratio or 0),
                    "status": s.status,
                    "outcome": _outcome(s.status),
                    "htf_bias": htf.get("ema_bias"),
                    "htf_structure": htf.get("structure_bias"),
                    "ltf_bias": ltf.get("ema_bias"),
                    "dss_state": dss_state,
                    "dss_vs_direction": _dss_aligned(s.decision, dss_state),
                    "ltf_dss": ltf.get("dss"),
                    "ltf_dss_signal": ltf.get("dss_signal"),
                    "ltf_volume_ratio": ltf.get("volume_ratio"),
                    "ltf_atr_pct": ltf.get("atr_pct"),
                }
            )
        return rows
    finally:
        db.close()


def summarize(rows: list[dict[str, Any]], key_fn) -> list[tuple[str, int, int, int, float | None]]:
    groups: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        k = key_fn(r)
        groups[k][r["outcome"]] += 1
        groups[k]["total"] += 1
    out = []
    for k in sorted(groups):
        wins, losses, other, rate = _bucket(groups[k])
        out.append((k, wins, losses, other, rate))
    return out


def _print_table(title: str, table: list[tuple[str, int, int, int, float | None]]) -> None:
    print(f"\n== {title} ==")
    print(f"{'group':<32}{'win':>6}{'loss':>6}{'other':>7}{'win%':>8}")
    for name, w, l, o, rate in table:
        rate_s = f"{rate:.1f}" if rate is not None else "-"
        print(f"{name:<32}{w:>6}{l:>6}{o:>7}{rate_s:>8}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", required=True, help="YYYY-MM-DD (inclusive, UTC, based on created_at)")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD (exclusive)")
    parser.add_argument("--csv", help="Optional path to write per-setup rows as CSV")
    args = parser.parse_args(argv)

    start = _parse_date(args.start)
    end = _parse_date(args.end) + timedelta(days=0)
    rows = load_rows(start, end)
    print(f"Setups: {len(rows)} ({args.start} s/d {args.end}, exclusive)")
    if not rows:
        return 0

    _print_table("Per strategy", summarize(rows, lambda r: r["strategy"]))
    _print_table("Per DSS state (LTF, at creation)", summarize(rows, lambda r: r["dss_state"]))
    _print_table(
        "DSS vs direction (LONG/SHORT)",
        summarize(rows, lambda r: f"{r['decision']} | {r['dss_vs_direction']}"),
    )
    _print_table(
        "Strategy x DSS vs direction",
        summarize(rows, lambda r: f"{r['strategy']} | {r['dss_vs_direction']}"),
    )
    _print_table("Per HTF bias", summarize(rows, lambda r: str(r["htf_bias"])))
    _print_table(
        "Per confidence band",
        summarize(
            rows,
            lambda r: (
                "<80" if (r["confidence"] or 0) < 80 else "80-89" if (r["confidence"] or 0) < 90 else "90+"
            ),
        ),
    )

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nCSV ditulis: {args.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
