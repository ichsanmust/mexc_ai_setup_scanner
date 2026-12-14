"""Two-way Telegram Bot remote control (/status, /pause, /resume, /close_all) & SEMI_AUTO inline approvals."""

from __future__ import annotations

import asyncio
from html import escape as html_escape
import logging
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from ..core.agent_activity import emit_agent_event
from ..core.runtime_settings import resolve_runtime_settings
from ..core.telegram_notifier import TELEGRAM_API_BASE, send_telegram_message
from ..database import SessionLocal
from ..models import AIDecisionLog, PaperPosition, TradeSetup, utcnow
from .config import get_or_create_automation_config, set_kill_switch
from .paper_broker import ACTIVE_PAPER_STATUSES, PaperBroker
from .portfolio_state import build_portfolio_state
from .risk_engine import risk_budget_usdt
from .setup_sync import sync_setup_skipped_by_ai

log = logging.getLogger(__name__)


def emergency_close_all_positions(
    db: Session,
    *,
    reason: str = "Emergency close all positions",
) -> dict[str, Any]:
    """Activate Global Kill Switch, close all open paper positions, and cancel pending paper orders."""
    cfg = set_kill_switch(db, active=True, reason=reason)
    now = utcnow()
    closed_ids: list[int] = []
    canceled_ids: list[int] = []

    positions = (
        db.query(PaperPosition)
        .filter(PaperPosition.status.in_(("PENDING", "OPEN", "PARTIAL")))
        .all()
    )
    for pos in positions:
        if pos.status == "PENDING":
            PaperBroker.cancel_pending_position(db, pos.id, reason="EMERGENCY_CANCEL", now=now)
            canceled_ids.append(pos.id)
        elif pos.status in ACTIVE_PAPER_STATUSES:
            mark_px = float(pos.last_mark_price or pos.avg_entry_price or pos.requested_entry_price)
            PaperBroker.close_position(
                db,
                cfg,
                pos.id,
                mark_px,
                close_reason="MANUAL_CLOSE",
                action_name="CLOSE_NOW",
                notes=reason,
                now=now,
            )
            closed_ids.append(pos.id)

    return {
        "kill_switch_active": True,
        "closed_paper_positions": closed_ids,
        "canceled_paper_orders": canceled_ids,
        "reason": reason,
    }


async def fetch_live_symbol_price(db: Session, symbol: str) -> Optional[float]:
    """Best-effort fetch of live MEXC mark/last price for a single symbol during SEMI_AUTO approval."""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return None
    try:
        from ..scanner.mexc_public import MexcPublicClient

        rt_cfg = resolve_runtime_settings(db)
        pub = MexcPublicClient(
            base_url=rt_cfg.get("mexc_base_url") or None,
            proxy_url=rt_cfg.get("mexc_proxy_url") or None,
        )
        try:
            tickers = await pub.get_all_tickers()
        finally:
            if hasattr(pub, "aclose"):
                await pub.aclose()
        if isinstance(tickers, list):
            for t in tickers:
                if str(t.get("symbol") or "").strip().upper() == sym:
                    px = float(t.get("lastPrice") or t.get("fairPrice") or 0.0)
                    if px > 0:
                        return px
    except Exception as exc:
        log.debug("fetch_live_symbol_price(%s) failed: %s", sym, exc)
    return None


