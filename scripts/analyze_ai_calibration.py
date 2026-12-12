"""Read-only calibration check: Entry Agent confidence vs realized R of approved paper trades.

Usage (from project root):
    .venv/bin/python -m scripts.analyze_ai_calibration

Joins ai_decision_logs (ENTRY, OPEN_ORDER, EXECUTED) with CLOSED paper positions by setup_id.
Nothing is written to the database.
"""

from __future__ import annotations

from typing import Iterable, Optional

BUCKETS: list[tuple[float, float]] = [(0, 70), (70, 75), (75, 80), (80, 85), (85, 101)]


def bucketize(rows: Iterable[tuple[float, float]]) -> list[dict[str, object]]:
    """rows = (confidence, realized_r). Returns per-bucket count, win rate and average R."""
    rows = list(rows)
    out: list[dict[str, object]] = []
    for lo, hi in BUCKETS:
        rs = [r for c, r in rows if lo <= c < hi]
        n = len(rs)
        out.append(
            {
                "bucket": f"{lo:g}-{min(hi, 100):g}",
                "n": n,
                "win_rate_pct": round(100.0 * sum(1 for r in rs if r > 0) / n, 1) if n else None,
                "avg_r": round(sum(rs) / n, 3) if n else None,
            }
        )
    return out


def correlation(rows: Iterable[tuple[float, float]]) -> Optional[float]:
    """Pearson correlation between confidence and R; None if undefined (fewer than 3 rows or zero variance)."""
    xs = [float(c) for c, _ in rows]
    ys = [float(r) for _, r in rows]
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return round(sxy / (sxx * syy) ** 0.5, 3)


def load_rows(db) -> list[tuple[float, float]]:
    from app.models import AIDecisionLog, PaperPosition

    rows = (
        db.query(AIDecisionLog.confidence, PaperPosition.realized_pnl_usdt, PaperPosition.risk_usdt)
        .join(PaperPosition, PaperPosition.setup_id == AIDecisionLog.setup_id)
        .filter(
            AIDecisionLog.decision_type == "ENTRY",
            AIDecisionLog.ai_action == "OPEN_ORDER",
            AIDecisionLog.execution_status == "EXECUTED",
            PaperPosition.status == "CLOSED",
        )
        .all()
    )
    out: list[tuple[float, float]] = []
    for conf, pnl, risk in rows:
        if conf is None or not risk:
            continue
        out.append((float(conf), float(pnl or 0.0) / float(risk)))
    return out


def main() -> int:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        rows = load_rows(db)
    finally:
        db.close()
    print(f"Approved & closed paper trades: {len(rows)}")
    for b in bucketize(rows):
        print(f"  conf {b['bucket']:>7}: n={b['n']:3d} win={b['win_rate_pct']}% avgR={b['avg_r']}")
    print(f"  correlation(confidence, R) = {correlation(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
