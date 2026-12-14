"""Portfolio- and Macro-Aware AI Entry Approval Agent (OPEN_ORDER | SKIP)."""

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
from ..core.market_mover import LATEST_BTC_MOVER_KEY
from ..core.agent_activity import emit_agent_event
from ..core.runtime_settings import resolve_runtime_settings
from ..models import AIDecisionLog, AppSetting, AutomationConfig, OrderExecution, PaperPosition, TradeSetup, utcnow
from .config import (
    get_losing_streak_reduce_after,
    get_losing_streak_size_multiplier,
    get_or_create_automation_config,
    resolve_agent_llm_config,
)
from .execution_router import ExecutionOutcome, ExecutionRouter, build_idempotency_key
from .portfolio_state import PortfolioStateSnapshot, build_portfolio_state
from .risk_engine import (
    clamp_position_size_multiplier,
    extract_llm_usage,
    record_ai_decision_log,
    usage_columns,
)
from .setup_sync import sync_setup_skipped_by_ai

log = logging.getLogger(__name__)

ENTRY_APPROVAL_PROMPT_FILE = AI_AUTOMATION_PROMPTS_DIR / "entry_approval.txt"

_FALLBACK_SYSTEM_PROMPT = (
    "You are a disciplined crypto futures Entry Approval Agent. "
    "Evaluate the setup against macro BTC context, active portfolio exposure, and recent trades. "
    'Return strict JSON only: {"decision":"OPEN_ORDER|SKIP","entry_type":"LIMIT|MARKET","confidence":0-100,'
    '"reasoning":"...","key_risks":["..."]}.'
)


@dataclass
class EntryAgentDecision:
    """Strict structured output from the Entry Approval Agent."""

    decision: str  # OPEN_ORDER | SKIP
    confidence: float
    position_size_multiplier: float
    reasoning: str
    entry_type: Optional[str] = None  # LIMIT | MARKET
    key_risks: list[str] = field(default_factory=list)
    provider_used: str = ""
    model_used: str = ""
    input_snapshot: dict[str, Any] = field(default_factory=dict)
    raw_error: Optional[str] = None
    llm_usage: dict[str, int] = field(default_factory=dict)  # prompt/completion tokens of the LLM call

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "entry_type": self.entry_type,
            "confidence": round(self.confidence, 2),
            "position_size_multiplier": self.position_size_multiplier,
            "reasoning": self.reasoning,
            "key_risks": self.key_risks,
            "provider_used": self.provider_used,
            "model_used": self.model_used,
            "raw_error": self.raw_error,
        }


def load_entry_approval_prompt() -> str:
    """Load system prompt from prompts/ai_automation/entry_approval.txt with safe fallback."""
    try:
        if ENTRY_APPROVAL_PROMPT_FILE.exists():
            txt = ENTRY_APPROVAL_PROMPT_FILE.read_text(encoding="utf-8").strip()
            if txt:
                return txt
    except Exception as exc:
        log.warning("Failed reading %s: %s", ENTRY_APPROVAL_PROMPT_FILE, exc)
    return _FALLBACK_SYSTEM_PROMPT


def _build_entry_agent_response_format() -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "entry_approval_decision",
            "strict": True,
            "schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "decision": {"type": "string", "enum": ["OPEN_ORDER", "SKIP"]},
                    "entry_type": {"type": "string", "enum": ["LIMIT", "MARKET"]},
                    "confidence": {"type": "number"},
                    "reasoning": {"type": "string"},
                    "key_risks": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": [
                    "decision",
                    "entry_type",
                    "confidence",
                    "reasoning",
                    "key_risks",
                ],
            },
        },
    }


def deterministic_entry_size_multiplier(consecutive_losses: int, reduce_after: int, streak_mult: float) -> float:
    """Position size multiplier decided by code only (the LLM no longer sizes positions).

    Losing-streak reduction applies only when the user-configured threshold is reached; otherwise full size (1.0).
    Paper data (34 closed approvals): LLM multipliers had no correlation with outcome (r ≈ 0.01).
    """
    reduce_after = max(0, int(reduce_after or 0))
    mult = round(max(0.5, min(1.0, float(streak_mult))), 2)
    if reduce_after > 0 and mult < 1.0 and int(consecutive_losses or 0) >= reduce_after:
        return clamp_position_size_multiplier(mult)
    return 1.0


