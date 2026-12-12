"""Paper shadow readiness metrics: R-based Go/No-Go, paper epoch, SEMI_AUTO approval rate, LLM token usage.

Read-only over existing tables, except the paper epoch which lives in `app_settings` (no schema change).
PF in USDT is misleading when risk per trade varies (risk 3% -> 1%, losing-streak multiplier), so the
Go/No-Go gate is measured in R: R = realized_pnl_usdt (net of fees) / risk_usdt of the position.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from ..models import AIDecisionLog, AppSetting, PaperPosition, utcnow

PAPER_EPOCH_KEY = "automation_paper_epoch"

# Rollout gates from docs/ai_automation_implementation_plan.md (do not loosen without data)
GO_MIN_CLOSED_TRADES = 50
GO_MIN_PF_R = 1.2
SEMI_LIVE_MIN_APPROVAL_PCT = 80.0
SEMI_LIVE_MIN_DECISIONS = 20

MANUAL_REJECT_PREFIX = "Ditolak manual"
NON_LLM_MODELS = {"deterministic", "kill_switch_guard", "", None}


# ---------------------------------------------------------------- paper epoch


def get_paper_epoch(db: Session) -> dict[str, Any]:
    """Return {"start": datetime|None, "note": str, "set_at": str|None} of the current paper period."""
    row = db.query(AppSetting).filter(AppSetting.key == PAPER_EPOCH_KEY).first()
    empty: dict[str, Any] = {"start": None, "note": "", "set_at": None}
    if row is None or not row.value:
        return empty
    try:
        data = json.loads(row.value)
        start = datetime.fromisoformat(str(data.get("start"))) if data.get("start") else None
        if start is not None and start.tzinfo is not None:
            start = start.replace(tzinfo=None)
        return {"start": start, "note": str(data.get("note") or ""), "set_at": data.get("set_at")}
    except Exception:
        return empty


def set_paper_epoch(db: Session, start: Optional[datetime], note: str = "") -> dict[str, Any]:
    """Start a new paper period (UTC naive) without deleting history; None clears it (all history counts)."""
    if start is not None and start.tzinfo is not None:
        start = start.replace(tzinfo=None)
    payload = {
        "start": start.isoformat() if start else None,
        "note": str(note or "")[:200],
        "set_at": utcnow().isoformat(),
    }
    row = db.query(AppSetting).filter(AppSetting.key == PAPER_EPOCH_KEY).first()
    if row is None:
        row = AppSetting(
            key=PAPER_EPOCH_KEY,
            value=json.dumps(payload),
            description="Awal periode paper AI Automation untuk Go/No-Go (UTC)",
        )
        db.add(row)
    else:
        row.value = json.dumps(payload)
    db.commit()
    return get_paper_epoch(db)


def resolve_since(db: Session, since: Optional[datetime] = None) -> Optional[datetime]:
    if since is not None:
        return since.replace(tzinfo=None) if since.tzinfo is not None else since
    return get_paper_epoch(db)["start"]


# ---------------------------------------------------------------- R statistics


def is_filled(p: PaperPosition) -> bool:
    """A position counts as a trade only when the entry was actually filled (not cancelled while PENDING)."""
    return p.opened_at is not None


def position_r(p: PaperPosition) -> Optional[float]:
    """Net R multiple of a closed, filled position (None when risk is unknown)."""
    if not is_filled(p):
        return None
    try:
        risk = float(p.risk_usdt or 0.0)
        pnl = float(p.realized_pnl_usdt or 0.0)
    except (TypeError, ValueError):
        return None
    if risk <= 0:
        return None
    return round(pnl / risk, 4)


def profit_factor(values: Iterable[float]) -> Optional[float]:
    """Gross wins / gross losses. None when there is no loss yet (undefined), 0.0 when nothing won."""
    vals = list(values)
    gw = sum(v for v in vals if v > 0)
    gl = -sum(v for v in vals if v < 0)
    if gl <= 0:
        return None if gw > 0 else 0.0
    return round(gw / gl, 3)


def r_stats(rs: list[float]) -> dict[str, Any]:
    """Count, winrate, sum/avg R, PF in R, max drawdown in R and longest losing streak (chronological input)."""
    wins = sum(1 for r in rs if r > 0.02)
    losses = sum(1 for r in rs if r < -0.02)
    peak = 0.0
    cum = 0.0
    max_dd = 0.0
    streak = 0
    max_streak = 0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)
        if r < -0.02:
            streak += 1
            max_streak = max(max_streak, streak)
        elif r > 0.02:
            streak = 0
    decided = wins + losses
    return {
        "trades": len(rs),
        "wins": wins,
        "losses": losses,
        "breakeven": len(rs) - decided,
        "winrate_pct": round(wins / decided * 100.0, 2) if decided else 0.0,
        "sum_r": round(sum(rs), 3),
        "avg_r": round(sum(rs) / len(rs), 3) if rs else 0.0,
        "profit_factor_r": profit_factor(rs),
        "max_drawdown_r": round(max_dd, 3),
        "max_losing_streak": max_streak,
    }


def go_no_go(stats: dict[str, Any]) -> dict[str, Any]:
    n = int(stats.get("trades") or 0)
    pf = stats.get("profit_factor_r")
    # PF None = no losing trade yet (undefined, treated as passing once there are trades)
    pf_ok = (pf is None and n > 0) or (pf is not None and pf > GO_MIN_PF_R)
    enough = n >= GO_MIN_CLOSED_TRADES
    return {
        "min_trades": GO_MIN_CLOSED_TRADES,
        "min_pf_r": GO_MIN_PF_R,
        "enough_trades": enough,
        "pf_ok": bool(pf_ok),
        "trades_remaining": max(0, GO_MIN_CLOSED_TRADES - n),
        "go": bool(enough and pf_ok),
        "status": "GO" if enough and pf_ok else "NO-GO",
    }


# ---------------------------------------------------------------- SEMI_AUTO approval rate


def semi_auto_approval_stats(db: Session, since: Optional[datetime] = None) -> dict[str, Any]:
    """Human approval behaviour on SEMI_AUTO proposals that passed the Risk Engine (ENTRY + POSITION_MGMT).

    approved = EXECUTED/FAILED after approval, rejected = manual rejection, pending = still waiting.
    """
    q = db.query(
        AIDecisionLog.decision_type,
        AIDecisionLog.execution_status,
        AIDecisionLog.risk_reject_reason,
    ).filter(
        AIDecisionLog.mode == "SEMI_AUTO",
        AIDecisionLog.risk_check_passed.is_(True),
        AIDecisionLog.ai_action.notin_(("HOLD", "SKIP")),
    )
    if since is not None:
        q = q.filter(AIDecisionLog.created_at >= since)
    out: dict[str, Any] = {}
    totals = {"approved": 0, "rejected": 0, "pending": 0}
    for row in q.all():
        dtype = str(row.decision_type or "").upper()
        bucket = out.setdefault(dtype, {"approved": 0, "rejected": 0, "pending": 0})
        status = str(row.execution_status or "").upper()
        if status == "PENDING_APPROVAL":
            key = "pending"
        elif status == "REJECTED" and str(row.risk_reject_reason or "").startswith(MANUAL_REJECT_PREFIX):
            key = "rejected"
        elif status in ("EXECUTED", "FAILED"):
            key = "approved"
        else:
            continue
        bucket[key] += 1
        totals[key] += 1
    decided = totals["approved"] + totals["rejected"]
    rate = round(totals["approved"] / decided * 100.0, 2) if decided else None
    return {
        **totals,
        "decided": decided,
        "approval_rate_pct": rate,
        "by_type": out,
        "min_decisions": SEMI_LIVE_MIN_DECISIONS,
        "min_approval_pct": SEMI_LIVE_MIN_APPROVAL_PCT,
        "gate_ok": bool(decided >= SEMI_LIVE_MIN_DECISIONS and rate is not None and rate > SEMI_LIVE_MIN_APPROVAL_PCT),
    }


# ---------------------------------------------------------------- LLM token usage


def llm_usage_stats(db: Session, since: Optional[datetime] = None, closed_trades: int = 0) -> dict[str, Any]:
    """LLM calls & tokens from ai_decision_logs (tokens are only recorded since the token-logging migration)."""
    # Only the needed columns: input_snapshot_json is large and there are thousands of logs
    q = db.query(
        AIDecisionLog.decision_type,
        AIDecisionLog.model_used,
        AIDecisionLog.prompt_tokens,
        AIDecisionLog.completion_tokens,
    )
    if since is not None:
        q = q.filter(AIDecisionLog.created_at >= since)
    by_type: dict[str, dict[str, int]] = {}
    totals = {"llm_calls": 0, "calls_with_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0}
    for row in q.all():
        if row.model_used in NON_LLM_MODELS:
            continue
        dtype = str(row.decision_type or "").upper()
        b = by_type.setdefault(dtype, {"llm_calls": 0, "calls_with_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0})
        b["llm_calls"] += 1
        totals["llm_calls"] += 1
        if row.prompt_tokens is not None or row.completion_tokens is not None:
            for d in (b, totals):
                d["calls_with_tokens"] += 1
                d["prompt_tokens"] += int(row.prompt_tokens or 0)
                d["completion_tokens"] += int(row.completion_tokens or 0)
    total_tokens = totals["prompt_tokens"] + totals["completion_tokens"]
    return {
        **totals,
        "total_tokens": total_tokens,
        "by_type": by_type,
        "calls_per_closed_trade": round(totals["llm_calls"] / closed_trades, 2) if closed_trades else None,
        "tokens_per_closed_trade": (
            round(total_tokens / closed_trades) if closed_trades and totals["calls_with_tokens"] else None
        ),
    }


# ---------------------------------------------------------------- combined readiness


def compute_shadow_readiness(db: Session, since: Optional[datetime] = None) -> dict[str, Any]:
    """Everything needed to judge paper shadow: R stats + Go/No-Go, SEMI_AUTO approval, LLM usage, epoch."""
    epoch = get_paper_epoch(db)
    eff_since = resolve_since(db, since)

    q = db.query(PaperPosition).filter(PaperPosition.status == "CLOSED")
    if eff_since is not None:
        q = q.filter(PaperPosition.closed_at >= eff_since)
    closed = sorted(q.all(), key=lambda p: (p.closed_at or p.created_at, p.id))

    rs: list[float] = []
    not_filled = 0
    for p in closed:
        if not is_filled(p):
            not_filled += 1
            continue
        r = position_r(p)
        if r is not None:
            rs.append(r)

    open_q = db.query(PaperPosition).filter(PaperPosition.status.in_(("OPEN", "PARTIAL", "PENDING")))
    open_count = open_q.count()

    stats = r_stats(rs)
    gate = go_no_go(stats)
    approval = semi_auto_approval_stats(db, eff_since)
    usage = llm_usage_stats(db, eff_since, closed_trades=stats["trades"])

    return {
        "since": eff_since.isoformat() if eff_since else None,
        "epoch": {
            "start": epoch["start"].isoformat() if epoch["start"] else None,
            "note": epoch["note"],
            "set_at": epoch["set_at"],
        },
        "paper": {**stats, "cancelled_before_fill": not_filled, "open_or_pending": open_count},
        "go_no_go": gate,
        "semi_auto": approval,
        "llm_usage": usage,
        "generated_at": utcnow().isoformat(),
    }
