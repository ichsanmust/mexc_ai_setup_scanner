"""Event-Driven AI Position Manager Agent (HOLD | PARTIAL_CLOSE | MOVE_SL | CLOSE_NOW)."""

from __future__ import annotations

import asyncio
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
from ..config import AI_AUTOMATION_PROMPTS_DIR
from ..core.agent_activity import emit_agent_event
from ..core.runtime_settings import resolve_runtime_settings
from ..models import AIDecisionLog, AutomationConfig, PaperOrder, PaperPosition, TradeSetup, utcnow
from .config import (
    get_or_create_automation_config,
    get_semi_auto_reject_cooldown_minutes,
    resolve_agent_llm_config,
)
from .entry_agent import _collect_macro_context
from .execution_router import ExecutionOutcome, ExecutionRouter
from .paper_broker import ACTIVE_PAPER_STATUSES, PaperBroker
from .risk_engine import ALLOWED_POSITION_ACTIONS, extract_llm_usage

log = logging.getLogger(__name__)

POSITION_MANAGER_PROMPT_FILE = AI_AUTOMATION_PROMPTS_DIR / "position_manager.txt"
CRITICAL_TRIGGERS = {
    "INVALIDATION_SIGNAL",
    "BTC_SHOCK",
    "MANUAL_TRIGGER",
    "PRICE_RAN_AWAY",
    "SL_BREACHED_BEFORE_FILL",
    "SETUP_EXPIRED",
}
# +25% milestone removed (paper 7-11 Des 2026: 112 LLM calls -> 91 HOLD, the rest mostly SL->BEP, which replay shows
# lowers results). Profit milestones now start where PARTIAL_CLOSE is allowed (+50%).
PNL_MILESTONES_TP = (50, 75)
DRAWDOWN_MILESTONE_SL_PCT = 75.0
MIN_NORMAL_PARTIAL_TP_PCT = 50.0
MAX_NORMAL_PARTIAL_CLOSE_PCT = 50.0
# Anti-BEP guardrail: on non-critical triggers, a MOVE_SL that locks <= this many R beyond entry (BEP zone or loss zone)
# is turned into HOLD. Replay (MEXC + Gate.io, TP <= 2R): SL->BEP without partial -3.5R / -1.5R vs holding to SL/TP.
BEP_ZONE_MAX_LOCK_R = 0.25
# Counterfactual hold-to-TP baseline caps the original TP at 2R (scanner TP cap since 2026-12; analyze_automation.py)
COUNTERFACTUAL_TP_CAP_R = 2.0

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
    llm_usage: dict[str, int] = field(default_factory=dict)  # prompt/completion tokens of the LLM call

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
    """Load system prompt from prompts/ai_automation/position_manager.txt with fallback."""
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