def approve_pending_decision(
    db: Session,
    decision_id: int,
    *,
    approver: str = "manual",
    entry_type_override: Optional[str] = None,
    live_price: Optional[float] = None,
) -> dict[str, Any]:
    """Approve a PENDING_APPROVAL AI decision log and execute it on PaperBroker."""
    log_row = db.get(AIDecisionLog, decision_id)
    if log_row is None:
        raise ValueError(f"AI Decision #{decision_id} tidak ditemukan")
    if log_row.execution_status != "PENDING_APPROVAL":
        return {
            "decision_id": log_row.id,
            "execution_status": log_row.execution_status,
            "message": f"Keputusan #{log_row.id} sudah berstatus {log_row.execution_status}",
        }

    cfg = get_or_create_automation_config(db)
    now = utcnow()

    if log_row.decision_type == "ENTRY" and log_row.ai_action == "OPEN_ORDER":
        setup = db.get(TradeSetup, log_row.setup_id) if log_row.setup_id else None
        if setup is None:
            log_row.execution_status = "FAILED"
            log_row.risk_reject_reason = "Setup terkait tidak ditemukan saat approval"
            db.commit()
            return {
                "decision_id": log_row.id,
                "execution_status": "FAILED",
                "message": "Setup terkait tidak ditemukan",
            }
        snap = log_row.input_snapshot_json if isinstance(log_row.input_snapshot_json, dict) else {}
        setup_snap = snap.get("setup") if isinstance(snap.get("setup"), dict) else {}

        override_u = str(entry_type_override or "").strip().upper()
        rec_u = str(snap.get("recommended_entry_type") or setup.entry_type or "LIMIT").strip().upper()
        eff_etype = override_u if override_u in ("LIMIT", "MARKET") else (rec_u if rec_u in ("LIMIT", "MARKET") else "LIMIT")

        dir_u = str(setup.decision or "LONG").strip().upper()
        sl_px = float(setup.stop_loss)
        tp_px = float(setup.take_profit)
        eff_entry_price = float(setup.entry_price)
        eff_current_price: Optional[float] = None
        if live_price is not None and float(live_price) > 0:
            eff_current_price = float(live_price)
        elif setup_snap.get("current_price") is not None:
            try:
                cp = float(setup_snap["current_price"])
                if cp > 0:
                    eff_current_price = cp
            except (TypeError, ValueError):
                pass

        if eff_etype == "MARKET" and eff_current_price is not None and eff_current_price > 0:
            valid_side = (
                (dir_u == "LONG" and sl_px < eff_current_price < tp_px)
                or (dir_u == "SHORT" and tp_px < eff_current_price < sl_px)
            )
            if not valid_side:
                return {
                    "decision_id": log_row.id,
                    "execution_status": "REJECTED",
                    "message": (
                        f"Gagal Approve MARKET: harga live {eff_current_price:g} sudah melewati "
                        f"batas SL ({sl_px:g}) / TP ({tp_px:g})."
                    ),
                }
            eff_entry_price = eff_current_price

        portfolio = build_portfolio_state(db, mode="PAPER", now=now)
        base_equity = portfolio.equity_usdt if portfolio.equity_usdt > 0 else float(cfg.paper_initial_balance_usdt or 1000.0)
        mult = float(log_row.position_size_multiplier or 1.0)
        risk_usdt = risk_budget_usdt(base_equity, float(cfg.max_risk_per_trade_pct or 1.0), mult)

        pos, _created = PaperBroker.open_position(
            db,
            cfg,
            symbol=setup.symbol,
            direction=dir_u,
            entry_type=eff_etype,
            entry_price=eff_entry_price,
            stop_loss=sl_px,
            take_profit=tp_px,
            risk_usdt=risk_usdt,
            current_price=eff_current_price,
            setup_id=setup.id,
            idempotency_key=f"approved_decision:{log_row.id}",
            notes=f"Approved by {approver} ({eff_etype}): {log_row.reasoning or ''}"[:500],
            now=now,
        )
        log_row.position_id = f"paper:{pos.id}"
        log_row.execution_status = "EXECUTED"
        db.commit()
        return {
            "decision_id": log_row.id,
            "execution_status": "EXECUTED",
            "paper_position_id": pos.id,
            "entry_type": eff_etype,
            "message": f"Disetujui ({approver} • {eff_etype}) — Paper position #{pos.id} dibuat ({pos.status})",
        }

    # Position management approvals: execute actual PaperBroker mutation
    if log_row.decision_type == "POSITION_MGMT":
        snap = log_row.input_snapshot_json if isinstance(log_row.input_snapshot_json, dict) else {}
        params = snap.get("pending_action_params") if isinstance(snap.get("pending_action_params"), dict) else {}
        pos_id = params.get("paper_position_id")
        if pos_id is None and log_row.position_id and str(log_row.position_id).startswith("paper:"):
            try:
                pos_id = int(str(log_row.position_id).split(":", 1)[1])
            except Exception:
                pos_id = None

        pos = db.get(PaperPosition, int(pos_id)) if pos_id is not None else None
        if pos is None:
            log_row.execution_status = "FAILED"
            log_row.risk_reject_reason = "Posisi Paper terkait tidak ditemukan saat approval"
            db.commit()
            return {
                "decision_id": log_row.id,
                "execution_status": "FAILED",
                "message": "Posisi Paper terkait tidak ditemukan",
            }

        act = str(log_row.ai_action or "").strip().upper()
        mark_px = float(
            params.get("mark_price")
            or pos.last_mark_price
            or pos.avg_entry_price
            or pos.requested_entry_price
        )
        idem = f"approved_decision:{log_row.id}"
        note = f"Approved by {approver}: {log_row.reasoning or ''}"[:400]

        if act == "CANCEL_ORDER":
            if pos.status == "PENDING":
                PaperBroker.cancel_pending_position(
                    db, pos.id, reason="AI_CANCEL", notes=note, now=now
                )
        elif act == "MOVE_SL":
            new_sl = params.get("new_stop_loss")
            if new_sl is not None and pos.status in ACTIVE_PAPER_STATUSES:
                PaperBroker.move_stop_loss(
                    db, pos.id, float(new_sl), idempotency_key=idem, notes=note, now=now
                )
                if params.get("remove_take_profit"):
                    PaperBroker.update_take_profit(
                        db, pos.id, 0.0, idempotency_key=f"{idem}:rmtp", notes=note, now=now
                    )
                elif params.get("new_take_profit") is not None:
                    PaperBroker.update_take_profit(
                        db, pos.id, float(params["new_take_profit"]), idempotency_key=f"{idem}:exttp", notes=note, now=now
                    )
        elif act == "PARTIAL_CLOSE":
            pct = float(params.get("partial_close_pct") or 50.0)
            if pos.status in ACTIVE_PAPER_STATUSES:
                PaperBroker.partial_close(
                    db, cfg, pos.id, pct=pct, mark_price=mark_px, idempotency_key=idem, notes=note, now=now
                )
                if params.get("move_sl_to_bep"):
                    db.refresh(pos)
                    entry_px = float(pos.avg_entry_price or pos.requested_entry_price)
                    bep_px = round(entry_px * 1.001, 8) if pos.direction == "LONG" else round(entry_px * 0.999, 8)
                    cur_sl = float(pos.stop_loss)
                    tightens = (pos.direction == "LONG" and bep_px > cur_sl and bep_px < mark_px) or (
                        pos.direction == "SHORT" and bep_px < cur_sl and bep_px > mark_px
                    )
                    if tightens:
                        PaperBroker.move_stop_loss(
                            db, pos.id, bep_px, notes=f"Auto SL->BEP after approved PARTIAL_CLOSE ({bep_px:g})", now=now
                        )
                if params.get("remove_take_profit"):
                    PaperBroker.update_take_profit(
                        db, pos.id, 0.0, idempotency_key=f"{idem}:rmtp", notes=note, now=now
                    )
                elif params.get("new_take_profit") is not None:
                    PaperBroker.update_take_profit(
                        db, pos.id, float(params["new_take_profit"]), idempotency_key=f"{idem}:exttp", notes=note, now=now
                    )
        elif act == "CLOSE_NOW":
            if pos.status in ACTIVE_PAPER_STATUSES:
                PaperBroker.close_position(
                    db,
                    cfg,
                    pos.id,
                    mark_price=mark_px,
                    close_reason="AI_CLOSE",
                    action_name="CLOSE_NOW",
                    idempotency_key=idem,
                    notes=note,
                    now=now,
                )

        log_row.execution_status = "EXECUTED"
        # Auto-cancel any other stale/duplicate PENDING_APPROVAL for the same position to prevent double execution
        if log_row.position_id:
            stale_pending = (
                db.query(AIDecisionLog)
                .filter(
                    AIDecisionLog.decision_type == "POSITION_MGMT",
                    AIDecisionLog.position_id == log_row.position_id,
                    AIDecisionLog.execution_status == "PENDING_APPROVAL",
                    AIDecisionLog.id != log_row.id,
                )
                .all()
            )
            for stale in stale_pending:
                stale.execution_status = "SKIPPED"
                stale.risk_reject_reason = (
                    f"Otomatis dibatalkan karena keputusan #{log_row.id} ({act}) pada posisi yang sama sudah disetujui."
                )
        db.commit()
        return {
            "decision_id": log_row.id,
            "execution_status": "EXECUTED",
            "paper_position_id": pos.id,
            "message": f"Disetujui ({approver}) — Aksi {act} dieksekusi pada Paper #{pos.id}",
        }

    log_row.execution_status = "EXECUTED"
    db.commit()
    return {
        "decision_id": log_row.id,
        "execution_status": "EXECUTED",
        "message": f"Keputusan #{log_row.id} ({log_row.ai_action}) disetujui ({approver})",
    }


