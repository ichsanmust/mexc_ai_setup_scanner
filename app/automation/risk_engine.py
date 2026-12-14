"""Deterministic Hard Risk Engine & Circuit Breaker that AI agents can never bypass."""

from __future__ import annotations

from dataclasses import dataclass
import math
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..core.order_sizing import effective_paper_leverage
from ..models import AIDecisionLog, AutomationConfig, RiskCircuitEvent, utcnow
from .portfolio_state import PortfolioStateSnapshot

# Risk sizing is rounded DOWN to 4 decimals so it never exceeds max_risk_per_trade_pct.
# Before 2026-12-14 it used round(), which rounded up ~50% of the time and made the Max Risk check
# reject setups sized exactly at the limit ("Risiko 3.00% melebihi batas 3.00%").
RISK_USDT_DECIMALS = 4
RISK_USDT_TOLERANCE = 1e-4  # USDT; sub-rounding differences are not a limit breach


def risk_budget_usdt(equity_usdt: float, max_risk_pct: float, multiplier: float = 1.0) -> float:
    """Risk amount for a new trade = equity × max_risk_pct% × multiplier, floored to RISK_USDT_DECIMALS."""
    raw = float(equity_usdt) * (float(max_risk_pct) / 100.0) * float(multiplier)
    scale = 10 ** RISK_USDT_DECIMALS
    return max(0.0, math.floor(raw * scale + 1e-9) / scale)

MIN_SIZE_MULTIPLIER = 0.5
MAX_SIZE_MULTIPLIER = 1.0
ALLOWED_POSITION_ACTIONS = {"HOLD", "PARTIAL_CLOSE", "MOVE_SL", "CLOSE_NOW", "CANCEL_ORDER"}


@dataclass
class EntryRiskRequest:
    """Candidate new order request to validate against global hard risk limits."""

    symbol: str
    direction: str  # LONG | SHORT
    entry_price: float
    stop_loss: float
    take_profit: float
    confidence: float
    risk_usdt: float
    spread_pct: Optional[float] = None
    position_size_multiplier: float = 1.0
    setup_id: Optional[int] = None


@dataclass
class PositionActionRiskRequest:
    """Candidate active-position management action from Position Manager Agent."""

    symbol: str
    direction: str  # LONG | SHORT
    action: str  # HOLD | PARTIAL_CLOSE | MOVE_SL | CLOSE_NOW
    entry_price: float
    current_stop_loss: float
    new_stop_loss: Optional[float] = None
    current_price: Optional[float] = None
    opened_at: Optional[datetime] = None
    last_action_at: Optional[datetime] = None
    severe_invalidation: bool = False
    partial_close_pct: Optional[float] = None
    current_take_profit: Optional[float] = None
    new_take_profit: Optional[float] = None
    remove_take_profit: bool = False
    move_sl_to_bep: bool = False


@dataclass
class RiskCheckResult:
    """Outcome of a deterministic risk guardrail evaluation."""

    allowed: bool
    reason: str
    reject_code: Optional[str] = None
    clamped_multiplier: float = 1.0
    triggered_circuit_event: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "reject_code": self.reject_code,
            "clamped_multiplier": self.clamped_multiplier,
            "triggered_circuit_event": self.triggered_circuit_event,
        }


def _is_sl_at_bep_or_profit(direction: str, entry_price: float, sl_price: float) -> bool:
    if entry_price <= 0:
        return False
    if direction == "LONG":
        return sl_price >= entry_price * 0.9995
    return sl_price <= entry_price * 1.0005


