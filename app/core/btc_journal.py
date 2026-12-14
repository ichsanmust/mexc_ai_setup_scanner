"""BTC Desk B2 — jurnal kandidat Detektor Playbook (live & replay) dan siklus live per candle 5m.

Tanpa order, tanpa AI, tanpa Telegram. Hanya membaca kline publik MEXC + snapshot regime B1 dan menulis ke
`btc_playbook_candidates` / `btc_replay_runs`. Tidak menyentuh tabel scanner alt, paper, maupun LIVE.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import BtcPlaybookCandidate, BtcRegimeSnapshot, BtcReplayRun, utcnow
from ..scanner.mexc_public import MexcPublicClient
from . import btc_playbooks as bp
from .btc_regime import is_regime_fresh, load_latest_regime
from .market_mover import BTC_SYMBOL

log = logging.getLogger(__name__)

ACTIVE_STATUSES = ("PENDING", "OPEN")
LIVE_FETCH = (("Min5", 300), ("Min15", 300), ("Min60", 200))
STEP = {"Min5": 300, "Min15": 900, "Min60": 3600}


def _dt(ts: int) -> datetime:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(tzinfo=None)


def _ts(dt: datetime) -> int:
    return int(dt.replace(tzinfo=timezone.utc).timestamp()) if dt.tzinfo is None else int(dt.timestamp())


def _f(x: Any) -> Optional[float]:
    return float(x) if x is not None else None


# ---------------------------------------------------------------------------
# Ringkasan
# ---------------------------------------------------------------------------


def build_summary(rows: list[dict[str, Any]], days: Optional[float]) -> dict[str, Any]:
    """Statistik per playbook + gabungan + simulasi rem B3, dipakai replay & UI."""
    out: dict[str, Any] = {"days": round(days, 1) if days else None, "playbooks": {}}
    for pb in bp.PLAYBOOKS:
        sub = [r for r in rows if r.get("playbook") == pb]
        s = bp.summarize(sub, days)
        s["by_regime"] = {k: {kk: v[kk] for kk in ("n", "win_rate", "avg_r", "pf")} for k, v in bp.group_summary(sub, "regime").items()}
        s["by_session"] = {k: {kk: v[kk] for kk in ("n", "win_rate", "avg_r", "pf")} for k, v in bp.group_summary(sub, "session_key").items()}
        s["by_side"] = {k: {kk: v[kk] for kk in ("n", "win_rate", "avg_r", "pf")} for k, v in bp.group_summary(sub, "side").items()}
        out["playbooks"][pb] = s
    out["all"] = bp.summarize(rows, days)
    out["with_b3_brakes"] = bp.summarize(bp.apply_b3_brakes(rows), days)
    return out


def _filled_at(c: BtcPlaybookCandidate) -> Optional[str]:
    payload = c.payload or {}
    ts = payload.get("filled_ts") or (payload.get("state") or {}).get("filled_ts")
    return _dt(int(ts)).isoformat() if ts else None


def _status_for(cand: dict[str, Any]) -> str:
    if cand.get("outcome") == "NO_FILL":
        return "NO_FILL"
    if cand.get("r_net") is not None:
        return "CLOSED"
    return "OPEN" if cand.get("filled") else "PENDING"


def _row_to_dict(c: BtcPlaybookCandidate) -> dict[str, Any]:
    return {
        "id": c.id,
        "source": c.source,
        "replay_run_id": c.replay_run_id,
        "sample": c.sample,
        "param_version": c.param_version,
        "playbook": c.playbook,
        "playbook_label": bp.PLAYBOOKS.get(c.playbook, c.playbook),
        "side": c.side,
        "detected_at": c.detected_at.isoformat(),
        "detected_ts": _ts(c.detected_at),
        "regime": c.regime,
        "session_key": c.session_key,
        "level_key": c.level_key,
        "entry": _f(c.entry),
        "sl": _f(c.sl),
        "tp1": _f(c.tp1),
        "tp2": _f(c.tp2),
        "sl_pct": _f(c.sl_pct),
        "rr_planned": _f(c.rr_planned),
        "status": c.status,
        "entry_type": (c.payload or {}).get("entry_type") or ((c.payload or {}).get("cand") or {}).get("entry_type"),
        "filled_at": _filled_at(c),
        "outcome": c.outcome,
        "exit_price": _f(c.exit_price),
        "exit_at": c.exit_at.isoformat() if c.exit_at else None,
        "exit_ts": _ts(c.exit_at) if c.exit_at else None,
        "r_net": _f(c.r_net),
        "mfe_r": _f(c.mfe_r),
        "mae_r": _f(c.mae_r),
        "bars_held": c.bars_held,
        "reason": c.reason,
    }


def _candidate_row(cand: dict[str, Any], *, source: str, sample: str, pv: str, run_id: Optional[int]) -> BtcPlaybookCandidate:
    return BtcPlaybookCandidate(
        source=source,
        replay_run_id=run_id,
        sample=sample,
        param_version=pv,
        playbook=cand["playbook"],
        side=cand["side"],
        detected_at=_dt(cand["detected_ts"]),
        regime=cand.get("regime"),
        session_key=cand.get("session_key"),
        level_key=cand.get("level_key"),
        dedupe_key=str(cand["dedupe_key"])[:64],
        entry=cand["entry"],
        sl=cand["sl"],
        tp1=cand.get("tp1"),
        tp2=cand.get("tp2"),
        sl_pct=cand.get("sl_pct"),
        rr_planned=cand.get("rr_planned"),
        status=_status_for(cand),
        outcome=cand.get("outcome"),
        exit_price=cand.get("exit_price"),
        exit_at=_dt(cand["exit_ts"]) if cand.get("exit_ts") else None,
        r_net=cand.get("r_net"),
        mfe_r=cand.get("mfe_r"),
        mae_r=cand.get("mae_r"),
        bars_held=cand.get("bars_held"),
        reason=(cand.get("reason") or "")[:255],
        payload={
            "meta": cand.get("meta") or {},
            "entry_type": cand.get("entry_type"),
            "valid_until": cand.get("valid_until"),
            "filled_ts": cand.get("filled_ts"),
            "no_fill_reason": cand.get("no_fill_reason"),
        },
    )


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def save_replay_run(
    db: Session,
    *,
    sample: str,
    period_start: str,
    period_end: str,
    params: dict[str, Any],
    rows: list[dict[str, Any]],
    notes: str = "",
) -> BtcReplayRun:
    start = datetime.strptime(period_start, "%Y-%m-%d")
    end = datetime.strptime(period_end, "%Y-%m-%d")
    days = (end - start).total_seconds() / 86400.0
    pv = bp.param_version(params)
    run = BtcReplayRun(
        sample=sample,
        period_start=start,
        period_end=end,
        param_version=pv,
        params=params,
        summary=build_summary(rows, days),
        candidate_count=len(rows),
        notes=(notes or "")[:255] or None,
    )
    db.add(run)
    db.flush()
    db.add_all(_candidate_row(r, source="REPLAY", sample=sample, pv=pv, run_id=run.id) for r in rows)
    db.commit()
    return run


def list_replay_runs(db: Session, limit: int = 30) -> list[dict[str, Any]]:
    runs = db.query(BtcReplayRun).order_by(BtcReplayRun.id.desc()).limit(limit).all()
    return [
        {
            "id": r.id,
            "sample": r.sample,
            "period_start": r.period_start.date().isoformat(),
            "period_end": r.period_end.date().isoformat(),
            "param_version": r.param_version,
            "candidate_count": r.candidate_count,
            "notes": r.notes,
            "created_at": r.created_at.isoformat(),
            "summary": r.summary,
        }
        for r in runs
    ]


# ---------------------------------------------------------------------------
# Query untuk UI
# ---------------------------------------------------------------------------


def query_candidates(
    db: Session,
    *,
    source: str = "LIVE",
    run_id: Optional[int] = None,
    playbook: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    q = db.query(BtcPlaybookCandidate).filter(BtcPlaybookCandidate.source == source)
    if source == "REPLAY":
        q = q.filter(BtcPlaybookCandidate.replay_run_id == run_id)
    if playbook:
        q = q.filter(BtcPlaybookCandidate.playbook == playbook)
    total = q.count()
    rows = q.order_by(BtcPlaybookCandidate.detected_at.desc(), BtcPlaybookCandidate.id.desc()).offset(offset).limit(limit).all()
    return {"total": total, "items": [_row_to_dict(r) for r in rows]}


def live_summary(db: Session) -> dict[str, Any]:
    rows = [_row_to_dict(r) for r in db.query(BtcPlaybookCandidate).filter(BtcPlaybookCandidate.source == "LIVE").all()]
    if rows:
        first = min(r["detected_ts"] for r in rows)
        days = max(1.0, (datetime.now(timezone.utc).timestamp() - first) / 86400.0)
    else:
        days = None
    summary = build_summary(rows, days)
    summary["open"] = [r for r in rows if r["status"] in ACTIVE_STATUSES]
    summary["param_versions"] = sorted({r["param_version"] for r in rows})
    return summary


# ---------------------------------------------------------------------------
# Siklus live (dipanggil tiap candle 5m ditutup)
# ---------------------------------------------------------------------------


def _live_regime(db: Session, now: datetime) -> tuple[Optional[dict[str, Any]], list[tuple[int, str]]]:
    """Snapshot regime terbaru (diringkas) + riwayat 6 jam. ts dibulatkan ke close 15m agar sama dengan replay."""
    snap = load_latest_regime(db)
    if not is_regime_fresh(snap, now=now):
        return None, []
    assert snap is not None
    cts = _ts(datetime.fromisoformat(str(snap["computed_at"])))
    compact = bp.compact_regime(snap, cts - cts % 900)
    since = now.replace(tzinfo=None) - timedelta(hours=6)
    hist_rows = (
        db.query(BtcRegimeSnapshot.computed_at, BtcRegimeSnapshot.regime)
        .filter(BtcRegimeSnapshot.computed_at >= since)
        .order_by(BtcRegimeSnapshot.computed_at.asc())
        .all()
    )
    history: dict[int, str] = {}
    for computed_at, regime in hist_rows:
        t = _ts(computed_at)
        history[t - t % 900] = regime  # snapshot terakhir dalam slot 15m yang sama menang
    return compact, sorted(history.items())


def _closed(candles: list[dict[str, Any]], step: int, now_ts: int) -> list[dict[str, Any]]:
    return [c for c in sorted(candles, key=lambda c: int(c["time"])) if int(c["time"]) + step <= now_ts]


async def _fetch_live(rt_cfg: dict[str, Any], since_5m: Optional[int]) -> dict[str, list[dict[str, Any]]]:
    async with MexcPublicClient(
        base_url=rt_cfg["mexc_base_url"],
        proxy_url=rt_cfg.get("mexc_proxy_url") or "",
        max_concurrency=rt_cfg.get("mexc_max_concurrency") or 3,
    ) as mexc:
        results = await asyncio.gather(*(mexc.get_kline(BTC_SYMBOL, interval=iv, limit=lim) for iv, lim in LIVE_FETCH))
        data = {iv: list(res or []) for (iv, _), res in zip(LIVE_FETCH, results)}
        c5 = data["Min5"]
        if since_5m is not None and (not c5 or since_5m < int(c5[0]["time"])):
            older = await mexc.get_kline(BTC_SYMBOL, interval="Min5", limit=2000, start_ts=since_5m)
            merged = {int(c["time"]): c for c in list(older or []) + c5}
            data["Min5"] = [merged[t] for t in sorted(merged)]
    return data


def process_live_tick(
    db: Session,
    candles: dict[str, list[dict[str, Any]]],
    *,
    now: datetime,
    params: Optional[dict[str, Any]] = None,
    regime: Optional[dict[str, Any]] = None,
    regime_history: Optional[list[tuple[int, str]]] = None,
    playbooks: Optional[tuple[str, ...]] = None,
) -> dict[str, Any]:
    """Murni-DB: lacak kandidat LIVE yang terbuka lalu deteksi kandidat baru dari candle tertutup."""
    params = params or bp.DEFAULT_PARAMS
    pv = bp.param_version(params)
    now_ts = int(now.replace(tzinfo=timezone.utc).timestamp()) if now.tzinfo is None else int(now.timestamp())
    c5 = _closed(candles.get("Min5") or [], STEP["Min5"], now_ts)
    c15 = _closed(candles.get("Min15") or [], STEP["Min15"], now_ts)
    c1h = _closed(candles.get("Min60") or [], STEP["Min60"], now_ts)
    result: dict[str, Any] = {"closed": [], "new": [], "regime": None, "skipped": None}
    if not c5:
        result["skipped"] = "kline 5m kosong"
        return result

    # 1. Lacak kandidat terbuka.
    open_rows = (
        db.query(BtcPlaybookCandidate)
        .filter(BtcPlaybookCandidate.source == "LIVE", BtcPlaybookCandidate.status.in_(ACTIVE_STATUSES))
        .all()
    )
    for row in open_rows:
        payload = dict(row.payload or {})
        cand, st = payload.get("cand"), payload.get("state")
        if not isinstance(cand, dict) or not isinstance(st, dict):
            continue
        st = dict(st)
        res = None
        for bar in c5:
            res = bp.advance_candidate(cand, st, bar, params)
            if res is not None:
                break
        if res is not None:
            row.status = "NO_FILL" if res["outcome"] == "NO_FILL" else "CLOSED"
            row.outcome = res["outcome"]
            row.exit_price = res["exit_price"]
            row.exit_at = _dt(res["exit_ts"])
            row.r_net = res["r_net"]
            result["closed"].append({"id": row.id, "playbook": row.playbook, **res})
        elif st.get("filled") and row.status == "PENDING":
            row.status = "OPEN"
            result.setdefault("filled", []).append({"id": row.id, "playbook": row.playbook})
        row.mfe_r = round(st["mfe_r"], 3)
        row.mae_r = round(st["mae_r"], 3)
        row.bars_held = st["bars"]
        row.payload = {**payload, "state": st, "filled_ts": st.get("filled_ts"),
                       "no_fill_reason": (res or {}).get("no_fill_reason")}

    # 2. Deteksi kandidat baru dari candle 5m terakhir.
    last_close = int(c5[-1]["time"]) + STEP["Min5"]
    if regime is None:
        result["skipped"] = "snapshot regime kosong/basi"
        db.commit()
        return result
    result["regime"] = regime.get("regime")
    still_open = {r.playbook for r in open_rows if r.status in ACTIVE_STATUSES}
    recent = (
        db.query(BtcPlaybookCandidate.dedupe_key)
        .filter(BtcPlaybookCandidate.source == "LIVE", BtcPlaybookCandidate.detected_at >= _dt(last_close) - timedelta(days=2))
        .all()
    )
    used = {k for (k,) in recent}
    ctx = bp.DetectContext(
        now_ts=last_close,
        c5=c5[-300:],
        c15=c15[-300:],
        c1h=c1h[-200:],
        regime=regime,
        regime_history=list(regime_history or []),
    )
    for cand in bp.detect_all(ctx, params, used=used, skip=still_open, playbooks=playbooks or bp.LIVE_PLAYBOOKS):
        row = _candidate_row(cand, source="LIVE", sample="LIVE", pv=pv, run_id=None)
        row.payload = {**(row.payload or {}), "cand": cand, "state": bp.new_track_state(cand)}
        db.add(row)
        result["new"].append({k: cand[k] for k in ("playbook", "side", "entry", "sl", "tp1", "tp2", "reason")})
    db.commit()
    return result


async def run_playbook_cycle(db: Session, rt_cfg: dict[str, Any], params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Ambil kline BTC publik, lacak kandidat terbuka, dan catat kandidat baru (0 token AI, tanpa order)."""
    now = utcnow()
    open_states = [
        (r.payload or {}).get("state") or {}
        for r in db.query(BtcPlaybookCandidate).filter(BtcPlaybookCandidate.source == "LIVE", BtcPlaybookCandidate.status.in_(ACTIVE_STATUSES)).all()
    ]
    if not bp.LIVE_PLAYBOOKS and not open_states:
        return {"closed": [], "new": [], "regime": None, "skipped": "tidak ada playbook live aktif"}
    since = min((int(s.get("last_bar_ts") or 0) for s in open_states if s.get("last_bar_ts")), default=None)
    candles = await _fetch_live(rt_cfg, since)
    regime, history = _live_regime(db, now)
    return process_live_tick(db, candles, now=now, params=params, regime=regime, regime_history=history)


__all__ = [
    "build_summary",
    "list_replay_runs",
    "live_summary",
    "process_live_tick",
    "query_candidates",
    "run_playbook_cycle",
    "save_replay_run",
]