def reject_pending_decision(
    db: Session,
    decision_id: int,
    *,
    rejector: str = "manual",
) -> dict[str, Any]:
    """Reject a PENDING_APPROVAL AI decision log and sync TradeSetup if ENTRY."""
    log_row = db.get(AIDecisionLog, decision_id)
    if log_row is None:
        raise ValueError(f"AI Decision #{decision_id} tidak ditemukan")
    if log_row.execution_status != "PENDING_APPROVAL":
        return {
            "decision_id": log_row.id,
            "execution_status": log_row.execution_status,
            "message": f"Keputusan #{log_row.id} sudah berstatus {log_row.execution_status}",
        }
    log_row.execution_status = "REJECTED"
    log_row.risk_reject_reason = f"Ditolak manual ({rejector})"
    if log_row.decision_type == "ENTRY" and log_row.setup_id:
        sync_setup_skipped_by_ai(
            db,
            log_row.setup_id,
            reason=f"Approval ditolak manual ({rejector})",
            event="AI_APPROVAL_REJECTED",
            now=utcnow(),
        )
    db.commit()
    return {
        "decision_id": log_row.id,
        "execution_status": "REJECTED",
        "message": f"Keputusan #{log_row.id} ditolak ({rejector})",
    }


def format_status_message(db: Session) -> str:
    """Build concise HTML status summary for Telegram /status command."""
    cfg = get_or_create_automation_config(db)
    pf = build_portfolio_state(db, mode=cfg.mode)
    ks_label = "🔴 AKTIF" if cfg.kill_switch_active else "🟢 OFF"
    en_label = "✅ ON" if cfg.enabled else "⏸️ OFF"
    lines = [
        "<b>🤖 MEXC AI Automation Status</b>",
        f"Mode: <code>{html_escape(cfg.mode)}</code> | Enabled: {en_label}",
        f"Kill Switch: {ks_label}",
        f"Equity: <b>{pf.equity_usdt:.2f} USDT</b> | Margin Terpakai: {pf.used_margin_usdt:.2f} USDT",
        f"Posisi Aktif: <b>{pf.open_positions_count}/{cfg.max_open_positions}</b> (LONG: {pf.long_count}, SHORT: {pf.short_count})",
        f"Daily PnL: <b>{pf.daily_total_pnl_usdt:+.2f} USDT ({pf.daily_pnl_pct:+.2f}%)</b> | Batas: -{float(cfg.max_daily_loss_pct):.2f}%",
        f"Losing Streak: {pf.consecutive_losses}/{cfg.losing_streak_limit} | Circuit Breaker Aktif: {len(pf.active_circuit_events)}",
    ]
    return "\n".join(lines)


