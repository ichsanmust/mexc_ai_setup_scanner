"""Read-only historical performance audit of trade_setups with Expectancy (R), Profit Factor,
session/regime/model/confidence breakdowns, and TP50-reversal / missed-TP diagnostics.

Usage (from project root):
    .venv/bin/python -m scripts.analyze_setups
    .venv/bin/python -m scripts.analyze_setups --days 30
    .venv/bin/python -m scripts.analyze_setups --start 2026-11-26 --end 2026-12-03
    .venv/bin/python -m scripts.analyze_setups --start 2026-11-26 --end 2026-12-03 --include-bep --csv out.csv

Nothing is written to the database.
"""

from __future__ import annotations

import argparse
import csv
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import sys
from typing import Any, Callable

from app.database import SessionLocal
from app.models import TradeSetup

CLOSED_WIN = {"HIT_TP", "CLOSED_MANUAL_TP"}
CLOSED_LOSS = {"HIT_SL", "CLOSED_MANUAL_CL"}
CLOSED_BEP = {"BEP"}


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


def _utc_session(dt: datetime | None) -> str:
    if dt is None:
        return "UNKNOWN"
    h = dt.hour
    if 0 <= h < 7:
        return "ASIA (00-07 UTC)"
    if 7 <= h < 13:
        return "LONDON (07-13 UTC)"
    if 13 <= h < 17:
        return "NY_OVERLAP (13-17 UTC)"
    return "NY_LATE (17-24 UTC)"


def _confidence_band(conf: int | None) -> str:
    c = int(conf or 0)
    if c < 75:
        return "<75"
    if c < 80:
        return "75-79"
    if c < 85:
        return "80-84"
    if c < 90:
        return "85-89"
    return "90+"


def _has_entered(s: TradeSetup) -> bool:
    return bool(
        s.entry_hit_at is not None
        or s.manual_action_at is not None
        or s.entry_type == "MARKET"
        or s.status in {"ENTRY_HIT", "MANUAL_TAKEN", "BEP", "CLOSED_MANUAL_TP", "CLOSED_MANUAL_CL"}
    )


def _compute_r_multiple(s: TradeSetup, entered: bool) -> float | None:
    """Compute realized R-multiple for closed entered setups."""
    if not entered:
        return None
    status = (s.status or "").upper()
    if status in CLOSED_BEP:
        return 0.0

    entry = float(s.manual_entry_price if s.manual_entry_price is not None else s.entry_price)
    sl = float(s.stop_loss)
    risk = abs(entry - sl)
    rr = float(s.risk_reward_ratio or 0.0)

    if status == "HIT_TP":
        return round(rr, 4) if rr > 0 else None
    if status == "HIT_SL":
        return -1.0

    if status in {"CLOSED_MANUAL_TP", "CLOSED_MANUAL_CL"}:
        if s.resolved_price is not None and risk > 0:
            res = float(s.resolved_price)
            signed = (res - entry) if (s.decision or "LONG").upper() != "SHORT" else (entry - res)
            return round(signed / risk, 4)
        return round(rr, 4) if status == "CLOSED_MANUAL_TP" else -1.0
    return None


def _outcome(status: str, entered: bool) -> str:
    st = (status or "").upper()
    if not entered:
        if st == "HIT_SL":
            return "sl_no_entry"
        if st == "HIT_TP":
            return "tp_no_entry"
        return "other"
    if st in CLOSED_WIN:
        return "win"
    if st in CLOSED_LOSS:
        return "loss"
    if st in CLOSED_BEP:
        return "bep"
    return "other"