def _validate_tp_runner_change(
    direction: str,
    req: PositionActionRiskRequest,
    effective_sl: float,
) -> Optional[RiskCheckResult]:
    """Enforce hard guardrail: extending or removing TP is ONLY allowed when SL is at BEP or in profit."""
    if not req.remove_take_profit and req.new_take_profit is None:
        return None
    if not _is_sl_at_bep_or_profit(direction, req.entry_price, effective_sl):
        return RiskCheckResult(
            allowed=False,
            reject_code="TP_CHANGE_REQUIRES_BEP_SL",
            reason=(
                "Melepas/memperpanjang TP ditolak: Stop Loss harus sudah berada di BEP "
                "atau area profit terlebih dahulu (anti-serakah)."
            ),
        )
    if not req.remove_take_profit and req.new_take_profit is not None:
        ntp = float(req.new_take_profit)
        if ntp <= 0:
            return RiskCheckResult(
                allowed=False,
                reject_code="INVALID_NEW_TP",
                reason="new_take_profit harus > 0 (atau gunakan remove_take_profit=true untuk melepas TP)",
            )
        cur_tp = float(req.current_take_profit or 0.0)
        cur_px = float(req.current_price or 0.0)
        if direction == "LONG":
            if cur_px > 0 and ntp <= cur_px:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="INVALID_NEW_TP",
                    reason=f"TP LONG baru ({ntp:g}) harus di atas harga market saat ini ({cur_px:g})",
                )
            if cur_tp > 0 and ntp <= cur_tp:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="TP_EXTEND_ONLY",
                    reason=f"TP LONG baru ({ntp:g}) harus lebih tinggi dari TP saat ini ({cur_tp:g})",
                )
        else:
            if cur_px > 0 and ntp >= cur_px:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="INVALID_NEW_TP",
                    reason=f"TP SHORT baru ({ntp:g}) harus di bawah harga market saat ini ({cur_px:g})",
                )
            if cur_tp > 0 and ntp >= cur_tp:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="TP_EXTEND_ONLY",
                    reason=f"TP SHORT baru ({ntp:g}) harus lebih rendah dari TP saat ini ({cur_tp:g})",
                )
    return None