def handle_telegram_update(
    db: Session,
    update: dict[str, Any],
    *,
    allowed_chat_id: str,
    live_price: Optional[float] = None,
) -> dict[str, Any]:
    """Process a single Telegram Bot API Update object (message command or inline callback_query)."""
    target_chat = str(allowed_chat_id or "").strip()

    # 1. Inline Button Callback (SEMI_AUTO Approve / Reject)
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        cb_msg = cb.get("message") or {}
        cb_chat = str((cb_msg.get("chat") or {}).get("id") or "").strip()
        cb_msg_id = cb_msg.get("message_id")
        if not target_chat or cb_chat != target_chat:
            return {"handled": False, "unauthorized": True, "reply_text": ""}
        data = str(cb.get("data") or "").strip()
        if data.startswith(("approve:", "approve_limit:", "approve_market:")):
            try:
                prefix, raw_id = data.split(":", 1)
                dec_id = int(raw_id)
                etype_override = (
                    "LIMIT" if prefix == "approve_limit"
                    else ("MARKET" if prefix == "approve_market" else None)
                )
                res = approve_pending_decision(
                    db,
                    dec_id,
                    approver="telegram",
                    entry_type_override=etype_override,
                    live_price=live_price,
                )
                st_header = "✅ <b>APPROVED</b>" if res.get("execution_status") == "EXECUTED" else f"ℹ️ <b>{html_escape(str(res.get('execution_status') or 'INFO'))}</b>"
                emit_agent_event(
                    "telegram_bot",
                    "SUCCESS" if res.get("execution_status") == "EXECUTED" else "WARNING",
                    f"User APPROVE #{dec_id} ({etype_override or 'AUTO'})",
                    detail=str(res.get("message") or "")[:180],
                    handoff_to="risk_broker" if res.get("execution_status") == "EXECUTED" else None,
                    handoff_label="Approved",
                )
                return {
                    "handled": True,
                    "action": "APPROVE" if res.get("execution_status") == "EXECUTED" else "APPROVE_REJECTED",
                    "callback_query_id": cb.get("id"),
                    "message_id": cb_msg_id,
                    "chat_id": cb_chat,
                    "reply_text": f"{st_header}\n{html_escape(res['message'])}",
                    "result": res,
                }
            except Exception as exc:
                return {
                    "handled": True,
                    "action": "APPROVE_ERROR",
                    "callback_query_id": cb.get("id"),
                    "reply_text": f"⚠️ <b>APPROVE ERROR</b>\n{html_escape(str(exc))}",
                }
        if data.startswith("reject:"):
            try:
                dec_id = int(data.split(":", 1)[1])
                res = reject_pending_decision(db, dec_id, rejector="telegram")
                emit_agent_event(
                    "telegram_bot",
                    "WARNING",
                    f"User REJECT #{dec_id}",
                    detail=str(res.get("message") or "")[:180],
                )
                st_header = "❌ <b>REJECTED</b>" if res.get("execution_status") == "REJECTED" else f"ℹ️ <b>{html_escape(str(res.get('execution_status') or 'INFO'))}</b>"
                return {
                    "handled": True,
                    "action": "REJECT",
                    "callback_query_id": cb.get("id"),
                    "message_id": cb_msg_id,
                    "chat_id": cb_chat,
                    "reply_text": f"{st_header}\n{html_escape(res['message'])}",
                    "result": res,
                }
            except Exception as exc:
                return {
                    "handled": True,
                    "action": "REJECT_ERROR",
                    "callback_query_id": cb.get("id"),
                    "reply_text": f"⚠️ <b>REJECT ERROR</b>\n{html_escape(str(exc))}",
                }
        return {"handled": False, "reply_text": ""}

    # 2. Text Command
    msg = update.get("message")
    if not isinstance(msg, dict):
        return {"handled": False, "reply_text": ""}

    msg_chat = str((msg.get("chat") or {}).get("id") or "").strip()
    if not target_chat or msg_chat != target_chat:
        return {"handled": False, "unauthorized": True, "reply_text": ""}

    text = str(msg.get("text") or "").strip()
    if not text.startswith("/"):
        return {"handled": False, "reply_text": ""}

    parts = text.split()
    cmd = parts[0].split("@")[0].lower()

    if cmd == "/status":
        return {"handled": True, "action": "STATUS", "reply_text": format_status_message(db)}

    if cmd == "/pause":
        set_kill_switch(db, active=True, reason="Paused via Telegram /pause")
        return {
            "handled": True,
            "action": "PAUSE",
            "reply_text": "🛑 <b>Kill Switch AKTIF.</b> Seluruh auto-entry dihentikan seketika (aksi close tetap diizinkan).",
        }

    if cmd == "/resume":
        set_kill_switch(db, active=False, reason="Resumed via Telegram /resume")
        return {
            "handled": True,
            "action": "RESUME",
            "reply_text": "🟢 <b>Kill Switch DINONAKTIFKAN.</b> Automasi kembali mengikuti mode aktif.",
        }

    if cmd == "/close_all":
        if len(parts) >= 2 and parts[1].strip().upper() == "CONFIRM":
            res = emergency_close_all_positions(db, reason="Telegram /close_all CONFIRM")
            return {
                "handled": True,
                "action": "CLOSE_ALL_EXECUTED",
                "reply_text": (
                    "🚨 <b>EMERGENCY CLOSE ALL DIEKSEKUSI</b>\n"
                    f"Kill Switch: AKTIF\n"
                    f"Posisi Paper Ditutup: {len(res['closed_paper_positions'])}\n"
                    f"Order Pending Dibatalkan: {len(res['canceled_paper_orders'])}"
                ),
                "result": res,
            }
        return {
            "handled": True,
            "action": "CLOSE_ALL_CONFIRM_REQUIRED",
            "reply_text": (
                "⚠️ <b>Konfirmasi 2-Langkah Diperlukan</b>\n"
                "Kirim <code>/close_all CONFIRM</code> untuk mengaktifkan Kill Switch dan menutup seluruh posisi aktif."
            ),
        }

    return {"handled": False, "reply_text": ""}