def compute_sl_lock_r(direction: str, entry_price: float, initial_stop_loss: float, new_stop_loss: float) -> Optional[float]:
    """R locked by a stop level relative to entry (initial risk = 1R): 0 = BEP, negative = still in loss zone."""
    risk = abs(float(entry_price) - float(initial_stop_loss))
    if risk <= 0 or entry_price <= 0:
        return None
    move = (float(new_stop_loss) - float(entry_price)) if str(direction or "LONG").upper() == "LONG" else (
        float(entry_price) - float(new_stop_loss)
    )
    return round(move / risk, 4)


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

    # 3. PnL Milestone (+50% / +75% to TP, or routine check at -75% drawdown to SL)
    # Drawdown without BTC_SHOCK / INVALIDATED is NOT marked critical so AI respects initial SL breathing room.
    tp_pct, sl_pct = compute_position_progress(dir_u, entry_price, stop_loss, take_profit, current_price)
    if sl_pct >= DRAWDOWN_MILESTONE_SL_PCT:
        return PositionTrigger(
            trigger_type="PNL_MILESTONE",
            detail=(
                f"Evaluasi rutin: floating drawdown -{sl_pct:.1f}% dari jarak SL awal "
                "(tanpa sinyal BTC shock/invalidasi — hormati SL awal jika struktur utuh)"
            ),
            is_critical=False,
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


def _salvage_truncated_pm_json(text: str) -> Optional[dict[str, Any]]:
    """Best-effort recovery of leading fields from a truncated JSON object; None if `action` missing."""
    import re

    m_action = re.search(r'"action"\s*:\s*"([A-Za-z_]+)"', text)
    if not m_action:
        return None
    out: dict[str, Any] = {"action": m_action.group(1)}
    for key in ("confidence", "new_stop_loss", "new_take_profit", "partial_close_pct"):
        m = re.search(rf'"{key}"\s*:\s*(-?\d+(?:\.\d+)?)', text)
        if m:
            out[key] = float(m.group(1))
    for key in ("remove_take_profit", "move_sl_to_bep", "severe_invalidation"):
        m = re.search(rf'"{key}"\s*:\s*(true|false)', text)
        if m:
            out[key] = m.group(1) == "true"
    m_reason = re.search(r'"reasoning"\s*:\s*"((?:[^"\\]|\\.)*)', text)
    out["reasoning"] = (m_reason.group(1) if m_reason else "") + " [output AI terpotong]"
    return out


def _parse_pm_json(
    raw_content: str,
    *,
    provider_used: str,
    model_used: str,
    role_used: str,
    input_snapshot: dict[str, Any],
) -> PositionManagerDecision:
    extracted = _extract_json_content(raw_content)
    try:
        parsed = json.loads(extracted)
    except json.JSONDecodeError:
        # Salvage truncated JSON (output cut by max_tokens): recover leading scalar fields via regex
        parsed = _salvage_truncated_pm_json(extracted)
        if parsed is None:
            raise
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
        "policy": {
            "min_hold_minutes": int(eff_cfg.min_hold_minutes) if eff_cfg.min_hold_minutes is not None else 15,
            "position_action_cooldown_minutes": int(eff_cfg.position_action_cooldown_minutes) if eff_cfg.position_action_cooldown_minutes is not None else 10,
        },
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
        "Evaluasi posisi/order berikut dan putuskan satu aksi (HOLD / CANCEL_ORDER / PARTIAL_CLOSE / MOVE_SL / CLOSE_NOW). "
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
        max_tokens=2000,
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
        # Transient empty HTTP 200 body retry (can happen occasionally on proxy/Anthropic endpoints)
        if not resp.is_error and not (resp.text or "").strip():
            await asyncio.sleep(0.8)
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

        try:
            raw_json = resp.json()
        except ValueError as json_exc:
            ctype = getattr(resp, "headers", {}).get("content-type", "-") if hasattr(resp, "headers") else "-"
            snippet = (resp.text or "").strip()[:180] or "(response body kosong)"
            err = f"HTTP {resp.status_code} non-JSON ({ctype}): {snippet}"
            log.warning("Position Manager non-JSON response (%s/%s): %s | %s", provider, model_id, err, json_exc)
            return PositionManagerDecision(
                action="HOLD",
                confidence=0.0,
                reasoning=f"Fail-safe HOLD: respons server LLM bukan JSON valid ({snippet[:120]}).",
                key_risks=["Non-JSON LLM response"],
                provider_used=provider,
                model_used=model_id,
                role_used=role,
                input_snapshot=input_snapshot,
                raw_error=err,
            )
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

        pm_dec = _parse_pm_json(
            content,
            provider_used=provider,
            model_used=model_id,
            role_used=role,
            input_snapshot=input_snapshot,
        )
        pm_dec.llm_usage = extract_llm_usage(raw_json)
        return pm_dec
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

    eff_trigger = trigger or PositionTrigger(
        trigger_type="MANUAL_TRIGGER",
        detail="Evaluasi manual Position Manager Agent",
        is_critical=True,
    )

    # Anti-duplicate guard in SEMI_AUTO: do not queue a second routine approval while one is still awaiting user confirmation
    if str(cfg.mode or "").upper() in ("SEMI_AUTO", "SEMI_AUTO_LIVE") and eff_trigger.trigger_type not in (
        "MANUAL_TRIGGER",
        "INVALIDATION_SIGNAL",
        "BTC_SHOCK",
    ):
        existing_pending = (
            db.query(AIDecisionLog)
            .filter(
                AIDecisionLog.decision_type == "POSITION_MGMT",
                AIDecisionLog.position_id == f"paper:{pos.id}",
                AIDecisionLog.execution_status == "PENDING_APPROVAL",
            )
            .order_by(AIDecisionLog.id.desc())
            .first()
        )
        if existing_pending is not None:
            return {
                "position_id": pos.id,
                "skipped": True,
                "reason": (
                    f"Sudah ada keputusan #{existing_pending.id} ({existing_pending.ai_action}) "
                    f"berstatus PENDING_APPROVAL untuk Paper #{pos.id} — menunggu konfirmasi user."
                ),
            }
        # Pre-LLM Reject Cooldown guard for PENDING limit orders (only non-HOLD action is CANCEL_ORDER)
        if pos.status == "PENDING":
            reject_cd_min = get_semi_auto_reject_cooldown_minutes(db)
            if reject_cd_min > 0:
                latest_rej_cancel = (
                    db.query(AIDecisionLog)
                    .filter(
                        AIDecisionLog.decision_type == "POSITION_MGMT",
                        AIDecisionLog.position_id == f"paper:{pos.id}",
                        AIDecisionLog.ai_action == "CANCEL_ORDER",
                        AIDecisionLog.execution_status == "REJECTED",
                    )
                    .order_by(AIDecisionLog.created_at.desc(), AIDecisionLog.id.desc())
                    .first()
                )
                if latest_rej_cancel is not None and latest_rej_cancel.created_at is not None:
                    elapsed_min = (ref_now - latest_rej_cancel.created_at).total_seconds() / 60.0
                    if elapsed_min < reject_cd_min:
                        remaining = int(max(1, round(reject_cd_min - elapsed_min)))
                        return {
                            "position_id": pos.id,
                            "skipped": True,
                            "reason": (
                                f"Reject Cooldown aktif untuk CANCEL_ORDER Paper #{pos.id} "
                                f"({remaining} menit tersisa sejak penolakan #{latest_rej_cancel.id})."
                            ),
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

    pm_agent_id = (
        "position_manager_critical"
        if (eff_trigger.is_critical or eff_trigger.trigger_type in CRITICAL_TRIGGERS)
        else "position_manager_routine"
    )
    emit_agent_event(
        pm_agent_id,
        "ALERT" if eff_trigger.trigger_type == "BTC_SHOCK" else "WORKING",
        f"Evaluasi {pos.symbol} ({eff_trigger.trigger_type})",
        symbol=pos.symbol,
        detail=eff_trigger.detail[:180],
    )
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
    elif effective_action == "MOVE_SL" and ai_dec.new_stop_loss is not None:
        # Deterministic anti-panic guardrail: during calm floating drawdown (no BTC_SHOCK, not INVALIDATED, not MANUAL),
        # forbid tightening SL inside the loss zone so the initial setup SL keeps its planned breathing room.
        dir_u = str(pos.direction or "LONG").upper()
        is_in_drawdown = sl_pct > 0.0 and tp_pct <= 0.0
        sl_in_loss_zone = (dir_u == "LONG" and float(ai_dec.new_stop_loss) < entry_px) or (
            dir_u == "SHORT" and float(ai_dec.new_stop_loss) > entry_px
        )
        has_emergency = (
            eff_trigger.trigger_type in ("BTC_SHOCK", "MANUAL_TRIGGER")
            or str(setup_ctx.get("invalidation_status") or "").strip().upper() == "INVALIDATED"
        )
        if is_in_drawdown and sl_in_loss_zone and not has_emergency:
            old_req_sl = ai_dec.new_stop_loss
            effective_action = "HOLD"
            ai_dec.action = "HOLD"
            ai_dec.new_stop_loss = None
            ai_dec.reasoning = (
                f"[Guardrail Anti-Panik Drawdown] MOVE_SL di area rugi ({old_req_sl:g}) dibatalkan otomatis "
                f"karena tidak ada BTC_SHOCK maupun invalidasi struktur — hormati SL awal ({sl:g}). "
                f"Alasan AI sebelumnya: {ai_dec.reasoning}"
            )[:1000]
        # Deterministic anti-BEP guardrail: on non-critical triggers (PNL_MILESTONE / CANDLE_CLOSE), do not move SL into the
        # BEP zone (<= BEP_ZONE_MAX_LOCK_R beyond entry). Winners that retrace get stopped at BEP; hold to SL/TP instead.
        is_critical_trigger = eff_trigger.is_critical or eff_trigger.trigger_type in CRITICAL_TRIGGERS
        is_invalidated = str(setup_ctx.get("invalidation_status") or "").strip().upper() == "INVALIDATED"
        if effective_action == "MOVE_SL" and ai_dec.new_stop_loss is not None and not is_critical_trigger and not is_invalidated:
            lock_r = compute_sl_lock_r(pos.direction, entry_px, init_sl, float(ai_dec.new_stop_loss))
            if lock_r is not None and lock_r <= BEP_ZONE_MAX_LOCK_R:
                old_req_sl = ai_dec.new_stop_loss
                effective_action = "HOLD"
                ai_dec.action = "HOLD"
                ai_dec.new_stop_loss = None
                ai_dec.new_take_profit = None
                ai_dec.remove_take_profit = False
                ai_dec.reasoning = (
                    f"[Guardrail Anti-BEP] MOVE_SL ke {old_req_sl:g} (mengunci {lock_r:+.2f}R, zona BEP/rugi) dibatalkan "
                    f"pada pemicu {eff_trigger.trigger_type} — biarkan SL awal dan TP bekerja. "
                    f"Alasan AI sebelumnya: {ai_dec.reasoning}"
                )[:1000]
    elif effective_action == "PARTIAL_CLOSE":
        # Deterministic anti-over-partial guardrail: during normal conditions (no BTC_SHOCK, not INVALIDATED, not MANUAL),
        # avoid cutting position size before +50% progress to TP (HOLD, original SL kept) and cap partial at 50%.
        has_emergency = (
            eff_trigger.trigger_type in ("BTC_SHOCK", "MANUAL_TRIGGER")
            or str(setup_ctx.get("invalidation_status") or "").strip().upper() == "INVALIDATED"
        )
        if not has_emergency:
            if tp_pct < MIN_NORMAL_PARTIAL_TP_PCT:
                # No SL->BEP redirect any more (replay: BEP lowers results) — keep full size and the original SL.
                effective_action = "HOLD"
                ai_dec.action = "HOLD"
                ai_dec.partial_close_pct = None
                ai_dec.move_sl_to_bep = False
                ai_dec.reasoning = (
                    f"[Guardrail Anti-Over-Partial] Profit baru +{tp_pct:.1f}% (<+{MIN_NORMAL_PARTIAL_TP_PCT:.0f}% TP) "
                    f"tanpa BTC_SHOCK — PARTIAL_CLOSE ditahan menjadi HOLD (SL awal tetap) agar profit lebih maksimal. "
                    f"Alasan AI sebelumnya: {ai_dec.reasoning}"
                )[:1000]
            elif ai_dec.partial_close_pct is not None and float(ai_dec.partial_close_pct) > MAX_NORMAL_PARTIAL_CLOSE_PCT:
                orig_pct = float(ai_dec.partial_close_pct)
                ai_dec.partial_close_pct = MAX_NORMAL_PARTIAL_CLOSE_PCT
                ai_dec.reasoning = (
                    f"[Guardrail Anti-Over-Partial] Porsi PARTIAL_CLOSE dipangkas dari {orig_pct:g}% menjadi "
                    f"{MAX_NORMAL_PARTIAL_CLOSE_PCT:g}% agar sisa posisi tetap cukup besar mengejar TP. "
                    f"Alasan AI sebelumnya: {ai_dec.reasoning}"
                )[:1000]

    emit_agent_event(
        pm_agent_id,
        "SUCCESS",
        f"{effective_action} {pos.symbol} ({ai_dec.confidence:.0f}%)",
        symbol=pos.symbol,
        model=ai_dec.model_used,
        detail=ai_dec.reasoning[:180],
        handoff_to="risk_broker" if effective_action != "HOLD" else None,
        handoff_label=effective_action if effective_action != "HOLD" else "",
    )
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
        llm_usage=ai_dec.llm_usage,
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


def compute_ai_vs_static_comparison(db: Session, since: Optional[datetime] = None) -> dict[str, Any]:
    """Compare filled & closed PaperPositions whose exit the AI changed vs those left to the original SL/TP.

    Only positions that were actually filled count (PENDING orders cancelled by AI are reported separately),
    and each group also reports R (net PnL / risk_usdt) because USDT PnL is distorted by varying risk size.
    These are different trades, so this is descriptive; the same-trade what-if is the counterfactual.
    """
    from .shadow_metrics import is_filled, position_r, r_stats

    q = db.query(PaperPosition).filter(PaperPosition.status == "CLOSED")
    if since is not None:
        q = q.filter(PaperPosition.closed_at >= since)
    closed_all = sorted(q.all(), key=lambda p: (p.closed_at or p.created_at, p.id))
    closed = [p for p in closed_all if is_filled(p)]
    cancelled_before_fill = len(closed_all) - len(closed)

    exit_changing_ids = {
        row[0]
        for row in db.query(PaperOrder.position_id)
        .filter(PaperOrder.action.in_(("PARTIAL_CLOSE", "MOVE_SL", "CLOSE_NOW")))
        .distinct()
        .all()
    }

    ai_group = [p for p in closed if p.id in exit_changing_ids or p.close_reason == "AI_CLOSE"]
    static_group = [p for p in closed if p.id not in exit_changing_ids and p.close_reason != "AI_CLOSE"]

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
        rs = [r for r in (position_r(p) for p in items) if r is not None]
        rst = r_stats(rs)
        return {
            "trades": len(items),
            "wins": wins,
            "losses": losses,
            "winrate_pct": round((wins / decided) * 100.0, 2) if decided > 0 else 0.0,
            "total_pnl_usdt": round(total_pnl, 4),
            "avg_pnl_usdt": round(total_pnl / len(items), 4) if items else 0.0,
            "profit_factor": round(gp / gl, 3) if gl > 0 else (round(gp, 3) if gp > 0 else 0.0),
            "sum_r": rst["sum_r"],
            "avg_r": rst["avg_r"],
            "profit_factor_r": rst["profit_factor_r"],
        }

    return {
        "ai_managed": _stats(ai_group),
        "static_rules": _stats(static_group),
        "cancelled_before_fill": cancelled_before_fill,
        "since": since.isoformat() if since else None,
    }


async def compute_counterfactual_comparison(
    db: Session,
    *,
    mexc_client: Any = None,
    limit: int = 50,
    now: Optional[datetime] = None,
    since: Optional[datetime] = None,
) -> dict[str, Any]:
    """Simulate 'What-If Hold-to-Initial-TP/SL' on the exact same closed PaperPositions.

    Only filled positions of the current paper period count; the original TP is capped at
    COUNTERFACTUAL_TP_CAP_R (same 2R cap as the scanner) so old setups with far TPs are not over-credited.

    Fetches historical MEXC klines once per unique symbol on demand, checks chronologically
    whether initial_stop_loss or original take_profit would have been hit first, and compares
    actual AI-managed realized PnL vs simulated static PnL (AI Alpha).
    """
    from datetime import timezone
    from ..scanner.mexc_public import MexcPublicClient

    ref_now = now or utcnow()
    from .shadow_metrics import resolve_since

    cf_since = resolve_since(db, since)
    cf_q = db.query(PaperPosition).filter(
        PaperPosition.status == "CLOSED",
        PaperPosition.opened_at.isnot(None),  # cancelled-before-fill orders have no hold outcome to compare
    )
    if cf_since is not None:
        cf_q = cf_q.filter(PaperPosition.closed_at >= cf_since)
    closed = (
        cf_q
        .order_by(PaperPosition.closed_at.desc(), PaperPosition.id.desc())
        .limit(max(1, min(200, int(limit))))
        .all()
    )
    empty_stats = {
        "trades": 0,
        "wins": 0,
        "losses": 0,
        "winrate_pct": 0.0,
        "total_pnl_usdt": 0.0,
        "profit_factor": 0.0,
    }
    if not closed:
        return {
            "evaluated_trades": 0,
            "actual_ai": dict(empty_stats),
            "what_if_static": dict(empty_stats),
            "alpha_usdt": 0.0,
            "alpha_r": 0.0,
            "tp_cap_r": COUNTERFACTUAL_TP_CAP_R,
            "since": cf_since.isoformat() if cf_since else None,
            "saved_from_sl_count": 0,
            "items": [],
        }

    cfg = get_or_create_automation_config(db)
    taker_fee_pct = float(cfg.paper_taker_fee_pct or 0.02)

    # Preload linked TradeSetups to get original take_profit before any AI_EXTEND_TP / AI_REMOVE_TP
    setup_ids = [p.setup_id for p in closed if p.setup_id]
    setup_map: dict[int, TradeSetup] = {}
    if setup_ids:
        for s in db.query(TradeSetup).filter(TradeSetup.id.in_(setup_ids)).all():
            setup_map[s.id] = s

    def _to_ts(dt: datetime) -> int:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())

    now_ts = _to_ts(ref_now)
    oldest_by_sym: dict[str, int] = {}
    for p in closed:
        opened = p.opened_at or p.created_at or ref_now
        ots = _to_ts(opened)
        sym = str(p.symbol or "").upper()
        if sym and (sym not in oldest_by_sym or ots < oldest_by_sym[sym]):
            oldest_by_sym[sym] = ots

    own_client = False
    client = mexc_client
    if client is None:
        rt_cfg = resolve_runtime_settings(db)
        client = MexcPublicClient(
            base_url=rt_cfg.get("mexc_base_url") or None,
            proxy_url=rt_cfg.get("mexc_proxy_url") or None,
        )
        own_client = True

    kline_map: dict[str, list[dict[str, Any]]] = {}
    try:
        for sym, oldest_ts in oldest_by_sym.items():
            age_sec = max(60, now_ts - oldest_ts)
            if age_sec <= 48 * 3600:
                interval = "Min5"
            elif age_sec <= 7 * 24 * 3600:
                interval = "Min15"
            else:
                interval = "Min60"
            try:
                kline_map[sym] = await client.get_kline(
                    sym,
                    interval=interval,
                    limit=500,
                    start_ts=max(0, oldest_ts - 300),
                    end_ts=now_ts,
                )
            except Exception as exc:
                log.warning("Counterfactual kline fetch failed for %s: %s", sym, exc)
                kline_map[sym] = []
    finally:
        if own_client and hasattr(client, "close"):
            try:
                await client.close()
            except Exception:
                pass

    actual_pnls: list[float] = []
    static_pnls: list[float] = []
    saved_from_sl = 0
    items: list[dict[str, Any]] = []

    for p in closed:
        sym = str(p.symbol or "").upper()
        dir_u = str(p.direction or "LONG").upper()
        entry_px = float(p.avg_entry_price or p.requested_entry_price or 0.0)
        orig_sl = float(p.initial_stop_loss or p.stop_loss or 0.0)
        linked = setup_map.get(p.setup_id) if p.setup_id else None
        orig_tp = float(linked.take_profit) if linked and linked.take_profit else float(p.take_profit or 0.0)
        if orig_tp > 0 and entry_px > 0 and orig_sl > 0:
            cap_dist = abs(entry_px - orig_sl) * COUNTERFACTUAL_TP_CAP_R
            if abs(orig_tp - entry_px) > cap_dist:
                orig_tp = entry_px + cap_dist if dir_u == "LONG" else entry_px - cap_dist
        qty = float(p.initial_qty or 0.0)
        opened = p.opened_at or p.created_at or ref_now
        opened_ts = _to_ts(opened)
        actual_pnl = float(p.realized_pnl_usdt or 0.0)
        risk_usdt = float(p.risk_usdt or 0.0)

        candles = kline_map.get(sym, [])
        outcome = "NO_DATA"
        exit_px = float(p.last_mark_price or entry_px)

        if entry_px > 0 and orig_sl > 0 and qty > 0 and candles:
            outcome = "STILL_OPEN"
            last_close = entry_px
            for c in candles:
                cts = int(c.get("time", 0))
                if cts < opened_ts:
                    continue
                hi = float(c.get("high", 0.0))
                lo = float(c.get("low", 0.0))
                last_close = float(c.get("close", last_close))
                sl_hit = (dir_u == "LONG" and lo <= orig_sl) or (dir_u == "SHORT" and hi >= orig_sl)
                tp_hit = orig_tp > 0 and ((dir_u == "LONG" and hi >= orig_tp) or (dir_u == "SHORT" and lo <= orig_tp))
                if sl_hit:
                    outcome = "HIT_SL"
                    exit_px = orig_sl
                    break
                if tp_hit:
                    outcome = "HIT_TP"
                    exit_px = orig_tp
                    break
            if outcome == "STILL_OPEN":
                exit_px = last_close

        raw_pnl = (exit_px - entry_px) * qty if dir_u == "LONG" else (entry_px - exit_px) * qty
        est_fee = (entry_px * qty + exit_px * qty) * (taker_fee_pct / 100.0)
        static_pnl = round(raw_pnl - est_fee, 4) if outcome != "NO_DATA" else round(actual_pnl, 4)
        alpha = round(actual_pnl - static_pnl, 4)

        if outcome == "HIT_SL" and actual_pnl > static_pnl + 0.01:
            saved_from_sl += 1

        actual_pnls.append(actual_pnl)
        static_pnls.append(static_pnl)
        items.append(
            {
                "position_id": p.id,
                "symbol": sym,
                "direction": dir_u,
                "actual_reason": p.close_reason or "CLOSED",
                "actual_pnl_usdt": round(actual_pnl, 4),
                "what_if_outcome": outcome,
                "what_if_exit_price": round(exit_px, 8),
                "what_if_pnl_usdt": round(static_pnl, 4),
                "alpha_usdt": alpha,
                "risk_usdt": round(risk_usdt, 4),
                "actual_r": round(actual_pnl / risk_usdt, 3) if risk_usdt > 0 else None,
                "what_if_r": round(static_pnl / risk_usdt, 3) if risk_usdt > 0 else None,
                "alpha_r": round(alpha / risk_usdt, 3) if risk_usdt > 0 else None,
            }
        )

    def _agg(pnls: list[float]) -> dict[str, Any]:
        wins = sum(1 for x in pnls if x > 0.01)
        losses = sum(1 for x in pnls if x < -0.01)
        gp = sum(x for x in pnls if x > 0.01)
        gl = sum(abs(x) for x in pnls if x < -0.01)
        decided = wins + losses
        return {
            "trades": len(pnls),
            "wins": wins,
            "losses": losses,
            "winrate_pct": round((wins / decided) * 100.0, 2) if decided > 0 else 0.0,
            "total_pnl_usdt": round(sum(pnls), 4),
            "profit_factor": round(gp / gl, 3) if gl > 0 else (round(gp, 3) if gp > 0 else 0.0),
        }

    act_stats = _agg(actual_pnls)
    st_stats = _agg(static_pnls)
    act_rs = [it["actual_r"] for it in items if it.get("actual_r") is not None]
    st_rs = [it["what_if_r"] for it in items if it.get("what_if_r") is not None]
    act_stats["sum_r"] = round(sum(act_rs), 3)
    st_stats["sum_r"] = round(sum(st_rs), 3)
    return {
        "evaluated_trades": len(items),
        "actual_ai": act_stats,
        "what_if_static": st_stats,
        "alpha_usdt": round(act_stats["total_pnl_usdt"] - st_stats["total_pnl_usdt"], 4),
        "alpha_r": round(act_stats["sum_r"] - st_stats["sum_r"], 3),
        "tp_cap_r": COUNTERFACTUAL_TP_CAP_R,
        "since": cf_since.isoformat() if cf_since else None,
        "saved_from_sl_count": saved_from_sl,
        "items": items[:25],
    }