def _next_utc_midnight(ref: datetime) -> datetime:
    return (ref + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


def clamp_position_size_multiplier(raw_multiplier: Optional[float]) -> float:
    """Hard-clamp AI size multiplier to [0.5, 1.0] so AI can never oversize a trade."""
    try:
        val = float(raw_multiplier if raw_multiplier is not None else 1.0)
    except (TypeError, ValueError):
        val = 1.0
    return round(max(MIN_SIZE_MULTIPLIER, min(MAX_SIZE_MULTIPLIER, val)), 3)


class HardRiskEngine:
    """Deterministic risk guardrails executed before any order or position mutation."""

    @staticmethod
    def evaluate_entry(
        config: AutomationConfig,
        portfolio: PortfolioStateSnapshot,
        req: EntryRiskRequest,
        *,
        now: Optional[datetime] = None,
    ) -> RiskCheckResult:
        """Validate a new entry order against all global guardrails & circuit breakers."""
        ref_now = now or utcnow()
        sym = str(req.symbol or "").strip().upper()
        direction = str(req.direction or "").strip().upper()
        clamped_mult = clamp_position_size_multiplier(req.position_size_multiplier)

        if direction not in ("LONG", "SHORT"):
            return RiskCheckResult(
                allowed=False,
                reject_code="INVALID_DIRECTION",
                reason=f"Arah order tidak valid: {direction}",
                clamped_multiplier=clamped_mult,
            )

        # 1. Global Kill Switch
        if config.kill_switch_active:
            return RiskCheckResult(
                allowed=False,
                reject_code="KILL_SWITCH_ACTIVE",
                reason=f"Global Kill Switch aktif: {config.kill_switch_reason or 'manual pause'}",
                clamped_multiplier=clamped_mult,
            )

        # 2. Automation enabled & mode check
        mode = str(config.mode or "OFF").upper()
        if not config.enabled or mode == "OFF":
            return RiskCheckResult(
                allowed=False,
                reject_code="AUTOMATION_DISABLED",
                reason=f"Automasi nonaktif (enabled={config.enabled}, mode={mode})",
                clamped_multiplier=clamped_mult,
            )

        # 3. Existing unresolved circuit breaker pause
        if portfolio.active_circuit_events:
            ev = portfolio.active_circuit_events[0]
            return RiskCheckResult(
                allowed=False,
                reject_code="CIRCUIT_BREAKER_ACTIVE",
                reason=(
                    f"Circuit breaker aktif ({ev.get('event_type')}): "
                    f"{ev.get('notes') or 'auto-entry sedang di-pause'}"
                ),
                clamped_multiplier=clamped_mult,
            )

        # 4. Max Daily Loss Limit
        max_daily_loss_pct = float(config.max_daily_loss_pct or 0.0)
        if max_daily_loss_pct > 0 and portfolio.equity_usdt > 0 and portfolio.daily_pnl_pct <= -max_daily_loss_pct:
            paused_until = _next_utc_midnight(ref_now)
            event_payload = {
                "event_type": "DAILY_LOSS_HIT",
                "trigger_value": round(portfolio.daily_pnl_pct, 4),
                "threshold_value": round(-max_daily_loss_pct, 4),
                "paused_until": paused_until,
                "notes": (
                    f"Daily PnL {portfolio.daily_pnl_pct:.2f}% menyentuh batas -{max_daily_loss_pct:.2f}%. "
                    f"Auto-entry di-pause sampai {paused_until.isoformat()} UTC."
                ),
            }
            return RiskCheckResult(
                allowed=False,
                reject_code="DAILY_LOSS_LIMIT_HIT",
                reason=event_payload["notes"],
                clamped_multiplier=clamped_mult,
                triggered_circuit_event=event_payload,
            )

        # 5. Losing Streak Cooldown
        streak_limit = int(config.losing_streak_limit or 0)
        if streak_limit > 0 and portfolio.consecutive_losses >= streak_limit:
            cooldown_min = max(1, int(config.cooldown_minutes or 240))
            paused_until = ref_now + timedelta(minutes=cooldown_min)
            event_payload = {
                "event_type": "LOSING_STREAK",
                "trigger_value": float(portfolio.consecutive_losses),
                "threshold_value": float(streak_limit),
                "paused_until": paused_until,
                "notes": (
                    f"Losing streak {portfolio.consecutive_losses}x berturut-turut (batas {streak_limit}x). "
                    f"Auto-entry di-pause {cooldown_min} menit."
                ),
            }
            return RiskCheckResult(
                allowed=False,
                reject_code="LOSING_STREAK_LIMIT_HIT",
                reason=event_payload["notes"],
                clamped_multiplier=clamped_mult,
                triggered_circuit_event=event_payload,
            )

        # 6. Max Concurrent Open Positions
        max_open = int(config.max_open_positions or 0)
        if max_open > 0 and portfolio.open_positions_count >= max_open:
            return RiskCheckResult(
                allowed=False,
                reject_code="MAX_OPEN_POSITIONS",
                reason=f"Batas maksimal posisi aktif tercapai ({portfolio.open_positions_count}/{max_open})",
                clamped_multiplier=clamped_mult,
            )

        # 7. Directional Exposure Cap
        max_same_dir = int(config.max_same_direction or 0)
        same_dir_count = portfolio.long_count if direction == "LONG" else portfolio.short_count
        if max_same_dir > 0 and same_dir_count >= max_same_dir:
            return RiskCheckResult(
                allowed=False,
                reject_code="MAX_SAME_DIRECTION",
                reason=f"Batas eksposur searah {direction} tercapai ({same_dir_count}/{max_same_dir})",
                clamped_multiplier=clamped_mult,
            )

        # 8. Duplicate active position or pending order on same symbol (regardless of strategy)
        if sym in portfolio.open_symbols or sym in portfolio.pending_symbols:
            st_label = "posisi aktif (OPEN/PARTIAL)" if sym in portfolio.open_symbols else "order LIMIT PENDING"
            return RiskCheckResult(
                allowed=False,
                reject_code="SYMBOL_ALREADY_OPEN",
                reason=f"Ditolak: {sym} sudah memiliki {st_label} — mencegah double posisi di exchange",
                clamped_multiplier=clamped_mult,
            )

        # 9. Symbol SL Cooldown (anti revenge trading)
        sym_cooldown_min = int(config.symbol_sl_cooldown_minutes or 0)
        last_sl_ts = portfolio.recent_sl_by_symbol.get(sym)
        if sym_cooldown_min > 0 and last_sl_ts is not None:
            elapsed_min = (ref_now - last_sl_ts).total_seconds() / 60.0
            if elapsed_min < sym_cooldown_min:
                remaining = int(max(1, round(sym_cooldown_min - elapsed_min)))
                return RiskCheckResult(
                    allowed=False,
                    reject_code="SYMBOL_SL_COOLDOWN",
                    reason=f"Symbol cooldown aktif untuk {sym}: baru kena SL ({remaining} menit tersisa)",
                    clamped_multiplier=clamped_mult,
                )

        # 10. Min Entry Confidence
        min_conf = int(config.min_entry_confidence or 0)
        if req.confidence < min_conf:
            return RiskCheckResult(
                allowed=False,
                reject_code="LOW_CONFIDENCE",
                reason=f"Confidence {req.confidence:.1f} di bawah batas minimal {min_conf}",
                clamped_multiplier=clamped_mult,
            )

        # 11. Max Risk per Trade (% of equity)
        max_risk_pct = float(config.max_risk_per_trade_pct or 0.0)
        effective_risk_usdt = float(req.risk_usdt or 0.0) * clamped_mult
        if max_risk_pct > 0 and portfolio.equity_usdt > 0 and effective_risk_usdt > 0:
            risk_pct = (effective_risk_usdt / portfolio.equity_usdt) * 100.0
            max_risk_usdt = portfolio.equity_usdt * max_risk_pct / 100.0
            if effective_risk_usdt > max_risk_usdt + RISK_USDT_TOLERANCE:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="MAX_RISK_PER_TRADE",
                    reason=(
                        f"Risiko trade {risk_pct:.2f}% ({effective_risk_usdt:.2f} USDT) "
                        f"melebihi batas {max_risk_pct:.2f}% dari equity ({portfolio.equity_usdt:.2f} USDT)"
                    ),
                    clamped_multiplier=clamped_mult,
                )

        # 12. Spread & Slippage Guard
        max_spread_pct = float(config.max_spread_pct or 0.0)
        if max_spread_pct > 0 and req.spread_pct is not None and req.spread_pct > max_spread_pct:
            return RiskCheckResult(
                allowed=False,
                reject_code="SPREAD_TOO_WIDE",
                reason=f"Spread {req.spread_pct:.4f}% melebihi batas maksimal {max_spread_pct:.4f}%",
                clamped_multiplier=clamped_mult,
            )

        # 13. Basic SL/TP sanity check
        if req.entry_price <= 0 or req.stop_loss <= 0 or req.take_profit <= 0:
            return RiskCheckResult(
                allowed=False,
                reject_code="INVALID_PRICE_LEVELS",
                reason="Entry, SL, dan TP harus lebih besar dari 0",
                clamped_multiplier=clamped_mult,
            )
        if direction == "LONG" and not (req.stop_loss < req.entry_price < req.take_profit):
            return RiskCheckResult(
                allowed=False,
                reject_code="INVALID_PRICE_LEVELS",
                reason="Level LONG tidak valid (wajib SL < Entry < TP)",
                clamped_multiplier=clamped_mult,
            )
        if direction == "SHORT" and not (req.take_profit < req.entry_price < req.stop_loss):
            return RiskCheckResult(
                allowed=False,
                reject_code="INVALID_PRICE_LEVELS",
                reason="Level SHORT tidak valid (wajib TP < Entry < SL)",
                clamped_multiplier=clamped_mult,
            )

        # 14. Available Balance / Margin Guard (Paper & Semi-Auto Shadow)
        if mode in ("PAPER", "SEMI_AUTO") and effective_risk_usdt > 0 and portfolio.equity_usdt > 0:
            stop_dist = abs(float(req.entry_price) - float(req.stop_loss))
            if stop_dist > 0:
                eff_lev = effective_paper_leverage(
                    config.paper_default_leverage, sym, float(req.entry_price), float(req.stop_loss)
                )
                required_margin = (effective_risk_usdt / stop_dist) * float(req.entry_price) / eff_lev
                avail = max(0.0, float(portfolio.available_balance_usdt or 0.0))
                if required_margin > avail + 1e-6:
                    return RiskCheckResult(
                        allowed=False,
                        reject_code="INSUFFICIENT_MARGIN",
                        reason=(
                            f"Margin dibutuhkan (${required_margin:.2f} @ {eff_lev}x) melebihi "
                            f"Available Balance (${avail:.2f})"
                        ),
                        clamped_multiplier=clamped_mult,
                    )

        return RiskCheckResult(
            allowed=True,
            reason="Lolos seluruh Hard Risk Guardrails",
            clamped_multiplier=clamped_mult,
        )

    @staticmethod
    def evaluate_position_action(
        config: AutomationConfig,
        req: PositionActionRiskRequest,
        *,
        now: Optional[datetime] = None,
    ) -> RiskCheckResult:
        """Validate active position management actions (reduce-only & SL tightening rules).

        Note: Global Kill Switch intentionally does NOT block risk-reducing actions
        (`CLOSE_NOW`, `PARTIAL_CLOSE`, `MOVE_SL`).
        """
        ref_now = now or utcnow()
        action = str(req.action or "").strip().upper()
        direction = str(req.direction or "").strip().upper()

        if action not in ALLOWED_POSITION_ACTIONS:
            return RiskCheckResult(
                allowed=False,
                reject_code="INVALID_ACTION",
                reason=f"Aksi posisi tidak diizinkan: {action}",
            )
        if direction not in ("LONG", "SHORT"):
            return RiskCheckResult(
                allowed=False,
                reject_code="INVALID_DIRECTION",
                reason=f"Arah posisi tidak valid: {direction}",
            )

        if action == "HOLD":
            return RiskCheckResult(allowed=True, reason="HOLD selalu diizinkan")

        if action == "CANCEL_ORDER":
            return RiskCheckResult(allowed=True, reason="CANCEL_ORDER diizinkan (mengurangi eksposur pending limit)")

        # Action cooldown for non-emergency mutations (MOVE_SL, PARTIAL_CLOSE)
        action_cooldown_min = int(config.position_action_cooldown_minutes or 0)
        if (
            action in ("MOVE_SL", "PARTIAL_CLOSE")
            and action_cooldown_min > 0
            and req.last_action_at is not None
        ):
            elapsed_min = (ref_now - req.last_action_at).total_seconds() / 60.0
            if elapsed_min < action_cooldown_min:
                remaining = int(max(1, round(action_cooldown_min - elapsed_min)))
                return RiskCheckResult(
                    allowed=False,
                    reject_code="ACTION_COOLDOWN",
                    reason=f"Action cooldown aktif untuk {req.symbol} ({remaining} menit tersisa)",
                )

        if action == "MOVE_SL":
            if req.new_stop_loss is None or req.new_stop_loss <= 0:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="INVALID_NEW_SL",
                    reason="new_stop_loss wajib diisi dan > 0 untuk aksi MOVE_SL",
                )
            # SL Tightening Only Rule: AI is strictly forbidden from widening SL
            if direction == "LONG" and req.new_stop_loss <= req.current_stop_loss:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="SL_WIDENING_FORBIDDEN",
                    reason=(
                        f"Ditolak: SL LONG baru ({req.new_stop_loss:g}) tidak lebih ketat "
                        f"dari SL lama ({req.current_stop_loss:g})"
                    ),
                )
            if direction == "SHORT" and req.new_stop_loss >= req.current_stop_loss:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="SL_WIDENING_FORBIDDEN",
                    reason=(
                        f"Ditolak: SL SHORT baru ({req.new_stop_loss:g}) tidak lebih ketat "
                        f"dari SL lama ({req.current_stop_loss:g})"
                    ),
                )
            if req.current_price is not None and req.current_price > 0:
                if direction == "LONG" and req.new_stop_loss >= req.current_price:
                    return RiskCheckResult(
                        allowed=False,
                        reject_code="SL_CROSSED_MARKET",
                        reason=f"SL LONG baru ({req.new_stop_loss:g}) melewati harga market ({req.current_price:g})",
                    )
                if direction == "SHORT" and req.new_stop_loss <= req.current_price:
                    return RiskCheckResult(
                        allowed=False,
                        reject_code="SL_CROSSED_MARKET",
                        reason=f"SL SHORT baru ({req.new_stop_loss:g}) melewati harga market ({req.current_price:g})",
                    )
            tp_err = _validate_tp_runner_change(direction, req, float(req.new_stop_loss))
            if tp_err is not None:
                return tp_err
            return RiskCheckResult(allowed=True, reason="MOVE_SL valid (SL diperketat)")

        if action == "CLOSE_NOW":
            min_hold_min = int(config.min_hold_minutes or 0)
            if (
                min_hold_min > 0
                and req.opened_at is not None
                and not req.severe_invalidation
            ):
                held_min = (ref_now - req.opened_at).total_seconds() / 60.0
                if held_min < min_hold_min:
                    remaining = int(max(1, round(min_hold_min - held_min)))
                    return RiskCheckResult(
                        allowed=False,
                        reject_code="MIN_HOLD_TIME",
                        reason=(
                            f"Anti-panik: posisi baru berjalan {held_min:.1f} menit "
                            f"(minimal {min_hold_min} menit, sisa {remaining} menit) tanpa invalidasi berat"
                        ),
                    )
            return RiskCheckResult(allowed=True, reason="CLOSE_NOW diizinkan")

        if action == "PARTIAL_CLOSE":
            pct = float(req.partial_close_pct if req.partial_close_pct is not None else 0.0)
            if pct <= 0 or pct >= 100:
                return RiskCheckResult(
                    allowed=False,
                    reject_code="INVALID_PARTIAL_PCT",
                    reason=f"Persentase PARTIAL_CLOSE harus di antara 0 dan 100 (diterima: {pct})",
                )
            eff_sl = req.entry_price if req.move_sl_to_bep else req.current_stop_loss
            tp_err = _validate_tp_runner_change(direction, req, float(eff_sl))
            if tp_err is not None:
                return tp_err
            return RiskCheckResult(allowed=True, reason=f"PARTIAL_CLOSE {pct:g}% diizinkan")

        return RiskCheckResult(allowed=False, reject_code="UNHANDLED_ACTION", reason=f"Aksi tidak dikenali: {action}")


