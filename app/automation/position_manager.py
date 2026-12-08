"""Event-Driven AI Position Manager Agent (HOLD | PARTIAL_CLOSE | MOVE_SL | CLOSE_NOW)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import json
import logging
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from ..ai.analyzer import (
    _build_llm_request,
    _extract_choice_fields,
    _extract_json_content,
    _is_llm_body_error,
    _post_llm_with_temp_fallback,
)
from ..config import PROMPTS_DIR
from ..core.runtime_settings import resolve_runtime_settings
from ..models import AutomationConfig, PaperOrder, PaperPosition, TradeSetup, utcnow
from .config import get_or_create_automation_config, resolve_agent_llm_config
from .entry_agent import _collect_macro_context
from .execution_router import ExecutionOutcome, ExecutionRouter
from .paper_broker import ACTIVE_PAPER_STATUSES, PaperBroker
from .risk_engine import ALLOWED_POSITION_ACTIONS

log = logging.getLogger(__name__)

POSITION_MANAGER_PROMPT_FILE = PROMPTS_DIR / "automation_position_manager.txt"
CRITICAL_TRIGGERS = {
    "INVALIDATION_SIGNAL",
    "BTC_SHOCK",
    "MANUAL_TRIGGER",
    "PRICE_RAN_AWAY",
    "SL_BREACHED_BEFORE_FILL",
    "SETUP_EXPIRED",
}
PNL_MILESTONES_TP = (25, 50, 75)

_FALLBACK_PM_PROMPT = (
    "You are a disciplined crypto futures Position Manager Agent. "
    'Return strict JSON only: {"action":"HOLD|PARTIAL_CLOSE|MOVE_SL|CLOSE_NOW",'
    '"confidence":0-100,"new_stop_loss":null,"partial_close_pct":null,'
    '"move_sl_to_bep":false,"severe_invalidation":false,"reasoning":"...","key_risks":["..."]}.'
)


@dataclass
class PositionTrigger:
    """Deterministic event trigger deciding whether to invoke Position Manager Agent."""

    trigger_type: str  # CANDLE_CLOSE | PNL_MILESTONE | INVALIDATION_SIGNAL | BTC_SHOCK | MANUAL_TRIGGER
    detail: str
    is_critical: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "trigger_type": self.trigger_type,
            "detail": self.detail,
            "is_critical": self.is_critical,
        }


@dataclass
class PositionManagerDecision:
    """Strict structured output from the Position Manager Agent."""

    action: str  # HOLD | PARTIAL_CLOSE | MOVE_SL | CLOSE_NOW
    confidence: float
    new_stop_loss: Optional[float] = None
    new_take_profit: Optional[float] = None
    remove_take_profit: bool = False
    partial_close_pct: Optional[float] = None
    move_sl_to_bep: bool = False
    severe_invalidation: bool = False
    reasoning: str = ""
    key_risks: list[str] = field(default_factory=list)
    provider_used: str = ""
    model_used: str = ""
    role_used: str = "position_manager"
    input_snapshot: dict[str, Any] = field(default_factory=dict)
    raw_error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "confidence": round(self.confidence, 2),
            "new_stop_loss": self.new_stop_loss,
            "new_take_profit": self.new_take_profit,
            "remove_take_profit": self.remove_take_profit,
            "partial_close_pct": self.partial_close_pct,
            "move_sl_to_bep": self.move_sl_to_bep,
            "severe_invalidation": self.severe_invalidation,
            "reasoning": self.reasoning,
            "key_risks": self.key_risks,
            "provider_used": self.provider_used,
            "model_used": self.model_used,
            "role_used": self.role_used,
            "raw_error": self.raw_error,
        }


def load_position_manager_prompt() -> str:
    """Load system prompt from prompts/automation_position_manager.txt with fallback."""
    try:
        if POSITION_MANAGER_PROMPT_FILE.exists():
            txt = POSITION_MANAGER_PROMPT_FILE.read_text(encoding="utf-8").strip()
            if txt:
                return txt
    except Exception as exc:
        log.warning("Failed reading %s: %s", POSITION_MANAGER_PROMPT_FILE, exc)
    return _FALLBACK_PM_PROMPT


def compute_position_progress(
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    current_price: float,
) -> tuple[float, float]:
    """Compute (progress_to_tp_pct, drawdown_to_sl_pct) relative to initial distances."""
    dir_u = str(direction or "LONG").upper()
    if entry_price <= 0 or current_price <= 0:
        return 0.0, 0.0

    tp_dist = abs(take_profit - entry_price)
    sl_dist = abs(entry_price - stop_loss)

    if dir_u == "LONG":
        move = current_price - entry_price
    else:
        move = entry_price - current_price

    tp_pct = (move / tp_dist) * 100.0 if (move > 0 and tp_dist > 0) else 0.0
    sl_pct = (abs(move) / sl_dist) * 100.0 if (move < 0 and sl_dist > 0) else 0.0
    return round(tp_pct, 2), round(sl_pct, 2)


def detect_position_trigger(
    *,
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    current_price: float,
    candle_closed: bool = False,
    invalidation_status: Optional[str] = None,
    btc_move_15m_pct: Optional[float] = None,
    btc_reversal_direction: Optional[str] = None,
) -> Optional[PositionTrigger]:
    """Pure deterministic trigger evaluator (0 LLM tokens) to avoid polling AI every second."""
    dir_u = str(direction or "LONG").upper()

    # 1. BTC Shock / Opposing Reversal (Critical)
    rev = str(btc_reversal_direction or "").strip().upper()
    if (rev == "DOWN" and dir_u == "LONG") or (rev == "UP" and dir_u == "SHORT"):
        return PositionTrigger(
            trigger_type="BTC_SHOCK",
            detail=f"BTC reversal {rev} berlawanan dengan posisi {dir_u}",
            is_critical=True,
        )
    if btc_move_15m_pct is not None and abs(float(btc_move_15m_pct)) >= 1.5:
        return PositionTrigger(
            trigger_type="BTC_SHOCK",
            detail=f"Pergerakan tajam BTC 15m sebesar {float(btc_move_15m_pct):+.2f}%",
            is_critical=True,
        )

    # 2. Structural Invalidation Signal (Critical)
    inv = str(invalidation_status or "").strip().upper()
    if inv in ("WARNING", "INVALIDATED"):
        return PositionTrigger(
            trigger_type="INVALIDATION_SIGNAL",
            detail=f"Invalidation checker melaporkan status {inv}",
            is_critical=True,
        )

    # 3. PnL Milestone (+25% / +50% / +75% to TP, or -50% drawdown to SL)
    tp_pct, sl_pct = compute_position_progress(dir_u, entry_price, stop_loss, take_profit, current_price)
    if sl_pct >= 50.0:
        return PositionTrigger(
            trigger_type="PNL_MILESTONE",
            detail=f"Drawdown mencapai -{sl_pct:.1f}% dari jarak SL",
            is_critical=True,
        )
    for milestone in reversed(PNL_MILESTONES_TP):
        if tp_pct >= milestone:
            return PositionTrigger(
                trigger_type="PNL_MILESTONE",
                detail=f"Profit mencapai +{tp_pct:.1f}% menuju TP (milestone +{milestone}%)",
                is_critical=False,
            )

    # 4. Execution Timeframe Candle Close (Routine)
    if candle_closed:
        return PositionTrigger(
            trigger_type="CANDLE_CLOSE",
            detail="Evaluasi rutin penutupan candle timeframe eksekusi",
            is_critical=False,
        )

    return None


def detect_pending_order_trigger(
    *,
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    current_price: float,
    waiting_minutes: float = 0.0,
    candle_closed: bool = False,
    invalidation_status: Optional[str] = None,
    btc_move_15m_pct: Optional[float] = None,
    btc_reversal_direction: Optional[str] = None,
    setup_expired: bool = False,
) -> Optional[PositionTrigger]:
    """Deterministic trigger evaluator (0 LLM tokens) for PENDING unfilled LIMIT orders."""
    dir_u = str(direction or "LONG").upper()

    # 1. Setup expired past its planned horizon
    if setup_expired:
        return PositionTrigger(
            trigger_type="SETUP_EXPIRED",
            detail="Order LIMIT PENDING sudah melewati batas waktu kedaluwarsa setup",
            is_critical=True,
        )

    # 2. Price breached SL level before LIMIT order was even filled
    if current_price > 0 and stop_loss > 0:
        if (dir_u == "LONG" and current_price <= stop_loss) or (
            dir_u == "SHORT" and current_price >= stop_loss
        ):
            return PositionTrigger(
                trigger_type="SL_BREACHED_BEFORE_FILL",
                detail=f"Harga ({current_price:g}) sudah menembus level SL ({stop_loss:g}) sebelum LIMIT terisi",
                is_critical=True,
            )

    # 3. Price ran away far toward/past TP without filling LIMIT (stale limit / missed entry)
    tp_pct, _ = compute_position_progress(dir_u, entry_price, stop_loss, take_profit, current_price)
    if tp_pct >= 50.0:
        return PositionTrigger(
            trigger_type="PRICE_RAN_AWAY",
            detail=f"Harga sudah lari +{tp_pct:.1f}% menuju/melewati TP tanpa menjemput LIMIT entry ({entry_price:g})",
            is_critical=True,
        )

    # 4. Opposing BTC shock / reversal
    rev = str(btc_reversal_direction or "").strip().upper()
    if (rev == "DOWN" and dir_u == "LONG") or (rev == "UP" and dir_u == "SHORT"):
        return PositionTrigger(
            trigger_type="BTC_SHOCK",
            detail=f"BTC reversal {rev} berlawanan dengan order LIMIT {dir_u}",
            is_critical=True,
        )
    if btc_move_15m_pct is not None and abs(float(btc_move_15m_pct)) >= 1.5:
        return PositionTrigger(
            trigger_type="BTC_SHOCK",
            detail=f"Pergerakan tajam BTC 15m sebesar {float(btc_move_15m_pct):+.2f}%",
            is_critical=True,
        )

    # 5. Optional deterministic invalidation signal
    inv = str(invalidation_status or "").strip().upper()
    if inv in ("WARNING", "INVALIDATED"):
        return PositionTrigger(
            trigger_type="INVALIDATION_SIGNAL",
            detail=f"Invalidation checker melaporkan status {inv}",
            is_critical=True,
        )

    # 6. Routine candle close check for pending limit waiting >= 30m
    if candle_closed and waiting_minutes >= 30.0:
        return PositionTrigger(
            trigger_type="CANDLE_CLOSE",
            detail=f"Evaluasi rutin order LIMIT PENDING (sudah menunggu {waiting_minutes:.0f} menit)",
            is_critical=False,
        )

    return None


def _build_pm_response_format() -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "position_manager_decision",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["HOLD", "CANCEL_ORDER", "PARTIAL_CLOSE", "MOVE_SL", "CLOSE_NOW"],
                    },
                    "confidence": {"type": "number"},
                    "new_stop_loss": {"type": ["number", "null"]},
                    "new_take_profit": {"type": ["number", "null"]},
                    "remove_take_profit": {"type": "boolean"},
                    "partial_close_pct": {"type": ["number", "null"]},
                    "move_sl_to_bep": {"type": "boolean"},
                    "severe_invalidation": {"type": "boolean"},
                    "reasoning": {"type": "string"},
                    "key_risks": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "action",
                    "confidence",
                    "new_stop_loss",
                    "new_take_profit",
                    "remove_take_profit",
                    "partial_close_pct",
                    "move_sl_to_bep",
                    "severe_invalidation",
                    "reasoning",
                    "key_risks",
                ],
            },
        },
    }


def _parse_pm_json(
    raw_content: str,
    *,
    provider_used: str,
    model_used: str,
    role_used: str,
    input_snapshot: dict[str, Any],
) -> PositionManagerDecision:
    extracted = _extract_json_content(raw_content)
    parsed = json.loads(extracted)
    if not isinstance(parsed, dict):
        raise ValueError("Respons Position Manager bukan objek JSON")

    raw_action = str(parsed.get("action") or "HOLD").strip().upper()
    action = raw_action if raw_action in ALLOWED_POSITION_ACTIONS else "HOLD"

    try:
        confidence = max(0.0, min(100.0, float(parsed.get("confidence", 0.0))))
    except (TypeError, ValueError):
        confidence = 0.0

    new_sl = parsed.get("new_stop_loss")
    if new_sl is not None:
        try:
            new_sl = float(new_sl)
            if new_sl <= 0:
                new_sl = None
        except (TypeError, ValueError):
            new_sl = None

    new_tp = parsed.get("new_take_profit")
    if new_tp is not None:
        try:
            new_tp = float(new_tp)
            if new_tp <= 0:
                new_tp = None
        except (TypeError, ValueError):
            new_tp = None
    remove_tp = bool(parsed.get("remove_take_profit", False))
    if remove_tp:
        new_tp = None

    partial_pct = parsed.get("partial_close_pct")
    if partial_pct is not None:
        try:
            partial_pct = float(partial_pct)
            if partial_pct <= 0 or partial_pct >= 100:
                partial_pct = None
        except (TypeError, ValueError):
            partial_pct = None

    reasoning = str(parsed.get("reasoning") or "").strip()[:1000] or "Keputusan Position Manager Agent"
    raw_risks = parsed.get("key_risks")
    key_risks = [str(x).strip()[:200] for x in raw_risks if str(x).strip()][:6] if isinstance(raw_risks, list) else []

    return PositionManagerDecision(
        action=action,
        confidence=confidence,
        new_stop_loss=new_sl,
        new_take_profit=new_tp,
        remove_take_profit=remove_tp,
        partial_close_pct=partial_pct,
        move_sl_to_bep=bool(parsed.get("move_sl_to_bep", False)),
        severe_invalidation=bool(parsed.get("severe_invalidation", False)),
        reasoning=reasoning,
        key_risks=key_risks,
        provider_used=provider_used,
        model_used=model_used,
        role_used=role_used,
        input_snapshot=input_snapshot,
    )


async def evaluate_position_with_ai(
    db: Session,
    position_payload: dict[str, Any],
    trigger: PositionTrigger,
    *,
    macro_context: Optional[dict[str, Any]] = None,
    setup_context: Optional[dict[str, Any]] = None,
    cfg: Optional[AutomationConfig] = None,
    client: Optional[httpx.AsyncClient] = None,
    timeout_seconds: Optional[int] = None,
) -> PositionManagerDecision:
    """Invoke Position Manager Agent using 2-tier model selection (routine vs critical).

    Fail-safe: on missing credentials, HTTP error, or invalid JSON, always returns `HOLD`.
    """
    eff_cfg = cfg or get_or_create_automation_config(db)
    role = "position_manager" if (trigger.is_critical or trigger.trigger_type in CRITICAL_TRIGGERS) else "position_manager_routine"
    llm_cfg = resolve_agent_llm_config(db, role, cfg=eff_cfg)
    provider = llm_cfg.get("provider", "commandcode")
    model_id = llm_cfg.get("model_id", "")

    eff_macro = macro_context if macro_context is not None else _collect_macro_context(db)
    input_snapshot = {
        "trigger": trigger.to_dict(),
        "position": position_payload,
        "macro_context": eff_macro,
        "setup_context": setup_context or {},
    }

    api_key = (llm_cfg.get("api_key") or "").strip()
    base_url = (llm_cfg.get("base_url") or "").strip()
    if not api_key or not base_url:
        return PositionManagerDecision(
            action="HOLD",
            confidence=0.0,
            reasoning=f"Fail-safe HOLD: API key atau base_url provider '{provider}' belum terkonfigurasi.",
            key_risks=["LLM belum dikonfigurasi"],
            provider_used=provider,
            model_used=model_id,
            role_used=role,
            input_snapshot=input_snapshot,
            raw_error="MISSING_LLM_CREDENTIALS",
        )

    system_prompt = load_position_manager_prompt()
    user_prompt = (
        "Evaluasi posisi aktif berikut dan putuskan satu aksi (HOLD / PARTIAL_CLOSE / MOVE_SL / CLOSE_NOW). "
        "Jawab HANYA dalam format JSON ketat sesuai schema.\n\n"
        f"{json.dumps(input_snapshot, ensure_ascii=False)}"
    )

    rt_cfg = resolve_runtime_settings(db)
    eff_timeout = int(timeout_seconds or rt_cfg.get("llm_timeout_seconds") or 45)
    endpoint_url, headers, payload, _api_format = _build_llm_request(
        provider=provider,
        base_url=base_url,
        api_key=api_key,
        model_id=model_id,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        max_tokens=800,
        temperature=0.1,
        api_format=llm_cfg.get("api_format"),
        response_format=_build_pm_response_format(),
    )

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(eff_timeout))
        own_client = True

    try:
        resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload)
        if resp.is_error:
            err = f"HTTP {resp.status_code}: {resp.text[:250]}"
            log.warning("Position Manager LLM error (%s/%s): %s", provider, model_id, err)
            return PositionManagerDecision(
                action="HOLD",
                confidence=0.0,
                reasoning=f"Fail-safe HOLD: panggilan LLM gagal ({err[:140]}).",
                key_risks=["LLM request error"],
                provider_used=provider,
                model_used=model_id,
                role_used=role,
                input_snapshot=input_snapshot,
                raw_error=err,
            )

        raw_json = resp.json()
        body_err = _is_llm_body_error(raw_json)
        if body_err:
            return PositionManagerDecision(
                action="HOLD",
                confidence=0.0,
                reasoning=f"Fail-safe HOLD: LLM body error ({body_err[:140]}).",
                key_risks=["LLM body error"],
                provider_used=provider,
                model_used=model_id,
                role_used=role,
                input_snapshot=input_snapshot,
                raw_error=body_err,
            )

        content, _finish_reason, _err_detail = _extract_choice_fields(raw_json)
        if not content or not content.strip():
            return PositionManagerDecision(
                action="HOLD",
                confidence=0.0,
                reasoning="Fail-safe HOLD: respons LLM kosong.",
                key_risks=["Empty LLM response"],
                provider_used=provider,
                model_used=model_id,
                role_used=role,
                input_snapshot=input_snapshot,
                raw_error="EMPTY_CONTENT",
            )

        return _parse_pm_json(
            content,
            provider_used=provider,
            model_used=model_id,
            role_used=role,
            input_snapshot=input_snapshot,
        )
    except Exception as exc:
        err_str = str(exc)[:250]
        log.warning("Position Manager failed for %s: %s", position_payload.get("symbol"), err_str)
        return PositionManagerDecision(
            action="HOLD",
            confidence=0.0,
            reasoning=f"Fail-safe HOLD: gagal memproses keputusan AI ({err_str[:140]}).",
            key_risks=["AI parse/runtime error"],
            provider_used=provider,
            model_used=model_id,
            role_used=role,
            input_snapshot=input_snapshot,
            raw_error=err_str,
        )
    finally:
        if own_client:
            await client.aclose()


async def manage_paper_position(
    db: Session,
    paper_position_id: int,
    mark_price: float,
    *,
    trigger: Optional[PositionTrigger] = None,
    client: Optional[httpx.AsyncClient] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Evaluate a live PaperPosition with Position Manager Agent and route through ExecutionRouter."""
    ref_now = now or utcnow()
    cfg = get_or_create_automation_config(db)
    pos = db.get(PaperPosition, paper_position_id)
    if pos is None:
        raise ValueError(f"PaperPosition #{paper_position_id} tidak ditemukan")
    if pos.status not in ("PENDING", *ACTIVE_PAPER_STATUSES):
        return {
            "position_id": pos.id,
            "skipped": True,
            "reason": f"Posisi tidak aktif/pending (status={pos.status})",
        }

    is_pending = pos.status == "PENDING"
    entry_px = float(pos.avg_entry_price or pos.requested_entry_price)
    sl = float(pos.stop_loss)
    init_sl = float(pos.initial_stop_loss)
    tp = float(pos.take_profit)
    tp_pct, sl_pct = compute_position_progress(pos.direction, entry_px, init_sl, tp, mark_price)

    opened_ref = pos.opened_at or pos.created_at
    held_minutes = round(max(0.0, (ref_now - opened_ref).total_seconds() / 60.0), 1)
    init_q = float(pos.initial_qty or 0.0)
    rem_q = float(pos.remaining_qty or 0.0)
    rem_pct = round((rem_q / init_q) * 100.0, 1) if init_q > 0 else 100.0

    setup_ctx: dict[str, Any] = {}
    if pos.setup_id:
        setup = db.get(TradeSetup, pos.setup_id)
        if setup is not None:
            setup_ctx = {
                "strategy_used": setup.strategy_used,
                "rationale": setup.rationale,
                "invalidation_reason": setup.invalidation_reason,
                "invalidation_status": setup.invalidation_status,
                "invalidation_detail": setup.invalidation_detail,
                "expires_at": setup.expires_at.isoformat() if setup.expires_at else None,
            }

    eff_trigger = trigger or PositionTrigger(
        trigger_type="MANUAL_TRIGGER",
        detail="Evaluasi manual Position Manager Agent",
        is_critical=True,
    )

    pos_payload = {
        "position_id": f"paper:{pos.id}",
        "order_lifecycle": "PENDING_LIMIT_UNFILLED" if is_pending else "ACTIVE_POSITION",
        "allowed_actions_now": ["HOLD", "CANCEL_ORDER"] if is_pending else ["HOLD", "PARTIAL_CLOSE", "MOVE_SL", "CLOSE_NOW"],
        "symbol": pos.symbol,
        "direction": pos.direction,
        "status": pos.status,
        "entry_price": entry_px,
        "current_price": mark_price,
        "stop_loss": sl,
        "initial_stop_loss": init_sl,
        "take_profit": tp,
        "remaining_pct": rem_pct,
        "unrealized_pnl_usdt": round(float(pos.unrealized_pnl_usdt or 0.0), 4),
        "realized_pnl_usdt": round(float(pos.realized_pnl_usdt or 0.0), 4),
        "progress_to_tp_pct": tp_pct,
        "drawdown_to_sl_pct": sl_pct,
        "held_minutes": held_minutes,
    }

    ai_dec = await evaluate_position_with_ai(
        db,
        pos_payload,
        eff_trigger,
        setup_context=setup_ctx,
        cfg=cfg,
        client=client,
    )

    # Normalize action if AI evaluated a PENDING unfilled order
    effective_action = ai_dec.action
    if is_pending:
        if effective_action == "CLOSE_NOW":
            effective_action = "CANCEL_ORDER"
        elif effective_action not in ("HOLD", "CANCEL_ORDER"):
            effective_action = "HOLD"
        ai_dec.action = effective_action

    outcome: ExecutionOutcome = ExecutionRouter.route_position_action(
        db,
        paper_position_id=pos.id,
        action=effective_action,
        mark_price=mark_price,
        new_stop_loss=ai_dec.new_stop_loss,
        new_take_profit=ai_dec.new_take_profit,
        remove_take_profit=ai_dec.remove_take_profit,
        partial_close_pct=ai_dec.partial_close_pct,
        move_sl_to_bep=ai_dec.move_sl_to_bep,
        severe_invalidation=ai_dec.severe_invalidation,
        reasoning=ai_dec.reasoning,
        key_risks=ai_dec.key_risks,
        provider_used=ai_dec.provider_used,
        model_used=ai_dec.model_used,
        input_snapshot=ai_dec.input_snapshot,
        now=ref_now,
    )
    if outcome.execution_status == "PENDING_APPROVAL" and not outcome.deduplicated and outcome.decision_log_id:
        try:
            from .telegram_bot import notify_pending_approval_if_enabled

            await notify_pending_approval_if_enabled(db, outcome.decision_log_id)
        except Exception as exc:
            log.warning("Failed to send Telegram SEMI_AUTO position approval prompt: %s", exc)

    # Optional follow-up: if PARTIAL_CLOSE executed and AI requested move_sl_to_bep=True
    bep_moved = False
    if ai_dec.action == "PARTIAL_CLOSE" and ai_dec.move_sl_to_bep and outcome.execution_status == "EXECUTED":
        db.refresh(pos)
        bep_px = round(entry_px * 1.001, 8) if pos.direction == "LONG" else round(entry_px * 0.999, 8)
        cur_sl = float(pos.stop_loss)
        tightens = (pos.direction == "LONG" and bep_px > cur_sl and bep_px < mark_price) or (
            pos.direction == "SHORT" and bep_px < cur_sl and bep_px > mark_price
        )
        if tightens:
            PaperBroker.move_stop_loss(
                db,
                pos.id,
                bep_px,
                notes=f"Auto SL->BEP after AI PARTIAL_CLOSE ({bep_px:g})",
                now=ref_now,
            )
            bep_moved = True

    return {
        "position_id": pos.id,
        "trigger": eff_trigger.to_dict(),
        "decision": ai_dec.to_dict(),
        "execution": outcome.to_dict(),
        "bep_moved": bep_moved,
    }


