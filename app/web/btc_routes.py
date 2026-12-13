"""BTC Desk API (tahap B1): snapshot Regime Engine, riwayat regime, dan perbandingan Gerbang Regime bayangan."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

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