async def send_semi_auto_approval_prompt(
    bot_token: str,
    chat_id: str,
    decision_log: AIDecisionLog,
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[bool, str]:
    """Send a Telegram message with inline [Approve] / [Reject] buttons for SEMI_AUTO mode."""
    token = (bot_token or "").strip()
    target = (chat_id or "").strip()
    if not token or not target:
        return False, "Telegram belum terkonfigurasi"

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    lines = [
        f"🤖 <b>SEMI-AUTO APPROVAL: <code>{html_escape(decision_log.symbol)}</code></b>",
        f"Tipe: <code>{html_escape(decision_log.decision_type)}</code> | Aksi AI: <b>{html_escape(decision_log.ai_action)}</b>",
        f"Model: <code>{html_escape(decision_log.model_used or '-')}</code> ({html_escape(decision_log.provider_used or '-')})",
    ]
    if decision_log.confidence is not None:
        lines.append(f"Confidence: <b>{float(decision_log.confidence):.1f}%</b>")
    snap = decision_log.input_snapshot_json if isinstance(decision_log.input_snapshot_json, dict) else {}
    params = snap.get("pending_action_params") if isinstance(snap.get("pending_action_params"), dict) else {}
    is_entry_approval = str(decision_log.decision_type or "").upper() == "ENTRY"
    if is_entry_approval:
        setup_snap = snap.get("setup") if isinstance(snap.get("setup"), dict) else {}
        rec_etype = str(snap.get("recommended_entry_type") or setup_snap.get("entry_type") or "LIMIT").upper()
        entry_parts = []
        if setup_snap.get("direction"):
            entry_parts.append(f"Arah: <b>{html_escape(str(setup_snap['direction']))}</b>")
        if setup_snap.get("entry_price") is not None:
            entry_parts.append(f"Entry: <code>{float(setup_snap['entry_price']):g}</code>")
        if setup_snap.get("stop_loss") is not None:
            entry_parts.append(f"SL: <code>{float(setup_snap['stop_loss']):g}</code>")
        if setup_snap.get("take_profit") is not None:
            entry_parts.append(f"TP: <code>{float(setup_snap['take_profit']):g}</code>")
        entry_parts.append(f"Saran AI: <b>{html_escape(rec_etype)}</b>")
        lines.append(" | ".join(entry_parts))
    elif params:
        detail_parts = []
        if params.get("mark_price") is not None:
            detail_parts.append(f"Mark: <code>{float(params['mark_price']):g}</code>")
        if params.get("new_stop_loss") is not None:
            detail_parts.append(f"New SL: <code>{float(params['new_stop_loss']):g}</code>")
        if params.get("remove_take_profit"):
            detail_parts.append("TP: <b>Lepas (Trailing Runner)</b>")
        elif params.get("new_take_profit") is not None:
            detail_parts.append(f"New TP: <code>{float(params['new_take_profit']):g}</code>")
        if params.get("partial_close_pct") is not None:
            detail_parts.append(f"Partial: <b>{float(params['partial_close_pct']):g}%</b>")
        if params.get("move_sl_to_bep"):
            detail_parts.append("SL→BEP: <b>Ya</b>")
        if detail_parts:
            lines.append(" | ".join(detail_parts))
    if decision_log.reasoning:
        lines.append(f"<i>{html_escape(decision_log.reasoning[:300])}</i>")

    if is_entry_approval:
        inline_keyboard = [
            [
                {"text": "✅ Approve Limit", "callback_data": f"approve_limit:{decision_log.id}"},
                {"text": "⚡ Approve Market", "callback_data": f"approve_market:{decision_log.id}"},
            ],
            [
                {"text": "❌ Reject", "callback_data": f"reject:{decision_log.id}"},
            ],
        ]
    else:
        inline_keyboard = [
            [
                {"text": "✅ Approve", "callback_data": f"approve:{decision_log.id}"},
                {"text": "❌ Reject", "callback_data": f"reject:{decision_log.id}"},
            ]
        ]

    payload = {
        "chat_id": target,
        "text": "\n".join(lines),
        "parse_mode": "HTML",
        "reply_markup": {"inline_keyboard": inline_keyboard},
    }

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        own_client = True
    try:
        resp = await client.post(url, json=payload)
        if resp.is_error:
            return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
        data = resp.json()
        if data.get("ok"):
            emit_agent_event(
                "telegram_bot",
                "SUCCESS",
                f"Kirim prompt approval {decision_log.symbol} ({decision_log.ai_action})",
                symbol=decision_log.symbol,
                detail=f"Menunggu klik Approve / Reject user (#{decision_log.id})",
            )
            msg_id = ((data.get("result") or {}).get("message_id")) if isinstance(data, dict) else None
            if msg_id is not None:
                snap = dict(decision_log.input_snapshot_json or {}) if isinstance(decision_log.input_snapshot_json, dict) else {}
                snap["_telegram_prompt"] = {"chat_id": target, "message_id": msg_id}
                decision_log.input_snapshot_json = snap
            return True, "OK"
        return False, str(data.get("description") or "Telegram error")
    except Exception as exc:
        return False, str(exc)[:200]
    finally:
        if own_client:
            await client.aclose()


async def notify_pending_approval_if_enabled(
    db: Session,
    decision_log_id: Optional[int],
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> tuple[bool, str]:
    """Send inline [Approve]/[Reject] Telegram prompt if Telegram is enabled and decision is PENDING_APPROVAL."""
    if not decision_log_id:
        return False, "No decision_log_id"
    rt_cfg = resolve_runtime_settings(db)
    if not rt_cfg.get("telegram_enabled"):
        return False, "Telegram nonaktif"
    token = str(rt_cfg.get("telegram_bot_token") or "").strip()
    chat_id = str(rt_cfg.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return False, "Telegram token/chat_id belum terkonfigurasi"

    log_row = db.get(AIDecisionLog, int(decision_log_id))
    if log_row is None or log_row.execution_status != "PENDING_APPROVAL":
        return False, "Decision tidak berstatus PENDING_APPROVAL"

    ok, msg = await send_semi_auto_approval_prompt(token, chat_id, log_row, client=client)
    if ok:
        try:
            db.add(log_row)
            db.commit()
        except Exception as exc:
            log.debug("Failed to persist _telegram_prompt metadata: %s", exc)
    return ok, msg


async def sync_web_decision_to_telegram(
    db: Session,
    decision_id: int,
    *,
    verb: str,
    result: dict[str, Any],
    client: Optional[httpx.AsyncClient] = None,
) -> None:
    """When approved/rejected via Web UI, clear the inline buttons in Telegram and send a status confirmation."""
    rt_cfg = resolve_runtime_settings(db)
    if not rt_cfg.get("telegram_enabled"):
        return
    token = str(rt_cfg.get("telegram_bot_token") or "").strip()
    chat_id = str(rt_cfg.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return

    log_row = db.get(AIDecisionLog, int(decision_id))
    prompt_meta = {}
    if log_row is not None and isinstance(log_row.input_snapshot_json, dict):
        pm = log_row.input_snapshot_json.get("_telegram_prompt")
        if isinstance(pm, dict):
            prompt_meta = pm

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        own_client = True
    try:
        msg_id = prompt_meta.get("message_id")
        msg_chat = str(prompt_meta.get("chat_id") or chat_id).strip()
        if msg_id and msg_chat:
            try:
                await client.post(
                    f"{TELEGRAM_API_BASE}/bot{token}/editMessageReplyMarkup",
                    json={
                        "chat_id": msg_chat,
                        "message_id": msg_id,
                        "reply_markup": {"inline_keyboard": []},
                    },
                )
            except Exception as exc:
                log.debug("editMessageReplyMarkup from web sync failed: %s", exc)

        verb_u = str(verb or "").strip().upper()
        exec_st = str(result.get("execution_status") or "").upper()
        if verb_u == "APPROVE" and exec_st == "EXECUTED":
            header = "✅ <b>APPROVED (Web)</b>"
        elif verb_u == "REJECT" and exec_st == "REJECTED":
            header = "❌ <b>REJECTED (Web)</b>"
        else:
            header = f"ℹ️ <b>{html_escape(exec_st or verb_u)} (Web)</b>"
        body = html_escape(str(result.get("message") or f"Keputusan #{decision_id} -> {exec_st}"))
        try:
            await send_telegram_message(token, chat_id, f"{header}\n{body}")
        except Exception as exc:
            log.debug("send_telegram_message from web sync failed: %s", exc)
    finally:
        if own_client:
            await client.aclose()


async def process_telegram_polling_updates(
    db: Session,
    *,
    bot_token: str,
    chat_id: str,
    updates: list[dict[str, Any]],
    client: Optional[httpx.AsyncClient] = None,
) -> int:
    """Process a batch of Telegram getUpdates objects and return the next update offset."""
    next_offset = 0
    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(10.0))
        own_client = True
    try:
        for upd in updates:
            if not isinstance(upd, dict):
                continue
            uid = upd.get("update_id")
            if isinstance(uid, int) and uid + 1 > next_offset:
                next_offset = uid + 1

            live_px: Optional[float] = None
            cb_obj = upd.get("callback_query")
            if isinstance(cb_obj, dict):
                cb_data = str(cb_obj.get("data") or "").strip()
                if cb_data.startswith(("approve:", "approve_limit:", "approve_market:")):
                    try:
                        dec_id = int(cb_data.split(":", 1)[1])
                        row_peek = db.get(AIDecisionLog, dec_id)
                        if row_peek is not None and row_peek.decision_type == "ENTRY":
                            live_px = await fetch_live_symbol_price(db, row_peek.symbol)
                    except Exception:
                        pass

            res = handle_telegram_update(db, upd, allowed_chat_id=chat_id, live_price=live_px)
            cb_id = res.get("callback_query_id")
            if cb_id and bot_token:
                try:
                    await client.post(
                        f"{TELEGRAM_API_BASE}/bot{bot_token}/answerCallbackQuery",
                        json={"callback_query_id": cb_id},
                    )
                except Exception as exc:
                    log.debug("answerCallbackQuery failed: %s", exc)

            # Remove inline [Approve]/[Reject] buttons from original prompt message once processed
            msg_id = res.get("message_id")
            msg_chat = res.get("chat_id") or chat_id
            if msg_id and msg_chat and bot_token and res.get("action") in ("APPROVE", "REJECT"):
                try:
                    await client.post(
                        f"{TELEGRAM_API_BASE}/bot{bot_token}/editMessageReplyMarkup",
                        json={
                            "chat_id": msg_chat,
                            "message_id": msg_id,
                            "reply_markup": {"inline_keyboard": []},
                        },
                    )
                except Exception as exc:
                    log.debug("editMessageReplyMarkup failed: %s", exc)

            if res.get("handled") and res.get("reply_text") and bot_token and chat_id:
                try:
                    await send_telegram_message(bot_token, chat_id, res["reply_text"])
                except Exception as exc:
                    log.warning("Failed to send Telegram reply: %s", exc)
        return next_offset
    finally:
        if own_client:
            await client.aclose()


async def telegram_bot_polling_loop(
    *,
    poll_timeout_seconds: int = 20,
    idle_sleep_seconds: float = 15.0,
) -> None:
    """Background long-polling listener for 2-way Telegram commands & SEMI_AUTO inline approvals."""
    offset: Optional[int] = None
    log.info("Telegram 2-way bot polling loop started.")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(float(poll_timeout_seconds + 10))) as client:
            while True:
                token = ""
                chat_id = ""
                should_poll = False
                db = SessionLocal()
                try:
                    rt_cfg = resolve_runtime_settings(db)
                    cfg = get_or_create_automation_config(db)
                    token = str(rt_cfg.get("telegram_bot_token") or "").strip()
                    chat_id = str(rt_cfg.get("telegram_chat_id") or "").strip()
                    should_poll = bool(
                        rt_cfg.get("telegram_enabled")
                        and token
                        and chat_id
                        and cfg.enabled
                        and str(cfg.mode or "OFF").upper() != "OFF"
                    )
                except Exception as exc:
                    log.debug("Telegram polling config check failed: %s", exc)
                finally:
                    db.close()

                if not should_poll:
                    await asyncio.sleep(idle_sleep_seconds)
                    continue

                params: dict[str, Any] = {
                    "timeout": poll_timeout_seconds,
                    "allowed_updates": '["message","callback_query"]',
                }
                if offset is not None:
                    params["offset"] = offset

                try:
                    resp = await client.get(f"{TELEGRAM_API_BASE}/bot{token}/getUpdates", params=params)
                    if resp.status_code == 409:
                        log.warning("Telegram getUpdates 409 Conflict (webhook/other poller active); backing off 30s.")
                        await asyncio.sleep(30.0)
                        continue
                    if resp.is_error:
                        log.warning("Telegram getUpdates HTTP %s: %s", resp.status_code, resp.text[:160])
                        await asyncio.sleep(10.0)
                        continue
                    payload = resp.json()
                    updates = payload.get("result") if isinstance(payload, dict) else None
                    if isinstance(updates, list) and updates:
                        db_handle = SessionLocal()
                        try:
                            new_offset = await process_telegram_polling_updates(
                                db_handle,
                                bot_token=token,
                                chat_id=chat_id,
                                updates=updates,
                                client=client,
                            )
                            if new_offset > 0:
                                offset = new_offset
                        finally:
                            db_handle.close()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.debug("Telegram polling transient error: %s", exc)
                    await asyncio.sleep(8.0)
    except asyncio.CancelledError:
        log.info("Telegram 2-way bot polling loop stopped.")
        raise