def persist_circuit_event_if_needed(
    db: Session,
    result: RiskCheckResult,
) -> Optional[RiskCircuitEvent]:
    """Persist a triggered circuit breaker event into MySQL if not already active."""
    ev_data = result.triggered_circuit_event
    if not ev_data:
        return None

    ev_type = str(ev_data["event_type"])
    now = utcnow()
    existing = (
        db.query(RiskCircuitEvent)
        .filter(
            RiskCircuitEvent.event_type == ev_type,
            RiskCircuitEvent.resolved_at.is_(None),
        )
        .order_by(RiskCircuitEvent.created_at.desc())
        .first()
    )
    if existing and (existing.paused_until is None or existing.paused_until > now):
        return existing

    row = RiskCircuitEvent(
        event_type=ev_type,
        trigger_value=(
            Decimal(str(ev_data["trigger_value"]))
            if ev_data.get("trigger_value") is not None
            else None
        ),
        threshold_value=(
            Decimal(str(ev_data["threshold_value"]))
            if ev_data.get("threshold_value") is not None
            else None
        ),
        paused_until=ev_data.get("paused_until"),
        resolved_at=None,
        notes=ev_data.get("notes"),
        created_at=now,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _clean_token_count(val: Any) -> Optional[int]:
    try:
        n = int(val)
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def extract_llm_usage(raw_response: Any) -> dict[str, int]:
    """Read token usage from an OpenAI Chat / Responses or Anthropic Messages body. {} when absent."""
    if not isinstance(raw_response, dict):
        return {}
    usage = raw_response.get("usage")
    if not isinstance(usage, dict):
        return {}
    prompt = usage.get("prompt_tokens")
    if prompt is None and usage.get("input_tokens") is not None:
        # Anthropic reports cached prompt tokens separately; count them as prompt input
        prompt = sum(
            _clean_token_count(usage.get(k)) or 0
            for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        )
    completion = usage.get("completion_tokens")
    if completion is None:
        completion = usage.get("output_tokens")
    out: dict[str, int] = {}
    p = _clean_token_count(prompt)
    c = _clean_token_count(completion)
    if p is not None:
        out["prompt_tokens"] = p
    if c is not None:
        out["completion_tokens"] = c
    return out


def usage_columns(llm_usage: Optional[dict[str, Any]]) -> dict[str, Optional[int]]:
    """Map an LLM usage dict ({prompt_tokens, completion_tokens}) to record_ai_decision_log kwargs."""
    usage = llm_usage if isinstance(llm_usage, dict) else {}
    return {
        "prompt_tokens": _clean_token_count(usage.get("prompt_tokens")),
        "completion_tokens": _clean_token_count(usage.get("completion_tokens")),
    }


def record_ai_decision_log(
    db: Session,
    *,
    decision_type: str,
    symbol: str,
    ai_action: str,
    mode: str = "OFF",
    setup_id: Optional[int] = None,
    position_id: Optional[str] = None,
    provider_used: Optional[str] = None,
    model_used: Optional[str] = None,
    input_snapshot_json: Optional[dict[str, Any]] = None,
    confidence: Optional[float] = None,
    position_size_multiplier: Optional[float] = None,
    reasoning: Optional[str] = None,
    key_risks_json: Optional[list[str]] = None,
    risk_check_passed: bool = False,
    risk_reject_reason: Optional[str] = None,
    execution_status: str = "SKIPPED",
    idempotency_key: Optional[str] = None,
    prompt_tokens: Optional[int] = None,
    completion_tokens: Optional[int] = None,
) -> AIDecisionLog:
    """Persist an immutable AI decision audit entry (token usage only when an LLM call produced it)."""
    row = AIDecisionLog(
        decision_type=str(decision_type).upper(),
        symbol=str(symbol).upper(),
        setup_id=setup_id,
        position_id=position_id,
        mode=str(mode).upper(),
        provider_used=provider_used,
        model_used=model_used,
        input_snapshot_json=input_snapshot_json,
        ai_action=str(ai_action).upper(),
        confidence=Decimal(f"{float(confidence):.2f}") if confidence is not None else None,
        position_size_multiplier=(
            Decimal(f"{float(position_size_multiplier):.3f}")
            if position_size_multiplier is not None
            else None
        ),
        reasoning=reasoning,
        key_risks_json=key_risks_json,
        risk_check_passed=bool(risk_check_passed),
        risk_reject_reason=risk_reject_reason[:255] if risk_reject_reason else None,
        execution_status=str(execution_status).upper(),
        idempotency_key=idempotency_key[:64] if idempotency_key else None,
        prompt_tokens=_clean_token_count(prompt_tokens),
        completion_tokens=_clean_token_count(completion_tokens),
        created_at=utcnow(),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