# Minimum closed trades before win rate / avg R are shown to the Entry Agent.
# Below this the LLM only sees the count: paper 2026-12-14 showed qwen SKIP-ing every setup on 0–5 trade samples
# despite the prompt rule, which starves new epochs of data (fewer trades -> stats never improve).
TRACK_RECORD_MIN_SAMPLE = 10


def _collect_strategy_track_record(db: Session, strategy: str, direction: str, limit: int = 200) -> dict[str, Any]:
    """Closed paper results for this strategy (all directions and same direction), as context for the agent.

    Win rate / avg R are only included once `closed_trades >= TRACK_RECORD_MIN_SAMPLE`; otherwise the bucket is
    marked `sample_status = BELUM_CUKUP` so the agent cannot SKIP on statistically meaningless numbers.
    """
    rows = (
        db.query(PaperPosition, TradeSetup.strategy_used)
        .join(TradeSetup, TradeSetup.id == PaperPosition.setup_id)
        .filter(PaperPosition.status == "CLOSED", TradeSetup.strategy_used == strategy)
        .order_by(PaperPosition.closed_at.desc(), PaperPosition.id.desc())
        .limit(max(1, int(limit)))
        .all()
    )

    def _stats(items: list[PaperPosition]) -> dict[str, Any]:
        n = len(items)
        if n < TRACK_RECORD_MIN_SAMPLE:
            return {
                "closed_trades": n,
                "sample_status": "BELUM_CUKUP",
                "note": f"Sampel < {TRACK_RECORD_MIN_SAMPLE} trade: statistik tidak ditampilkan, bukan alasan SKIP.",
            }
        wins = 0
        r_sum = 0.0
        r_count = 0
        for p in items:
            pnl = float(p.realized_pnl_usdt or 0.0)
            if pnl > 0:
                wins += 1
            risk = float(p.risk_usdt or 0.0)
            if risk > 0:
                r_sum += pnl / risk
                r_count += 1
        return {
            "closed_trades": n,
            "sample_status": "CUKUP",
            "win_rate_pct": round(100.0 * wins / n, 1),
            "avg_r": round(r_sum / r_count, 3) if r_count else None,
        }

    dir_u = str(direction or "").upper()
    all_items = [r[0] for r in rows]
    same_items = [p for p in all_items if str(p.direction or "").upper() == dir_u]
    return {
        "strategy": strategy,
        **_stats(all_items),
        "same_direction": {"direction": dir_u, **_stats(same_items)},
    }


def _collect_recent_trades(db: Session, mode: str, limit: int = 8) -> list[dict[str, Any]]:
    """Collect last 5-10 closed trades for anti-overtrading context."""
    eff_mode = str(mode or "OFF").upper()
    out: list[dict[str, Any]] = []
    if eff_mode in ("PAPER", "SEMI_AUTO"):
        rows = (
            db.query(PaperPosition)
            .filter(PaperPosition.status == "CLOSED")
            .order_by(PaperPosition.closed_at.desc(), PaperPosition.id.desc())
            .limit(limit)
            .all()
        )
        for p in rows:
            out.append(
                {
                    "symbol": p.symbol,
                    "direction": p.direction,
                    "close_reason": p.close_reason,
                    "realized_pnl_usdt": round(float(p.realized_pnl_usdt or 0.0), 4),
                    "closed_at": p.closed_at.isoformat() if p.closed_at else None,
                }
            )
    else:
        rows = (
            db.query(OrderExecution)
            .filter(OrderExecution.status == "CLOSED")
            .order_by(OrderExecution.closed_at.desc(), OrderExecution.id.desc())
            .limit(limit)
            .all()
        )
        for o in rows:
            out.append(
                {
                    "symbol": o.symbol,
                    "direction": "SHORT" if "SHORT" in str(o.side or "").upper() else "LONG",
                    "close_reason": o.close_reason,
                    "realized_pnl_usdt": round(float(o.realized_pnl_usdt or 0.0), 4),
                    "closed_at": o.closed_at.isoformat() if o.closed_at else None,
                }
            )
    return out


