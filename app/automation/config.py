"""Configuration loader, updater, kill-switch control, and multi-provider LLM resolver for automation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..ai.analyzer import resolve_llm_config_for_model
from ..models import AutomationConfig, RiskCircuitEvent, utcnow

AUTOMATION_MODES = {"OFF", "PAPER", "SEMI_AUTO", "SEMI_AUTO_LIVE", "LIVE"}
AGENT_MODEL_FIELD_BY_ROLE = {
    "entry_agent": "entry_agent_model_id",
    "position_manager": "position_manager_model_id",
    "position_manager_routine": "position_manager_routine_model_id",
}


def get_or_create_automation_config(db: Session) -> AutomationConfig:
    """Fetch singleton AutomationConfig row (id=1), creating safe OFF defaults if missing."""
    cfg = db.query(AutomationConfig).order_by(AutomationConfig.id.asc()).first()
    if cfg is None:
        cfg = AutomationConfig(id=1, enabled=False, mode="OFF", kill_switch_active=False)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def _clean_optional_model_id(val: Any) -> Optional[str]:
    if val is None:
        return None
    cleaned = str(val).strip()
    return cleaned[:150] if cleaned else None


def update_automation_config(db: Session, updates: dict[str, Any]) -> AutomationConfig:
    """Validate, clamp, and persist AutomationConfig updates."""
    cfg = get_or_create_automation_config(db)

    if "enabled" in updates and updates["enabled"] is not None:
        cfg.enabled = bool(updates["enabled"])

    if "mode" in updates and updates["mode"] is not None:
        mode = str(updates["mode"]).strip().upper()
        if mode not in AUTOMATION_MODES:
            raise ValueError(f"Mode automasi tidak valid: {mode}. Pilih: {', '.join(sorted(AUTOMATION_MODES))}")
        cfg.mode = mode
        if mode == "OFF":
            cfg.enabled = False

    int_bounds = {
        "max_open_positions": (1, 20),
        "max_same_direction": (1, 20),
        "losing_streak_limit": (0, 20),
        "cooldown_minutes": (0, 1440),
        "symbol_sl_cooldown_minutes": (0, 1440),
        "min_entry_confidence": (0, 100),
        "min_hold_minutes": (0, 240),
        "position_action_cooldown_minutes": (0, 240),
        "position_manager_poll_seconds": (15, 600),
        "paper_default_leverage": (1, 100),
    }
    for field, (lo, hi) in int_bounds.items():
        if field in updates and updates[field] is not None:
            val = max(lo, min(hi, int(updates[field])))
            setattr(cfg, field, val)

    decimal_bounds = {
        "max_daily_loss_pct": (Decimal("0.00"), Decimal("50.00"), "0.01"),
        "max_risk_per_trade_pct": (Decimal("0.10"), Decimal("20.00"), "0.01"),
        "max_spread_pct": (Decimal("0.0000"), Decimal("5.0000"), "0.0001"),
        "paper_initial_balance_usdt": (Decimal("10.00"), Decimal("10000000.00"), "0.01"),
        "paper_maker_fee_pct": (Decimal("0.0000"), Decimal("1.0000"), "0.0001"),
        "paper_taker_fee_pct": (Decimal("0.0000"), Decimal("1.0000"), "0.0001"),
        "paper_slippage_pct": (Decimal("0.0000"), Decimal("5.0000"), "0.0001"),
    }
    for field, (lo, hi, quant) in decimal_bounds.items():
        if field in updates and updates[field] is not None:
            raw = Decimal(str(updates[field]))
            clamped = max(lo, min(hi, raw)).quantize(Decimal(quant))
            setattr(cfg, field, clamped)

    for model_field in (
        "entry_agent_model_id",
        "position_manager_model_id",
        "position_manager_routine_model_id",
    ):
        if model_field in updates:
            setattr(cfg, model_field, _clean_optional_model_id(updates[model_field]))

    # Keep max_same_direction <= max_open_positions for logical consistency
    if cfg.max_same_direction > cfg.max_open_positions:
        cfg.max_same_direction = cfg.max_open_positions

    cfg.updated_at = utcnow()
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return cfg


def set_kill_switch(
    db: Session,
    *,
    active: bool,
    reason: Optional[str] = None,
) -> AutomationConfig:
    """Activate or release the global Kill Switch and record/resolve MANUAL_KILL circuit event."""
    cfg = get_or_create_automation_config(db)
    now = utcnow()
    clean_reason = (str(reason).strip()[:255] if reason else None)

    cfg.kill_switch_active = bool(active)
    if active:
        cfg.kill_switch_reason = clean_reason or "Manual emergency kill switch activated"
        cfg.kill_switch_triggered_at = now
        db.add(
            RiskCircuitEvent(
                event_type="MANUAL_KILL",
                paused_until=None,
                resolved_at=None,
                notes=cfg.kill_switch_reason,
                created_at=now,
            )
        )
    else:
        cfg.kill_switch_reason = None
        cfg.kill_switch_triggered_at = None
        open_kills = (
            db.query(RiskCircuitEvent)
            .filter(
                RiskCircuitEvent.event_type == "MANUAL_KILL",
                RiskCircuitEvent.resolved_at.is_(None),
            )
            .all()
        )
        for ev in open_kills:
            ev.resolved_at = now
            if clean_reason:
                ev.notes = f"{ev.notes or ''} | Resolved: {clean_reason}".strip(" |")

    cfg.updated_at = now
    db.add(cfg)
    db.commit()
    db.refresh(cfg)
    return cfg


def resolve_agent_llm_config(
    db: Session,
    role: str,
    cfg: Optional[AutomationConfig] = None,
) -> dict[str, str]:
    """Resolve LLM config for an automation role (supports 1 AI, multi-model, or cross-provider).

    If the role's model override is blank/None, automatically falls back to the Active Model.
    If set to any model_id in `ai_models`, resolves its provider (`commandcode`/`openrouter`/`custom`)
    and corresponding base_url & API key automatically.
    """
    field = AGENT_MODEL_FIELD_BY_ROLE.get(role)
    if field is None:
        raise ValueError(f"Role AI automasi tidak dikenal: {role}")
    effective_cfg = cfg or get_or_create_automation_config(db)
    override_model_id = getattr(effective_cfg, field, None)
    return resolve_llm_config_for_model(db, override_model_id)