def extract_setup_row(s: TradeSetup) -> dict[str, Any]:
    """Convert a TradeSetup ORM row into a flat analytics dict."""
    snap = s.features_snapshot if isinstance(s.features_snapshot, dict) else {}
    ltf = snap.get("ltf_15m") or {}
    htf = snap.get("htf_1h") or {}
    dss_state = _dss_state(snap)
    entered = _has_entered(s)
    outcome = _outcome(s.status, entered)
    r_mult = _compute_r_multiple(s, entered)
    return {
        "id": s.id,
        "created_at": s.created_at.isoformat(sep=" ", timespec="minutes") if s.created_at else "",
        "session_utc": _utc_session(s.created_at),
        "symbol": s.symbol,
        "strategy": s.strategy_used,
        "decision": s.decision,
        "market_regime": s.market_regime or "UNKNOWN",
        "entry_type": s.entry_type or "UNKNOWN",
        "llm_model": s.llm_model or "UNKNOWN",
        "confidence": s.confidence,
        "rr": float(s.risk_reward_ratio or 0),
        "status": s.status,
        "entered": entered,
        "outcome": outcome,
        "r_multiple": r_mult,
        "tp50_hit": s.tp50_hit_at is not None,
        "missed_tp": s.missed_tp_at is not None,
        "htf_bias": htf.get("ema_bias") or "UNKNOWN",
        "htf_structure": htf.get("structure_bias") or "UNKNOWN",
        "ltf_bias": ltf.get("ema_bias") or "UNKNOWN",
        "dss_state": dss_state,
        "dss_vs_direction": _dss_aligned(s.decision, dss_state),
        "ltf_dss": ltf.get("dss"),
        "ltf_dss_signal": ltf.get("dss_signal"),
        "ltf_volume_ratio": ltf.get("volume_ratio"),
        "ltf_atr_pct": ltf.get("atr_pct"),
    }


def load_rows(start: datetime | None = None, end: datetime | None = None, db=None) -> list[dict[str, Any]]:
    own_db = db is None
    session = SessionLocal() if own_db else db
    try:
        q = session.query(TradeSetup)
        if start is not None:
            q = q.filter(TradeSetup.created_at >= start)
        if end is not None:
            q = q.filter(TradeSetup.created_at < end)
        setups = q.order_by(TradeSetup.created_at.asc()).all()
        return [extract_setup_row(s) for s in setups]
    finally:
        if own_db:
            session.close()


def compute_group_stats(rows: list[dict[str, Any]], include_bep: bool = False) -> dict[str, Any]:
    """Compute win/loss/bep, win rate, total R, expectancy R, and profit factor for a set of rows."""
    wins = sum(1 for r in rows if r["outcome"] == "win")
    losses = sum(1 for r in rows if r["outcome"] == "loss")
    beps = sum(1 for r in rows if r["outcome"] == "bep")
    sl_no_entry = sum(1 for r in rows if r["outcome"] == "sl_no_entry")
    tp_no_entry = sum(1 for r in rows if r["outcome"] == "tp_no_entry")
    other = len(rows) - wins - losses - beps

    closed_n = wins + losses + (beps if include_bep else 0)
    win_rate = round(wins / closed_n * 100.0, 1) if closed_n > 0 else None

    r_vals: list[float] = []
    gross_win_r = 0.0
    gross_loss_r = 0.0
    for r in rows:
        out = r["outcome"]
        rm = r.get("r_multiple")
        if rm is None:
            continue
        if out == "win" or out == "loss" or (include_bep and out == "bep"):
            r_vals.append(float(rm))
            if rm > 0:
                gross_win_r += float(rm)
            elif rm < 0:
                gross_loss_r += abs(float(rm))

    total_r = round(sum(r_vals), 2) if r_vals else None
    expectancy_r = round(sum(r_vals) / len(r_vals), 3) if r_vals else None
    if gross_loss_r > 0:
        profit_factor: float | None = round(gross_win_r / gross_loss_r, 2)
    elif gross_win_r > 0:
        profit_factor = float("inf")
    else:
        profit_factor = None

    return {
        "total": len(rows),
        "win": wins,
        "loss": losses,
        "bep": beps,
        "other": other,
        "sl_no_entry": sl_no_entry,
        "tp_no_entry": tp_no_entry,
        "closed": closed_n,
        "win_rate": win_rate,
        "total_r": total_r,
        "expectancy_r": expectancy_r,
        "profit_factor": profit_factor,
    }


