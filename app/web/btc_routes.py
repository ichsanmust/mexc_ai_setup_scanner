"""BTC Desk API: snapshot Regime Engine, riwayat regime, Gerbang Regime bayangan (B1) dan jurnal playbook (B2)."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core import btc_playbooks as bp
from ..core import btc_t1_paper as t1p
from ..core.btc_journal import list_replay_runs, live_summary, query_candidates, run_playbook_cycle

from ..core.btc_regime import (
    REGIME_FRESH_MAX_MINUTES,
    REGIME_LABELS,
    gate_shadow_summary,
    is_regime_fresh,
    load_latest_regime,
    load_regime_history,
    run_regime_cycle,
)
from ..core.runtime_settings import resolve_runtime_settings
from ..database import get_db
from ..models import AppSetting

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/btc", tags=["btc-desk"])


def _gate_settings(rt_cfg: dict[str, Any]) -> dict[str, Any]:
    return {
        "btc_filter_source": rt_cfg.get("btc_filter_source", "LEGACY"),
        "btc_alignment_mode": rt_cfg.get("btc_alignment_mode", "SOFT"),
        "btc_alignment_neutral_min_confidence": rt_cfg.get("btc_alignment_neutral_min_confidence", 85),
    }


@router.get("/regime")
def get_btc_regime(hours: int = Query(24, ge=1, le=168), db: Session = Depends(get_db)) -> dict[str, Any]:
    """Snapshot regime BTC terbaru + riwayat regime `hours` jam terakhir."""
    latest = load_latest_regime(db)
    return {
        "latest": latest,
        "fresh": is_regime_fresh(latest),
        "fresh_max_minutes": REGIME_FRESH_MAX_MINUTES,
        "history": load_regime_history(db, hours=hours),
        "regime_labels": REGIME_LABELS,
        "settings": _gate_settings(resolve_runtime_settings(db)),
    }


@router.post("/regime/refresh")
async def refresh_btc_regime(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Hitung ulang snapshot regime sekarang (tanpa menunggu candle 15m berikutnya)."""
    from . import dashboard as dash_mod  # import lambat: dashboard memuat router ini

    rt_cfg = resolve_runtime_settings(db)
    ttl_s = float(rt_cfg.get("btc_reversal_alert_ttl_minutes", 45)) * 60.0
    try:
        snap = await run_regime_cycle(db, rt_cfg, shock=dash_mod.get_active_btc_reversal_alert(max_age_seconds=ttl_s))
    except Exception as exc:
        log.warning("Manual BTC regime refresh failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"Gagal mengambil data BTC dari MEXC: {exc}") from exc
    await dash_mod.ws_manager.broadcast(
        "btc_regime_updated", {"regime": snap["regime"], "computed_at": snap["computed_at"], "source": "manual"}
    )
    return {"latest": snap, "fresh": True}


@router.get("/gate-shadow")
def get_gate_shadow(
    hours: int = Query(24, ge=1, le=720),
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Ringkasan filter BTC lama vs Gerbang Regime: sama/beda, plus daftar setup yang berbeda."""
    summary = gate_shadow_summary(db, hours=hours, limit=limit)
    summary["settings"] = _gate_settings(resolve_runtime_settings(db))
    return summary


# ---------------------------------------------------------------------------
# B2: Detektor Playbook (mode sinyal)
# ---------------------------------------------------------------------------


@router.get("/playbooks/summary")
def get_playbook_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Statistik jurnal LIVE + daftar run replay (in-sample / out-of-sample) beserta ringkasannya."""
    rt_cfg = resolve_runtime_settings(db)
    return {
        "enabled": bool(rt_cfg.get("btc_playbook_detector_enabled", True)),
        "playbooks": bp.PLAYBOOKS,
        "param_version": bp.param_version(bp.DEFAULT_PARAMS),
        "playbook_status": bp.PLAYBOOK_STATUS,
        "live": live_summary(db),
        "replay_runs": list_replay_runs(db),
    }


@router.get("/playbooks/candidates")
def get_playbook_candidates(
    source: str = Query("LIVE", pattern="^(LIVE|REPLAY)$"),
    run_id: int | None = Query(None, ge=1),
    playbook: str | None = Query(None, pattern="^P[1-3]$"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if source == "REPLAY" and run_id is None:
        raise HTTPException(status_code=422, detail="run_id wajib untuk source REPLAY")
    return query_candidates(db, source=source, run_id=run_id, playbook=playbook, limit=limit, offset=offset)


class PlaybookSettingsBody(BaseModel):
    enabled: bool


@router.post("/playbooks/settings")
def set_playbook_settings(body: PlaybookSettingsBody, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Nyalakan/matikan loop detektor playbook (tidak memengaruhi scanner alt maupun automation)."""
    row = db.query(AppSetting).filter(AppSetting.key == "btc_playbook_detector_enabled").first()
    value = "true" if body.enabled else "false"
    if row:
        row.value = value
    else:
        db.add(AppSetting(key="btc_playbook_detector_enabled", value=value,
                          description="BTC Desk B2: catat kandidat playbook P1-P3 tiap candle 5m ke jurnal (tanpa order, tanpa AI)"))
    db.commit()
    return {"enabled": body.enabled}


# ---------------------------------------------------------------------------
# Paper forward T1 / T1+ADX (§7.8)
# ---------------------------------------------------------------------------


@router.get("/t1-paper/summary")
def get_t1_paper_summary(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Statistik, posisi terbuka, order stop terpasang & equity virtual kedua varian paper T1."""
    return t1p.paper_summary(db)


@router.get("/t1-paper/trades")
def get_t1_paper_trades(
    variant: str | None = Query(None, pattern="^(T1|T1A)$"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return t1p.list_trades(db, variant=variant, limit=limit, offset=offset)


class T1PaperSettingsBody(BaseModel):
    enabled: bool


@router.post("/t1-paper/settings")
def set_t1_paper_settings(body: T1PaperSettingsBody, db: Session = Depends(get_db)) -> dict[str, Any]:
    """Nyalakan/matikan loop paper T1 (tanpa order; tidak memengaruhi scanner alt, automation, maupun LIVE)."""
    t1p.set_enabled(db, body.enabled)
    return {"enabled": body.enabled}


@router.post("/t1-paper/refresh")
async def refresh_t1_paper(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Jalankan satu siklus paper T1 sekarang."""
    try:
        res = await t1p.run_paper_cycle(db, resolve_runtime_settings(db))
    except Exception as exc:
        log.warning("Manual BTC T1 paper cycle failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"Gagal memproses paper T1: {exc}") from exc
    return {k: res[k] for k in ("new", "closed", "parity_issues")}


@router.post("/playbooks/refresh")
async def refresh_playbooks(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Jalankan satu siklus detektor sekarang (lacak kandidat terbuka + cek kandidat baru)."""
    try:
        res = await run_playbook_cycle(db, resolve_runtime_settings(db))
    except Exception as exc:
        log.warning("Manual BTC playbook cycle failed: %s", exc)
        raise HTTPException(status_code=502, detail=f"Gagal mengambil data BTC dari MEXC: {exc}") from exc
    return res
