"""Execution Router: routes AI/scanner decisions through HardRiskEngine to PAPER, SEMI_AUTO, or LIVE."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..core.agent_activity import emit_agent_event
from ..models import AIDecisionLog, PaperPosition, TradeSetup, utcnow
from .config import get_or_create_automation_config, get_semi_auto_reject_cooldown_minutes
from .paper_broker import PaperBroker
from .portfolio_state import build_portfolio_state
from .risk_engine import (
    risk_budget_usdt,
    EntryRiskRequest,
    HardRiskEngine,
    PositionActionRiskRequest,
    persist_circuit_event_if_needed,
    record_ai_decision_log,
    usage_columns,
)
from .setup_sync import sync_setup_skipped_by_ai

log = logging.getLogger(__name__)


def build_idempotency_key(
    action: str,
    symbol: str,
    *,
    setup_id: Optional[int] = None,
    position_id: Optional[str | int] = None,
    bucket_seconds: int = 60,
    now: Optional[datetime] = None,
) -> str:
    """Build deterministic idempotency key to prevent duplicate orders across retries/race conditions."""
    ref_now = now or utcnow()
    bucket = int(ref_now.timestamp() // max(1, int(bucket_seconds)))
    raw = f"{str(action).upper()}|{str(symbol).upper()}|{setup_id or ''}|{position_id or ''}|{bucket}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


@dataclass
class ExecutionOutcome:
    """Unified return object for every routed entry or position management action."""

    execution_status: str  # EXECUTED | REJECTED | SKIPPED | PENDING_APPROVAL | FAILED
    mode: str
    risk_check_passed: bool
    reason: str
    reject_code: Optional[str] = None
    idempotency_key: Optional[str] = None
    decision_log_id: Optional[int] = None
    paper_position_id: Optional[int] = None
    deduplicated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "execution_status": self.execution_status,
            "mode": self.mode,
            "risk_check_passed": self.risk_check_passed,
            "reason": self.reason,
            "reject_code": self.reject_code,
            "idempotency_key": self.idempotency_key,
            "decision_log_id": self.decision_log_id,
            "paper_position_id": self.paper_position_id,
            "deduplicated": self.deduplicated,
        }


class ExecutionRouter:
    """Single choke point for all autonomous entries and position management actions."""

    @staticmethod
    def route_entry(
        db: Session,
        *,
        symbol: str,
        direction: str,
        entry_type: str,
        entry_price: float,
        stop_loss: float,
        take_profit: float,
        confidence: float,
        risk_usdt: Optional[float] = None,
        current_price: Optional[float] = None,
        spread_pct: Optional[float] = None,
        position_size_multiplier: float = 1.0,
        setup_id: Optional[int] = None,
        reasoning: Optional[str] = None,
        key_risks: Optional[list[str]] = None,
        provider_used: Optional[str] = None,
        model_used: Optional[str] = None,
        input_snapshot: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        llm_usage: Optional[dict[str, Any]] = None,
        account_balance: Optional[dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> ExecutionOutcome:
        """Validate entry via HardRiskEngine, route to PAPER/SEMI_AUTO/LIVE, and write audit log."""
        ref_now = now or utcnow()
        cfg = get_or_create_automation_config(db)
        mode = str(cfg.mode or "OFF").upper()
        sym = str(symbol or "").strip().upper()
        dir_u = str(direction or "").strip().upper()

        idem_key = idempotency_key or build_idempotency_key(
            "OPEN_ORDER",
            sym,
            setup_id=setup_id,
            bucket_seconds=300,
            now=ref_now,
        )

        # Idempotency check against audit log for already-executed identical intent
        existing_log = (
            db.query(AIDecisionLog)
            .filter(
                AIDecisionLog.idempotency_key == idem_key,
                AIDecisionLog.execution_status.in_(("EXECUTED", "PENDING_APPROVAL")),
            )
            .first()
        )
        if existing_log is not None:
            return ExecutionOutcome(
                execution_status="SKIPPED",
                mode=mode,
                risk_check_passed=True,
                reason=f"Idempotent duplicate skipped (key={idem_key[:12]}...)",
                idempotency_key=idem_key,
                decision_log_id=existing_log.id,
                deduplicated=True,
            )

        portfolio = build_portfolio_state(
            db,
            account_balance=account_balance,
            now=ref_now,
            mode=mode,
        )

        # Default risk sizing based on configured % of equity if caller omitted explicit risk_usdt
        if risk_usdt is None or risk_usdt <= 0:
            max_risk_pct = float(cfg.max_risk_per_trade_pct or 1.0)
            base_equity = portfolio.equity_usdt if portfolio.equity_usdt > 0 else float(cfg.paper_initial_balance_usdt or 1000.0)
            eff_risk_usdt = risk_budget_usdt(base_equity, max_risk_pct)
        else:
            eff_risk_usdt = float(risk_usdt)

        req = EntryRiskRequest(
            symbol=sym,
            direction=dir_u,
            entry_price=float(entry_price),
            stop_loss=float(stop_loss),
            take_profit=float(take_profit),
            confidence=float(confidence),
            risk_usdt=eff_risk_usdt,
            spread_pct=spread_pct,
            position_size_multiplier=position_size_multiplier,
            setup_id=setup_id,
        )
        emit_agent_event(
            "risk_broker",
            "WORKING",
            f"Cek Risk & Margin {sym} ({entry_type})",
            symbol=sym,
            detail=f"{dir_u} @ {entry_price:g} • Conf {confidence:.0f}%",
            log_event=False,
        )
        risk_res = HardRiskEngine.evaluate_entry(cfg, portfolio, req, now=ref_now)

        if not risk_res.allowed:
            emit_agent_event(
                "risk_broker",
                "WARNING",
                f"Risk BLOCK: {risk_res.reject_code or 'REJECTED'}",
                symbol=sym,
                detail=risk_res.reason[:180],
            )
            persist_circuit_event_if_needed(db, risk_res)
            if mode in ("PAPER", "SEMI_AUTO") and setup_id:
                sync_setup_skipped_by_ai(
                    db,
                    setup_id,
                    reason=f"Risk Engine REJECTED: {risk_res.reason}",
                    event="AI_RISK_REJECTED",
                    now=ref_now,
                )
            log_row = record_ai_decision_log(
                db,
                **usage_columns(llm_usage),
                decision_type="ENTRY",
                symbol=sym,
                setup_id=setup_id,
                mode=mode,
                provider_used=provider_used,
                model_used=model_used,
                input_snapshot_json=input_snapshot or portfolio.to_dict(),
                ai_action="OPEN_ORDER",
                confidence=confidence,
                position_size_multiplier=risk_res.clamped_multiplier,
                reasoning=reasoning,
                key_risks_json=key_risks,
                risk_check_passed=False,
                risk_reject_reason=risk_res.reason,
                execution_status="REJECTED",
                idempotency_key=idem_key,
            )
            return ExecutionOutcome(
                execution_status="REJECTED",
                mode=mode,
                risk_check_passed=False,
                reason=risk_res.reason,
                reject_code=risk_res.reject_code,
                idempotency_key=idem_key,
                decision_log_id=log_row.id,
            )

        scaled_risk_usdt = risk_budget_usdt(eff_risk_usdt, 100.0, risk_res.clamped_multiplier)

        if mode == "PAPER":
            pos, created = PaperBroker.open_position(
                db,
                cfg,
                symbol=sym,
                direction=dir_u,
                entry_type=entry_type,
                entry_price=float(entry_price),
                stop_loss=float(stop_loss),
                take_profit=float(take_profit),
                risk_usdt=scaled_risk_usdt,
                current_price=current_price,
                setup_id=setup_id,
                idempotency_key=idem_key,
                notes=reasoning,
                now=ref_now,
            )
            exec_status = "EXECUTED" if created else "SKIPPED"
            emit_agent_event(
                "risk_broker",
                "SUCCESS" if created else "IDLE",
                f"Paper #{pos.id} {pos.status} ({entry_type})",
                symbol=sym,
                detail=f"{dir_u} @ {entry_price:g} • Risk ${scaled_risk_usdt:.2f}",
                handoff_to="position_manager_routine" if created else None,
                handoff_label=f"Pantau #{pos.id}" if created else "",
                meta={"venue": "PAPER"},
            )
            log_row = record_ai_decision_log(
                db,
                **usage_columns(llm_usage),
                decision_type="ENTRY",
                symbol=sym,
                setup_id=setup_id,
                position_id=f"paper:{pos.id}",
                mode=mode,
                provider_used=provider_used,
                model_used=model_used,
                input_snapshot_json=input_snapshot or portfolio.to_dict(),
                ai_action="OPEN_ORDER",
                confidence=confidence,
                position_size_multiplier=risk_res.clamped_multiplier,
                reasoning=reasoning,
                key_risks_json=key_risks,
                risk_check_passed=True,
                execution_status=exec_status,
                idempotency_key=idem_key,
            )
            return ExecutionOutcome(
                execution_status=exec_status,
                mode=mode,
                risk_check_passed=True,
                reason=f"Paper position #{pos.id} ({pos.status})" if created else f"Paper position #{pos.id} deduplicated",
                idempotency_key=idem_key,
                decision_log_id=log_row.id,
                paper_position_id=pos.id,
                deduplicated=not created,
            )

        if mode == "SEMI_AUTO":
            snap_semi = dict(input_snapshot or portfolio.to_dict())
            snap_semi["recommended_entry_type"] = str(entry_type or "LIMIT").strip().upper()
            emit_agent_event(
                "risk_broker",
                "WARNING",
                f"Menunggu approval {sym} ({snap_semi['recommended_entry_type']})",
                symbol=sym,
                detail="Mode SEMI_AUTO: diteruskan ke Telegram & Web",
                handoff_to="telegram_bot",
                handoff_label="Approval Entry",
            )
            log_row = record_ai_decision_log(
                db,
                **usage_columns(llm_usage),
                decision_type="ENTRY",
                symbol=sym,
                setup_id=setup_id,
                mode=mode,
                provider_used=provider_used,
                model_used=model_used,
                input_snapshot_json=snap_semi,
                ai_action="OPEN_ORDER",
                confidence=confidence,
                position_size_multiplier=risk_res.clamped_multiplier,
                reasoning=reasoning,
                key_risks_json=key_risks,
                risk_check_passed=True,
                execution_status="PENDING_APPROVAL",
                idempotency_key=idem_key,
            )
            return ExecutionOutcome(
                execution_status="PENDING_APPROVAL",
                mode=mode,
                risk_check_passed=True,
                reason="Menunggu persetujuan manual (mode SEMI_AUTO)",
                idempotency_key=idem_key,
                decision_log_id=log_row.id,
            )

        # LIVE & SEMI_AUTO_LIVE mode execution is intentionally guarded until Phase 6 live rollout
        reason = f"Eksekusi {mode} MEXC Live belum diaktifkan (terkunci sampai Phase 6 — gunakan mode Paper Shadow terlebih dahulu)"
        log_row = record_ai_decision_log(
            db,
            **usage_columns(llm_usage),
            decision_type="ENTRY",
            symbol=sym,
            setup_id=setup_id,
            mode=mode,
            provider_used=provider_used,
            model_used=model_used,
            input_snapshot_json=input_snapshot or portfolio.to_dict(),
            ai_action="OPEN_ORDER",
            confidence=confidence,
            position_size_multiplier=risk_res.clamped_multiplier,
            reasoning=reasoning,
            key_risks_json=key_risks,
            risk_check_passed=True,
            risk_reject_reason=reason,
            execution_status="FAILED",
            idempotency_key=idem_key,
        )
        return ExecutionOutcome(
            execution_status="FAILED",
            mode=mode,
            risk_check_passed=True,
            reason=reason,
            reject_code="LIVE_EXECUTION_LOCKED",
            idempotency_key=idem_key,
            decision_log_id=log_row.id,
        )

    @staticmethod
    def route_position_action(
        db: Session,
        *,
        paper_position_id: int,
        action: str,
        mark_price: float,
        new_stop_loss: Optional[float] = None,
        new_take_profit: Optional[float] = None,
        remove_take_profit: bool = False,
        partial_close_pct: Optional[float] = None,
        move_sl_to_bep: bool = False,
        severe_invalidation: bool = False,
        reasoning: Optional[str] = None,
        key_risks: Optional[list[str]] = None,
        provider_used: Optional[str] = None,
        model_used: Optional[str] = None,
        input_snapshot: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
        llm_usage: Optional[dict[str, Any]] = None,
        now: Optional[datetime] = None,
    ) -> ExecutionOutcome:
        """Validate & execute a position management action (HOLD / PARTIAL_CLOSE / MOVE_SL / CLOSE_NOW)."""
        ref_now = now or utcnow()
        cfg = get_or_create_automation_config(db)
        mode = str(cfg.mode or "OFF").upper()
        act = str(action or "HOLD").strip().upper()

        pos = db.get(PaperPosition, paper_position_id)
        if pos is None:
            return ExecutionOutcome(
                execution_status="FAILED",
                mode=mode,
                risk_check_passed=False,
                reason=f"PaperPosition #{paper_position_id} tidak ditemukan",
                reject_code="POSITION_NOT_FOUND",
            )

        idem_key = idempotency_key or build_idempotency_key(
            act,
            pos.symbol,
            position_id=f"paper:{pos.id}",
            bucket_seconds=60,
            now=ref_now,
        )

        req = PositionActionRiskRequest(
            symbol=pos.symbol,
            direction=pos.direction,
            action=act,
            entry_price=float(pos.avg_entry_price or pos.requested_entry_price),
            current_stop_loss=float(pos.stop_loss),
            new_stop_loss=new_stop_loss,
            current_price=mark_price,
            opened_at=pos.opened_at or pos.created_at,
            last_action_at=pos.last_action_at,
            severe_invalidation=severe_invalidation,
            partial_close_pct=partial_close_pct,
            current_take_profit=float(pos.take_profit or 0.0),
            new_take_profit=new_take_profit,
            remove_take_profit=bool(remove_take_profit),
            move_sl_to_bep=bool(move_sl_to_bep),
        )
        if act != "HOLD":
            emit_agent_event(
                "risk_broker",
                "WORKING",
                f"Validasi {act} {pos.symbol} (#{pos.id})",
                symbol=pos.symbol,
                detail=f"Mark {mark_price:g}",
                log_event=False,
            )
        risk_res = HardRiskEngine.evaluate_position_action(cfg, req, now=ref_now)

        if not risk_res.allowed:
            emit_agent_event(
                "risk_broker",
                "WARNING",
                f"Risk BLOCK {act}: {risk_res.reject_code or 'REJECTED'}",
                symbol=pos.symbol,
                detail=risk_res.reason[:180],
            )
            log_row = record_ai_decision_log(
                db,
                **usage_columns(llm_usage),
                decision_type="POSITION_MGMT",
                symbol=pos.symbol,
                setup_id=pos.setup_id,
                position_id=f"paper:{pos.id}",
                mode=mode,
                provider_used=provider_used,
                model_used=model_used,
                input_snapshot_json=input_snapshot,
                ai_action=act,
                reasoning=reasoning,
                key_risks_json=key_risks,
                risk_check_passed=False,
                risk_reject_reason=risk_res.reason,
                execution_status="REJECTED",
                idempotency_key=idem_key,
            )
            return ExecutionOutcome(
                execution_status="REJECTED",
                mode=mode,
                risk_check_passed=False,
                reason=risk_res.reason,
                reject_code=risk_res.reject_code,
                idempotency_key=idem_key,
                decision_log_id=log_row.id,
                paper_position_id=pos.id,
            )

        if act == "HOLD":
            log_row = record_ai_decision_log(
                db,
                **usage_columns(llm_usage),
                decision_type="POSITION_MGMT",
                symbol=pos.symbol,
                setup_id=pos.setup_id,
                position_id=f"paper:{pos.id}",
                mode=mode,
                provider_used=provider_used,
                model_used=model_used,
                input_snapshot_json=input_snapshot,
                ai_action="HOLD",
                reasoning=reasoning,
                key_risks_json=key_risks,
                risk_check_passed=True,
                execution_status="SKIPPED",
                idempotency_key=idem_key,
            )
            return ExecutionOutcome(
                execution_status="SKIPPED",
                mode=mode,
                risk_check_passed=True,
                reason="HOLD — tidak ada perubahan posisi",
                idempotency_key=idem_key,
                decision_log_id=log_row.id,
                paper_position_id=pos.id,
            )

        if mode in ("LIVE", "SEMI_AUTO_LIVE"):
            reason = f"Eksekusi {mode} MEXC Live belum diaktifkan (terkunci sampai Phase 6)"
            emit_agent_event("risk_broker", "LOCKED", f"{mode} (Phase 6 Terkunci)", symbol=pos.symbol, detail=reason)
            log_row = record_ai_decision_log(
                db,
                **usage_columns(llm_usage),
                decision_type="POSITION_MGMT",
                symbol=pos.symbol,
                setup_id=pos.setup_id,
                position_id=f"paper:{pos.id}",
                mode=mode,
                provider_used=provider_used,
                model_used=model_used,
                input_snapshot_json=input_snapshot,
                ai_action=act,
                reasoning=reasoning,
                key_risks_json=key_risks,
                risk_check_passed=True,
                risk_reject_reason=reason,
                execution_status="FAILED",
                idempotency_key=idem_key,
            )
            return ExecutionOutcome(
                execution_status="FAILED",
                mode=mode,
                risk_check_passed=True,
                reason=reason,
                reject_code="LIVE_EXECUTION_LOCKED",
                idempotency_key=idem_key,
                decision_log_id=log_row.id,
                paper_position_id=pos.id,
            )

        if mode == "SEMI_AUTO":
            if not severe_invalidation:
                reject_cd_min = get_semi_auto_reject_cooldown_minutes(db)
                if reject_cd_min > 0:
                    latest_rejected = (
                        db.query(AIDecisionLog)
                        .filter(
                            AIDecisionLog.decision_type == "POSITION_MGMT",
                            AIDecisionLog.position_id == f"paper:{pos.id}",
                            AIDecisionLog.ai_action == act,
                            AIDecisionLog.execution_status == "REJECTED",
                        )
                        .order_by(AIDecisionLog.created_at.desc(), AIDecisionLog.id.desc())
                        .first()
                    )
                    if latest_rejected is not None and latest_rejected.created_at is not None:
                        elapsed_min = (ref_now - latest_rejected.created_at).total_seconds() / 60.0
                        if elapsed_min < reject_cd_min:
                            remaining = int(max(1, round(reject_cd_min - elapsed_min)))
                            cd_reason = (
                                f"Reject Cooldown aktif untuk aksi {act} pada {pos.symbol} "
                                f"({remaining} menit tersisa sejak penolakan #{latest_rejected.id})"
                            )
                            log_row = record_ai_decision_log(
                                db,
                                **usage_columns(llm_usage),
                                decision_type="POSITION_MGMT",
                                symbol=pos.symbol,
                                setup_id=pos.setup_id,
                                position_id=f"paper:{pos.id}",
                                mode=mode,
                                provider_used=provider_used,
                                model_used=model_used,
                                input_snapshot_json=input_snapshot,
                                ai_action=act,
                                reasoning=reasoning,
                                key_risks_json=key_risks,
                                risk_check_passed=True,
                                risk_reject_reason=cd_reason,
                                execution_status="SKIPPED",
                                idempotency_key=idem_key,
                            )
                            return ExecutionOutcome(
                                execution_status="SKIPPED",
                                mode=mode,
                                risk_check_passed=True,
                                reason=cd_reason,
                                reject_code="REJECT_COOLDOWN",
                                idempotency_key=idem_key,
                                decision_log_id=log_row.id,
                                paper_position_id=pos.id,
                            )

            snap_with_params = dict(input_snapshot or {})
            emit_agent_event(
                "risk_broker",
                "WARNING",
                f"Antre approval {act} {pos.symbol}",
                symbol=pos.symbol,
                detail="Mode SEMI_AUTO: diteruskan ke Telegram & Web",
                handoff_to="telegram_bot",
                handoff_label=act,
            )
            snap_with_params["pending_action_params"] = {
                "paper_position_id": pos.id,
                "action": act,
                "mark_price": float(mark_price),
                "new_stop_loss": float(new_stop_loss) if new_stop_loss is not None else None,
                "new_take_profit": float(new_take_profit) if new_take_profit is not None else None,
                "remove_take_profit": bool(remove_take_profit),
                "partial_close_pct": float(partial_close_pct) if partial_close_pct is not None else None,
                "move_sl_to_bep": bool(move_sl_to_bep),
            }
            log_row = record_ai_decision_log(
                db,
                **usage_columns(llm_usage),
                decision_type="POSITION_MGMT",
                symbol=pos.symbol,
                setup_id=pos.setup_id,
                position_id=f"paper:{pos.id}",
                mode=mode,
                provider_used=provider_used,
                model_used=model_used,
                input_snapshot_json=snap_with_params,
                ai_action=act,
                reasoning=reasoning,
                key_risks_json=key_risks,
                risk_check_passed=True,
                execution_status="PENDING_APPROVAL",
                idempotency_key=idem_key,
            )
            return ExecutionOutcome(
                execution_status="PENDING_APPROVAL",
                mode=mode,
                risk_check_passed=True,
                reason=f"Aksi {act} menunggu persetujuan manual (Semi-Auto Approval — Paper Shadow)",
                idempotency_key=idem_key,
                decision_log_id=log_row.id,
                paper_position_id=pos.id,
            )

        # Execute on PaperBroker
        if act == "CANCEL_ORDER":
            if pos.status != "PENDING":
                return ExecutionOutcome(
                    execution_status="REJECTED",
                    mode=mode,
                    risk_check_passed=False,
                    reason=f"CANCEL_ORDER hanya berlaku untuk order PENDING (status saat ini: {pos.status})",
                    reject_code="NOT_PENDING_ORDER",
                    idempotency_key=idem_key,
                    paper_position_id=pos.id,
                )
            PaperBroker.cancel_pending_position(
                db,
                pos.id,
                reason="AI_CANCEL",
                now=ref_now,
            )
        elif act == "PARTIAL_CLOSE":
            PaperBroker.partial_close(
                db,
                cfg,
                pos.id,
                float(partial_close_pct or 50.0),
                mark_price,
                idempotency_key=idem_key,
                notes=reasoning,
                now=ref_now,
            )
            if remove_take_profit:
                PaperBroker.update_take_profit(
                    db, pos.id, 0.0, idempotency_key=f"{idem_key}:rmtp", notes=reasoning, now=ref_now
                )
            elif new_take_profit is not None:
                PaperBroker.update_take_profit(
                    db, pos.id, float(new_take_profit), idempotency_key=f"{idem_key}:exttp", notes=reasoning, now=ref_now
                )
        elif act == "MOVE_SL":
            PaperBroker.move_stop_loss(
                db,
                pos.id,
                float(new_stop_loss),
                idempotency_key=idem_key,
                notes=reasoning,
                now=ref_now,
            )
            if remove_take_profit:
                PaperBroker.update_take_profit(
                    db, pos.id, 0.0, idempotency_key=f"{idem_key}:rmtp", notes=reasoning, now=ref_now
                )
            elif new_take_profit is not None:
                PaperBroker.update_take_profit(
                    db, pos.id, float(new_take_profit), idempotency_key=f"{idem_key}:exttp", notes=reasoning, now=ref_now
                )
        elif act == "CLOSE_NOW":
            PaperBroker.close_position(
                db,
                cfg,
                pos.id,
                mark_price,
                close_reason="AI_CLOSE",
                action_name="CLOSE_NOW",
                idempotency_key=idem_key,
                notes=reasoning,
                now=ref_now,
            )

        emit_agent_event(
            "risk_broker",
            "SUCCESS",
            f"Paper #{pos.id}: {act} dieksekusi",
            symbol=pos.symbol,
            detail=f"Mark {mark_price:g}",
            handoff_to="position_manager_routine" if act in ("MOVE_SL", "PARTIAL_CLOSE") else None,
            handoff_label=f"Update #{pos.id}" if act in ("MOVE_SL", "PARTIAL_CLOSE") else "",
            meta={"venue": "PAPER"},
        )
        log_row = record_ai_decision_log(
            db,
            **usage_columns(llm_usage),
            decision_type="POSITION_MGMT",
            symbol=pos.symbol,
            setup_id=pos.setup_id,
            position_id=f"paper:{pos.id}",
            mode=mode,
            provider_used=provider_used,
            model_used=model_used,
            input_snapshot_json=input_snapshot,
            ai_action=act,
            reasoning=reasoning,
            key_risks_json=key_risks,
            risk_check_passed=True,
            execution_status="EXECUTED",
            idempotency_key=idem_key,
        )
        return ExecutionOutcome(
            execution_status="EXECUTED",
            mode=mode,
            risk_check_passed=True,
            reason=f"Aksi {act} berhasil dieksekusi di PaperBroker",
            idempotency_key=idem_key,
            decision_log_id=log_row.id,
            paper_position_id=pos.id,
        )

    @staticmethod
    def route_setup_from_scanner(
        db: Session,
        setup: TradeSetup,
        *,
        current_price: Optional[float] = None,
        spread_pct: Optional[float] = None,
        now: Optional[datetime] = None,
    ) -> Optional[ExecutionOutcome]:
        """Auto-route a newly validated scanner TradeSetup into Paper / Semi-Auto when automation is enabled."""
        cfg = get_or_create_automation_config(db)
        mode = str(cfg.mode or "OFF").upper()
        if not cfg.enabled or mode == "OFF":
            return None
        if str(setup.decision or "").upper() not in ("LONG", "SHORT"):
            return None

        return ExecutionRouter.route_entry(
            db,
            symbol=setup.symbol,
            direction=setup.decision,
            entry_type=setup.entry_type,
            entry_price=float(setup.entry_price),
            stop_loss=float(setup.stop_loss),
            take_profit=float(setup.take_profit),
            confidence=float(setup.confidence),
            current_price=current_price,
            spread_pct=spread_pct,
            setup_id=setup.id,
            reasoning=setup.rationale,
            provider_used=setup.llm_provider,
            model_used=setup.llm_model,
            idempotency_key=f"scanner_setup:{setup.id}",
            now=now,
        )