def _collect_macro_context(db: Session, features_snapshot: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """Assemble compact BTC & funding macro context from setup snapshot + latest BTC Market Mover."""
    macro: dict[str, Any] = {}
    snap = features_snapshot if isinstance(features_snapshot, dict) else {}

    ticker = snap.get("ticker")
    if isinstance(ticker, dict):
        macro["pair_funding_rate"] = ticker.get("fundingRate")
        macro["pair_24h_change_pct"] = ticker.get("riseFallRate")

    mctx = snap.get("market_context")
    if isinstance(mctx, dict) and mctx.get("btc"):
        macro["snapshot_btc"] = mctx.get("btc")

    row = db.query(AppSetting).filter(AppSetting.key == LATEST_BTC_MOVER_KEY).first()
    if row and row.value:
        try:
            mover = json.loads(row.value)
            if isinstance(mover, dict):
                macro["btc_market_mover"] = {
                    "regime": mover.get("regime"),
                    "bias": mover.get("bias"),
                    "volatility": mover.get("volatility"),
                    "btc_price": mover.get("btc_price"),
                    "reversal_alert": mover.get("reversal_alert"),
                    "updated_at": mover.get("updated_at"),
                }
        except Exception:
            pass

    # Also attach live BTC Intraday Reversal Radar alert from dashboard memory ONLY if still within TTL
    try:
        from ..web import dashboard as dash_mod

        ttl_sec = float(resolve_runtime_settings(db).get("btc_reversal_alert_ttl_minutes", 45)) * 60.0
        getter = getattr(dash_mod, "get_active_btc_reversal_alert", None)
        live_alert = getter(max_age_seconds=ttl_sec) if callable(getter) else None
        if isinstance(live_alert, dict) and live_alert.get("direction"):
            macro["live_btc_reversal_alert"] = live_alert
            if "btc_market_mover" in macro and not macro["btc_market_mover"].get("reversal_alert"):
                macro["btc_market_mover"]["reversal_alert"] = live_alert
    except Exception:
        pass
    return macro


def _build_entry_input_snapshot(
    setup_payload: dict[str, Any],
    portfolio: PortfolioStateSnapshot,
    config: AutomationConfig,
    macro_context: dict[str, Any],
    recent_trades: list[dict[str, Any]],
    *,
    losing_streak_reduce_after: int = 3,
    losing_streak_size_multiplier: float = 0.60,
    track_record: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    direction = str(setup_payload.get("direction") or "LONG").upper()
    same_dir_used = portfolio.long_count if direction == "LONG" else portfolio.short_count
    max_open = int(config.max_open_positions) if config.max_open_positions is not None else 3
    max_same = int(config.max_same_direction) if config.max_same_direction is not None else 2
    max_daily_loss = float(config.max_daily_loss_pct) if config.max_daily_loss_pct is not None else 3.0
    streak_limit = int(config.losing_streak_limit) if config.losing_streak_limit is not None else 3
    daily_pnl_pct = float(portfolio.daily_pnl_pct or 0.0)
    consec_losses = int(portfolio.consecutive_losses or 0)
    reduce_after = max(0, int(losing_streak_reduce_after))
    streak_mult = round(max(0.5, min(1.0, float(losing_streak_size_multiplier))), 2)

    pf_dict = portfolio.to_dict()
    pf_dict["max_open_positions"] = max_open
    pf_dict["max_same_direction"] = max_same
    pf_dict["remaining_position_slots"] = "UNLIMITED" if max_open <= 0 else max(0, max_open - portfolio.open_positions_count)
    pf_dict["remaining_same_direction_slots"] = "UNLIMITED" if max_same <= 0 else max(0, max_same - same_dir_used)
    pf_dict["max_daily_loss_pct"] = max_daily_loss
    pf_dict["daily_loss_remaining_pct"] = (
        "UNLIMITED" if max_daily_loss <= 0 else round(max(0.0, max_daily_loss + daily_pnl_pct), 2)
    )
    pf_dict["losing_streak_limit"] = streak_limit
    pf_dict["losing_streak_remaining"] = "UNLIMITED" if streak_limit <= 0 else max(0, streak_limit - consec_losses)
    pf_dict["losing_streak_reduce_after"] = reduce_after
    pf_dict["losing_streak_size_multiplier"] = streak_mult
    pf_dict["losing_streak_size_reduction_active"] = bool(
        reduce_after > 0 and streak_mult < 1.0 and consec_losses >= reduce_after
    )
    pf_dict["max_risk_per_trade_pct"] = float(config.max_risk_per_trade_pct) if config.max_risk_per_trade_pct is not None else 1.0
    pf_dict["min_entry_confidence"] = int(config.min_entry_confidence) if config.min_entry_confidence is not None else 75

    return {
        "setup": setup_payload,
        "macro_context": macro_context,
        "portfolio": pf_dict,
        "strategy_track_record": track_record or {},
        "recent_trades": recent_trades,
    }


def _parse_entry_agent_json(
    raw_content: str,
    *,
    provider_used: str,
    model_used: str,
    input_snapshot: dict[str, Any],
) -> EntryAgentDecision:
    extracted = _extract_json_content(raw_content)
    parsed = json.loads(extracted)
    if not isinstance(parsed, dict):
        raise ValueError("Respons Entry Agent bukan objek JSON")

    raw_dec = str(parsed.get("decision") or "SKIP").strip().upper()
    decision = "OPEN_ORDER" if raw_dec == "OPEN_ORDER" else "SKIP"

    raw_etype = str(parsed.get("entry_type") or "").strip().upper()
    entry_type = raw_etype if raw_etype in ("LIMIT", "MARKET") else None

    try:
        confidence = float(parsed.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    confidence = max(0.0, min(100.0, confidence))

    multiplier = clamp_position_size_multiplier(parsed.get("position_size_multiplier", 1.0))
    reasoning = str(parsed.get("reasoning") or "").strip()[:1000] or "Keputusan AI Entry Approval Agent"

    raw_risks = parsed.get("key_risks")
    key_risks: list[str] = []
    if isinstance(raw_risks, list):
        key_risks = [str(x).strip()[:200] for x in raw_risks if str(x).strip()][:6]

    return EntryAgentDecision(
        decision=decision,
        entry_type=entry_type,
        confidence=confidence,
        position_size_multiplier=multiplier,
        reasoning=reasoning,
        key_risks=key_risks,
        provider_used=provider_used,
        model_used=model_used,
        input_snapshot=input_snapshot,
    )


def _resolve_effective_entry_type(
    setup_entry_type: Optional[str],
    ai_entry_type: Optional[str],
    *,
    direction: str,
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    current_price: Optional[float],
) -> tuple[str, float]:
    """Resolve LIMIT vs MARKET from AI suggestion with hard R:R & price-range guardrails."""
    base_type = str(setup_entry_type or "LIMIT").strip().upper()
    if base_type not in ("LIMIT", "MARKET"):
        base_type = "LIMIT"
    chosen = ai_entry_type if ai_entry_type in ("LIMIT", "MARKET") else base_type
    dir_u = str(direction or "LONG").strip().upper()

    if chosen == "MARKET" and current_price is not None and current_price > 0:
        valid_side = (
            (dir_u == "LONG" and stop_loss < current_price < take_profit)
            or (dir_u == "SHORT" and take_profit < current_price < stop_loss)
        )
        if valid_side:
            risk_dist = abs(current_price - stop_loss)
            reward_dist = abs(take_profit - current_price)
            live_rr = (reward_dist / risk_dist) if risk_dist > 0 else 0.0
            if live_rr >= 1.0:
                return "MARKET", float(current_price)
        # Guardrail fallback: current_price too far / R:R < 1.0 -> keep LIMIT at planned entry_price
        return "LIMIT", float(entry_price)

    return chosen, float(entry_price)


async def evaluate_entry_with_ai(
    db: Session,
    setup_payload: dict[str, Any],
    portfolio: PortfolioStateSnapshot,
    *,
    macro_context: Optional[dict[str, Any]] = None,
    recent_trades: Optional[list[dict[str, Any]]] = None,
    cfg: Optional[AutomationConfig] = None,
    client: Optional[httpx.AsyncClient] = None,
    timeout_seconds: Optional[int] = None,
) -> EntryAgentDecision:
    """Call Entry Approval Agent LLM (respecting 1-AI, multi-model, or cross-provider config).

    Fail-safe: on missing API key, network error, or malformed JSON, always returns `SKIP`.
    """
    eff_cfg = cfg or get_or_create_automation_config(db)
    llm_cfg = resolve_agent_llm_config(db, "entry_agent", cfg=eff_cfg)
    provider = llm_cfg.get("provider", "commandcode")
    model_id = llm_cfg.get("model_id", "")

    eff_macro = macro_context if macro_context is not None else _collect_macro_context(db)
    eff_trades = recent_trades if recent_trades is not None else _collect_recent_trades(db, eff_cfg.mode)
    streak_reduce_after = get_losing_streak_reduce_after(db)
    streak_size_mult = get_losing_streak_size_multiplier(db)
    track_record = _collect_strategy_track_record(
        db, str(setup_payload.get("strategy_used") or ""), str(setup_payload.get("direction") or "")
    )
    input_snapshot = _build_entry_input_snapshot(
        setup_payload,
        portfolio,
        eff_cfg,
        eff_macro,
        eff_trades,
        losing_streak_reduce_after=streak_reduce_after,
        losing_streak_size_multiplier=streak_size_mult,
        track_record=track_record,
    )

    api_key = (llm_cfg.get("api_key") or "").strip()
    base_url = (llm_cfg.get("base_url") or "").strip()
    if not api_key or not base_url:
        return EntryAgentDecision(
            decision="SKIP",
            confidence=0.0,
            position_size_multiplier=1.0,
            reasoning=f"Fail-safe SKIP: API key atau base_url untuk provider '{provider}' belum terkonfigurasi.",
            key_risks=["LLM belum dikonfigurasi"],
            provider_used=provider,
            model_used=model_id,
            input_snapshot=input_snapshot,
            raw_error="MISSING_LLM_CREDENTIALS",
        )

    system_prompt = load_entry_approval_prompt()
    user_prompt = (
        "Evaluasi kandidat setup berikut terhadap konteks makro BTC, portfolio aktif, dan histori trade terakhir. "
        "Jawab HANYA dalam format JSON ketat sesuai schema.\n\n"
        f"{json.dumps(input_snapshot, ensure_ascii=False)}"
    )

    rt_cfg = resolve_runtime_settings(db)
    eff_timeout = int(timeout_seconds or rt_cfg.get("llm_timeout_seconds") or 45)

    endpoint_url, headers, payload, api_format = _build_llm_request(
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
        response_format=_build_entry_agent_response_format(),
    )

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(eff_timeout))
        own_client = True

    try:
        resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload)
        if not resp.is_error and not (resp.text or "").strip():
            await asyncio.sleep(0.8)
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload)
        if resp.is_error:
            err = f"HTTP {resp.status_code}: {resp.text[:250]}"
            log.warning("Entry Approval Agent LLM error (%s/%s): %s", provider, model_id, err)
            return EntryAgentDecision(
                decision="SKIP",
                confidence=0.0,
                position_size_multiplier=1.0,
                reasoning=f"Fail-safe SKIP: panggilan LLM gagal ({err[:140]}).",
                key_risks=["LLM request error"],
                provider_used=provider,
                model_used=model_id,
                input_snapshot=input_snapshot,
                raw_error=err,
            )

        try:
            raw_json = resp.json()
        except ValueError as json_exc:
            ctype = getattr(resp, "headers", {}).get("content-type", "-") if hasattr(resp, "headers") else "-"
            snippet = (resp.text or "").strip()[:180] or "(response body kosong)"
            err = f"HTTP {resp.status_code} non-JSON ({ctype}): {snippet}"
            log.warning("Entry Approval Agent non-JSON response (%s/%s): %s | %s", provider, model_id, err, json_exc)
            return EntryAgentDecision(
                decision="SKIP",
                confidence=0.0,
                position_size_multiplier=1.0,
                reasoning=f"Fail-safe SKIP: respons server LLM bukan JSON valid ({snippet[:120]}).",
                key_risks=["Non-JSON LLM response"],
                provider_used=provider,
                model_used=model_id,
                input_snapshot=input_snapshot,
                raw_error=err,
            )
        body_err = _is_llm_body_error(raw_json)
        if body_err:
            return EntryAgentDecision(
                decision="SKIP",
                confidence=0.0,
                position_size_multiplier=1.0,
                reasoning=f"Fail-safe SKIP: LLM body error ({body_err[:140]}).",
                key_risks=["LLM body error"],
                provider_used=provider,
                model_used=model_id,
                input_snapshot=input_snapshot,
                raw_error=body_err,
            )

        content, _finish_reason, _err_detail = _extract_choice_fields(raw_json)
        if not content or not content.strip():
            return EntryAgentDecision(
                decision="SKIP",
                confidence=0.0,
                position_size_multiplier=1.0,
                reasoning="Fail-safe SKIP: respons LLM kosong.",
                key_risks=["Empty LLM response"],
                provider_used=provider,
                model_used=model_id,
                input_snapshot=input_snapshot,
                raw_error="EMPTY_CONTENT",
            )

        dec = _parse_entry_agent_json(
            content,
            provider_used=provider,
            model_used=model_id,
            input_snapshot=input_snapshot,
        )
        dec.llm_usage = extract_llm_usage(raw_json)
        # Size is decided by code (the LLM no longer returns position_size_multiplier).
        dec.position_size_multiplier = deterministic_entry_size_multiplier(
            portfolio.consecutive_losses, streak_reduce_after, streak_size_mult
        )
        return dec
    except Exception as exc:
        err_str = str(exc)[:250]
        log.warning("Entry Approval Agent failed for %s: %s", setup_payload.get("symbol"), err_str)
        return EntryAgentDecision(
            decision="SKIP",
            confidence=0.0,
            position_size_multiplier=1.0,
            reasoning=f"Fail-safe SKIP: gagal memproses keputusan AI ({err_str[:140]}).",
            key_risks=["AI parse/runtime error"],
            provider_used=provider,
            model_used=model_id,
            input_snapshot=input_snapshot,
            raw_error=err_str,
        )
    finally:
        if own_client:
            await client.aclose()