def compute_ai_vs_static_comparison(db: Session) -> dict[str, Any]:
    """Compare closed PaperPositions managed actively by AI vs static hold-to-TP/SL exits."""
    closed = db.query(PaperPosition).filter(PaperPosition.status == "CLOSED").all()
    if not closed:
        empty = {"trades": 0, "wins": 0, "losses": 0, "winrate_pct": 0.0, "total_pnl_usdt": 0.0, "avg_pnl_usdt": 0.0, "profit_factor": 0.0}
        return {"ai_managed": dict(empty), "static_rules": dict(empty)}

    ai_action_pos_ids = {
        row[0]
        for row in db.query(PaperOrder.position_id)
        .filter(PaperOrder.action.in_(("PARTIAL_CLOSE", "MOVE_SL", "CLOSE_NOW")))
        .distinct()
        .all()
    }

    ai_group = [p for p in closed if p.id in ai_action_pos_ids or p.close_reason == "AI_CLOSE"]
    static_group = [p for p in closed if p.id not in ai_action_pos_ids and p.close_reason != "AI_CLOSE"]

    def _stats(items: list[PaperPosition]) -> dict[str, Any]:
        wins = 0
        losses = 0
        gp = 0.0
        gl = 0.0
        total_pnl = 0.0
        for p in items:
            pnl = float(p.realized_pnl_usdt or 0.0)
            total_pnl += pnl
            if pnl > 0.01:
                wins += 1
                gp += pnl
            elif pnl < -0.01:
                losses += 1
                gl += abs(pnl)
        decided = wins + losses
        return {
            "trades": len(items),
            "wins": wins,
            "losses": losses,
            "winrate_pct": round((wins / decided) * 100.0, 2) if decided > 0 else 0.0,
            "total_pnl_usdt": round(total_pnl, 4),
            "avg_pnl_usdt": round(total_pnl / len(items), 4) if items else 0.0,
            "profit_factor": round(gp / gl, 3) if gl > 0 else (round(gp, 3) if gp > 0 else 0.0),
        }

    return {
        "ai_managed": _stats(ai_group),
        "static_rules": _stats(static_group),
    }