def summarize_by(
    rows: list[dict[str, Any]],
    key_fn: Callable[[dict[str, Any]], str],
    include_bep: bool = False,
) -> list[tuple[str, dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[str(key_fn(r))].append(r)
    return [(k, compute_group_stats(groups[k], include_bep=include_bep)) for k in sorted(groups)]


def compute_diagnostics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute TP50-hit reversal rate, missed-TP rate, and worst symbols."""
    tp50_rows = [r for r in rows if r["tp50_hit"]]
    tp50_to_sl = [r for r in tp50_rows if r["outcome"] == "loss"]
    tp50_to_tp = [r for r in tp50_rows if r["outcome"] == "win"]
    tp50_to_bep = [r for r in tp50_rows if r["outcome"] == "bep"]
    tp50_closed = len(tp50_to_sl) + len(tp50_to_tp) + len(tp50_to_bep)

    limit_rows = [r for r in rows if r["entry_type"] == "LIMIT"]
    missed_tp_rows = [r for r in rows if r["missed_tp"]]
    sl_no_entry_rows = [r for r in rows if r["outcome"] == "sl_no_entry"]

    by_sym = summarize_by(rows, lambda r: r["symbol"], include_bep=False)
    worst_symbols = [
        (sym, st)
        for sym, st in by_sym
        if st["loss"] >= 2 and st["total_r"] is not None
    ]
    worst_symbols.sort(key=lambda item: (item[1]["total_r"], -item[1]["loss"]))

    return {
        "tp50_total": len(tp50_rows),
        "tp50_to_tp": len(tp50_to_tp),
        "tp50_to_sl": len(tp50_to_sl),
        "tp50_to_bep": len(tp50_to_bep),
        "tp50_reversal_sl_pct": round(len(tp50_to_sl) / tp50_closed * 100.0, 1) if tp50_closed > 0 else None,
        "limit_total": len(limit_rows),
        "missed_tp_total": len(missed_tp_rows),
        "missed_tp_pct_of_limit": round(len(missed_tp_rows) / len(limit_rows) * 100.0, 1) if limit_rows else None,
        "sl_no_entry_total": len(sl_no_entry_rows),
        "worst_symbols": worst_symbols[:10],
    }


def _fmt_num(val: float | None, fmt: str) -> str:
    if val is None:
        return "-"
    if val == float("inf"):
        return "INF"
    return format(val, fmt)


def _print_table(title: str, table: list[tuple[str, dict[str, Any]]]) -> None:
    print(f"\n== {title} ==")
    print(f"{'group':<34}{'win':>5}{'loss':>6}{'bep':>5}{'oth':>5}{'win%':>7}{'totR':>8}{'expR':>8}{'PF':>7}")
    for name, st in table:
        label = name[:33]
        print(
            f"{label:<34}"
            f"{st['win']:>5}"
            f"{st['loss']:>6}"
            f"{st['bep']:>5}"
            f"{st['other']:>5}"
            f"{_fmt_num(st['win_rate'], '.1f'):>7}"
            f"{_fmt_num(st['total_r'], '+.2f'):>8}"
            f"{_fmt_num(st['expectancy_r'], '+.3f'):>8}"
            f"{_fmt_num(st['profit_factor'], '.2f'):>7}"
        )


def build_report(rows: list[dict[str, Any]], include_bep: bool = False) -> dict[str, Any]:
    overall = compute_group_stats(rows, include_bep=include_bep)
    diagnostics = compute_diagnostics(rows)
    return {
        "overall": overall,
        "diagnostics": {
            **{k: v for k, v in diagnostics.items() if k != "worst_symbols"},
            "worst_symbols": [{"symbol": s, **st} for s, st in diagnostics["worst_symbols"]],
        },
        "by_strategy": dict(summarize_by(rows, lambda r: r["strategy"], include_bep=include_bep)),
        "by_regime": dict(summarize_by(rows, lambda r: r["market_regime"], include_bep=include_bep)),
        "by_confidence": dict(summarize_by(rows, lambda r: _confidence_band(r["confidence"]), include_bep=include_bep)),
        "by_session_utc": dict(summarize_by(rows, lambda r: r["session_utc"], include_bep=include_bep)),
        "by_llm_model": dict(summarize_by(rows, lambda r: r["llm_model"], include_bep=include_bep)),
        "by_htf_bias": dict(summarize_by(rows, lambda r: r["htf_bias"], include_bep=include_bep)),
        "by_entry_type": dict(summarize_by(rows, lambda r: r["entry_type"], include_bep=include_bep)),
        "by_dss_vs_direction": dict(
            summarize_by(rows, lambda r: f"{r['decision']} | {r['dss_vs_direction']}", include_bep=include_bep)
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", help="YYYY-MM-DD (inclusive, UTC, based on created_at)")
    parser.add_argument("--end", help="YYYY-MM-DD (exclusive, UTC)")
    parser.add_argument("--days", type=int, help="Analyze the last N days (UTC) if --start is omitted")
    parser.add_argument("--include-bep", action="store_true", help="Include BEP trades in win% and expectancy denominator")
    parser.add_argument("--csv", help="Optional path to write per-setup rows as CSV")
    parser.add_argument("--json", dest="json_out", help="Optional path to write structured summary JSON")
    args = parser.parse_args(argv)

    start = _parse_date(args.start) if args.start else None
    end = _parse_date(args.end) if args.end else None
    if start is None and args.days:
        start = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=int(args.days))

    rows = load_rows(start=start, end=end)
    range_label = (
        f"{start.strftime('%Y-%m-%d')} s/d {end.strftime('%Y-%m-%d') if end else 'sekarang'}"
        if start
        else "SEMUA DATA"
    )
    print(f"Setups: {len(rows)} ({range_label}) | include_bep={args.include_bep}")
    if not rows:
        return 0

    overall = compute_group_stats(rows, include_bep=args.include_bep)
    diag = compute_diagnostics(rows)

    print(
        f"Overall (Entered Closed={overall['closed']}): "
        f"Win={overall['win']} | Loss={overall['loss']} | BEP={overall['bep']} | "
        f"WinRate={_fmt_num(overall['win_rate'], '.1f')}% | "
        f"TotalR={_fmt_num(overall['total_r'], '+.2f')}R | "
        f"Exp={_fmt_num(overall['expectancy_r'], '+.3f')}R | "
        f"PF={_fmt_num(overall['profit_factor'], '.2f')}"
    )
    print(
        f"Diagnostics: TP50-hit={diag['tp50_total']} "
        f"(TP={diag['tp50_to_tp']}, SL={diag['tp50_to_sl']}, BEP={diag['tp50_to_bep']}, "
        f"reversal-to-SL={_fmt_num(diag['tp50_reversal_sl_pct'], '.1f')}%) | "
        f"Missed-TP={diag['missed_tp_total']}/{diag['limit_total']} "
        f"({_fmt_num(diag['missed_tp_pct_of_limit'], '.1f')}% of LIMIT) | "
        f"SL-No-Entry={diag['sl_no_entry_total']}"
    )

    _print_table("Per Strategy", summarize_by(rows, lambda r: r["strategy"], include_bep=args.include_bep))
    _print_table("Per Market Regime", summarize_by(rows, lambda r: r["market_regime"], include_bep=args.include_bep))
    _print_table(
        "Per Confidence Band",
        summarize_by(rows, lambda r: _confidence_band(r["confidence"]), include_bep=args.include_bep),
    )
    _print_table("Per Session (UTC)", summarize_by(rows, lambda r: r["session_utc"], include_bep=args.include_bep))
    _print_table("Per LLM Model", summarize_by(rows, lambda r: r["llm_model"], include_bep=args.include_bep))
    _print_table("Per HTF Bias", summarize_by(rows, lambda r: r["htf_bias"], include_bep=args.include_bep))
    _print_table("Per Entry Type", summarize_by(rows, lambda r: r["entry_type"], include_bep=args.include_bep))
    _print_table(
        "DSS vs Direction",
        summarize_by(rows, lambda r: f"{r['decision']} | {r['dss_vs_direction']}", include_bep=args.include_bep),
    )
    if diag["worst_symbols"]:
        _print_table("Worst Symbols (>=2 losses)", diag["worst_symbols"])

    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nCSV ditulis: {args.csv}")

    if args.json_out:
        report = build_report(rows, include_bep=args.include_bep)
        with open(args.json_out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
        print(f"JSON ditulis: {args.json_out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