async def approve_and_route_setup(
    db: Session,
    setup: TradeSetup,
    *,
    current_price: Optional[float] = None,
    spread_pct: Optional[float] = None,
    client: Optional[httpx.AsyncClient] = None,
    now: Optional[datetime] = None,
) -> Optional[ExecutionOutcome]:
    """Run Entry Approval Agent on a validated TradeSetup and route OPEN_ORDER through ExecutionRouter."""
    cfg = get_or_create_automation_config(db)
    mode = str(cfg.mode or "OFF").upper()
    if not cfg.enabled or mode == "OFF":
        return None
    if str(setup.decision or "").upper() not in ("LONG", "SHORT"):
        return None

    ref_now = now or utcnow()
    idem_key = f"scanner_setup:{setup.id}" if setup.id else build_idempotency_key("OPEN_ORDER", setup.symbol, now=ref_now)
    sym_upper = str(setup.symbol or "").strip().upper()

    # Pre-LLM Emergency Kill Switch guard (0 LLM tokens when Kill Switch is active)
    if cfg.kill_switch_active:
        ks_reason = f"Emergency Kill Switch aktif ({cfg.kill_switch_reason or 'dihentikan manual'}) — 0 token AI."
        emit_agent_event("entry_agent", "ALERT", "Diblokir: Kill Switch Aktif", symbol=sym_upper, detail=ks_reason)
        if mode in ("PAPER", "SEMI_AUTO") and setup.id:
            sync_setup_skipped_by_ai(
                db,
                setup.id,
                reason=ks_reason,
                event="AI_RISK_REJECTED",
                now=ref_now,
            )
        log_row = record_ai_decision_log(
            db,
            decision_type="ENTRY",
            symbol=sym_upper,
            setup_id=setup.id,
            mode=mode,
            provider_used="system",
            model_used="kill_switch_guard",
            input_snapshot_json={"kill_switch_active": True, "kill_switch_reason": cfg.kill_switch_reason},
            ai_action="SKIP",
            confidence=0.0,
            position_size_multiplier=0.0,
            reasoning=ks_reason,
            key_risks_json=["KILL_SWITCH_ACTIVE"],
            risk_check_passed=False,
            risk_reject_reason=ks_reason,
            execution_status="REJECTED",
            idempotency_key=idem_key,
        )
        return ExecutionOutcome(
            execution_status="REJECTED",
            mode=mode,
            risk_check_passed=False,
            reason=ks_reason,
            reject_code="KILL_SWITCH_ACTIVE",
            idempotency_key=idem_key,
            decision_log_id=log_row.id,
        )

    portfolio = build_portfolio_state(db, now=ref_now, mode=mode)

    # Pre-LLM deterministic duplicate symbol guard (OPEN / PARTIAL / PENDING / PENDING_APPROVAL)
    has_pending_approval = (
        mode == "SEMI_AUTO"
        and db.query(AIDecisionLog.id)
        .filter(
            AIDecisionLog.decision_type == "ENTRY",
            AIDecisionLog.symbol == sym_upper,
            AIDecisionLog.execution_status == "PENDING_APPROVAL",
        )
        .first()
        is not None
    )
    if sym_upper in portfolio.active_symbols or has_pending_approval:
        if sym_upper in portfolio.open_symbols:
            dup_label = "posisi aktif (OPEN/PARTIAL)"
        elif sym_upper in portfolio.pending_symbols:
            dup_label = "order LIMIT PENDING"
        else:
            dup_label = "antrean PENDING_APPROVAL"
        reason = f"Ditolak otomatis (0 token AI): {sym_upper} sudah memiliki {dup_label} — mencegah double posisi di exchange"
        if mode in ("PAPER", "SEMI_AUTO") and setup.id:
            sync_setup_skipped_by_ai(
                db,
                setup.id,
                reason=reason,
                event="AI_RISK_REJECTED",
                now=ref_now,
            )
        log_row = record_ai_decision_log(
            db,
            decision_type="ENTRY",
            symbol=sym_upper,
            setup_id=setup.id,
            mode=mode,
            provider_used="risk_engine",
            model_used="deterministic",
            input_snapshot_json={"symbol": sym_upper, "strategy_used": setup.strategy_used},
            ai_action="OPEN_ORDER",
            confidence=float(setup.confidence or 0),
            position_size_multiplier=1.0,
            reasoning=reason,
            risk_check_passed=False,
            risk_reject_reason=reason,
            execution_status="REJECTED",
            idempotency_key=idem_key,
        )
        return ExecutionOutcome(
            execution_status="REJECTED",
            mode=mode,
            risk_check_passed=False,
            reason=reason,
            reject_code="SYMBOL_ALREADY_OPEN",
            idempotency_key=idem_key,
            decision_log_id=log_row.id,
        )

    macro_ctx = _collect_macro_context(db, setup.features_snapshot)
    recent_trades = _collect_recent_trades(db, mode)

    setup_payload = {
        "setup_id": setup.id,
        "symbol": setup.symbol,
        "strategy_used": setup.strategy_used,
        "direction": setup.decision,
        "entry_type": setup.entry_type,
        "entry_price": float(setup.entry_price),
        "stop_loss": float(setup.stop_loss),
        "take_profit": float(setup.take_profit),
        "risk_reward_ratio": float(setup.risk_reward_ratio),
        "scanner_confidence": int(setup.confidence),
        "market_regime": setup.market_regime,
        "invalidation_reason": setup.invalidation_reason,
        "rationale": setup.rationale,
        "current_price": current_price,
        "spread_pct": spread_pct,
    }

    emit_agent_event(
        "entry_agent",
        "WORKING",
        f"Evaluasi entry {setup.symbol} ({setup.decision})",
        symbol=setup.symbol,
        detail=f"Strategi {setup.strategy_used} • Conf {setup.confidence}%",
    )
    ai_dec = await evaluate_entry_with_ai(
        db,
        setup_payload,
        portfolio,
        macro_context=macro_ctx,
        recent_trades=recent_trades,
        cfg=cfg,
        client=client,
    )

    idem_key = f"scanner_setup:{setup.id}" if setup.id else build_idempotency_key("OPEN_ORDER", setup.symbol, now=ref_now)

    if ai_dec.decision != "OPEN_ORDER":
        emit_agent_event(
            "entry_agent",
            "WARNING",
            f"SKIP {setup.symbol} ({ai_dec.confidence:.0f}%)",
            symbol=setup.symbol,
            model=ai_dec.model_used,
            detail=ai_dec.reasoning[:180],
        )
        if mode in ("PAPER", "SEMI_AUTO") and setup.id:
            sync_setup_skipped_by_ai(
                db,
                setup.id,
                reason=f"Entry Agent SKIP: {ai_dec.reasoning}",
                event="AI_ENTRY_SKIPPED",
                now=ref_now,
            )
        log_row = record_ai_decision_log(
            db,
            decision_type="ENTRY",
            symbol=setup.symbol,
            setup_id=setup.id,
            mode=mode,
            provider_used=ai_dec.provider_used,
            model_used=ai_dec.model_used,
            input_snapshot_json=ai_dec.input_snapshot,
            **usage_columns(ai_dec.llm_usage),
            ai_action="SKIP",
            confidence=ai_dec.confidence,
            position_size_multiplier=ai_dec.position_size_multiplier,
            reasoning=ai_dec.reasoning,
            key_risks_json=ai_dec.key_risks,
            risk_check_passed=True,
            execution_status="SKIPPED",
            idempotency_key=idem_key,
        )
        return ExecutionOutcome(
            execution_status="SKIPPED",
            mode=mode,
            risk_check_passed=True,
            reason=f"Entry Agent SKIP: {ai_dec.reasoning}",
            idempotency_key=idem_key,
            decision_log_id=log_row.id,
        )

    eff_entry_type, eff_entry_price = _resolve_effective_entry_type(
        setup.entry_type,
        ai_dec.entry_type,
        direction=setup.decision,
        entry_price=float(setup.entry_price),
        stop_loss=float(setup.stop_loss),
        take_profit=float(setup.take_profit),
        current_price=current_price,
    )

    emit_agent_event(
        "entry_agent",
        "SUCCESS",
        f"APPROVE {eff_entry_type} {setup.symbol} ({ai_dec.confidence:.0f}%)",
        symbol=setup.symbol,
        model=ai_dec.model_used,
        detail=ai_dec.reasoning[:180],
        handoff_to="risk_broker",
        handoff_label=f"{eff_entry_type} {setup.decision}",
    )
    # AI approved OPEN_ORDER -> hand off to ExecutionRouter (which enforces HardRiskEngine!)
    outcome = ExecutionRouter.route_entry(
        db,
        symbol=setup.symbol,
        direction=setup.decision,
        entry_type=eff_entry_type,
        entry_price=eff_entry_price,
        stop_loss=float(setup.stop_loss),
        take_profit=float(setup.take_profit),
        confidence=ai_dec.confidence,
        current_price=current_price,
        spread_pct=spread_pct,
        position_size_multiplier=ai_dec.position_size_multiplier,
        setup_id=setup.id,
        reasoning=ai_dec.reasoning,
        key_risks=ai_dec.key_risks,
        provider_used=ai_dec.provider_used,
        model_used=ai_dec.model_used,
        input_snapshot=ai_dec.input_snapshot,
        llm_usage=ai_dec.llm_usage,
        idempotency_key=idem_key,
        now=ref_now,
    )
    if outcome.execution_status == "PENDING_APPROVAL" and not outcome.deduplicated and outcome.decision_log_id:
        try:
            from .telegram_bot import notify_pending_approval_if_enabled

            await notify_pending_approval_if_enabled(db, outcome.decision_log_id)
        except Exception as exc:
            log.warning("Failed to send Telegram SEMI_AUTO entry approval prompt: %s", exc)
    return outcome
