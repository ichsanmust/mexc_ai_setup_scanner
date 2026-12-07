"""Two-way Telegram Bot remote control (/status, /pause, /resume, /close_all) & SEMI_AUTO inline approvals."""

from __future__ import annotations

from html import escape as html_escape
import logging
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from ..core.telegram_notifier import TELEGRAM_API_BASE
from ..models import AIDecisionLog, PaperPosition, TradeSetup, utcnow
from .config import get_or_create_automation_config, set_kill_switch
from .paper_broker import ACTIVE_PAPER_STATUSES, PaperBroker
from .portfolio_state import build_portfolio_state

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


def approve_pending_decision(
    db: Session,
    decision_id: int,
    *,
    approver: str = "manual",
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
        portfolio = build_portfolio_state(db, mode="PAPER", now=now)
        base_equity = portfolio.equity_usdt if portfolio.equity_usdt > 0 else float(cfg.paper_initial_balance_usdt or 1000.0)
        mult = float(log_row.position_size_multiplier or 1.0)
        risk_usdt = round(base_equity * (float(cfg.max_risk_per_trade_pct or 1.0) / 100.0) * mult, 4)

        pos, _created = PaperBroker.open_position(
            db,
            cfg,
            symbol=setup.symbol,
            direction=setup.decision,
            entry_type=setup.entry_type,
            entry_price=float(setup.entry_price),
            stop_loss=float(setup.stop_loss),
            take_profit=float(setup.take_profit),
            risk_usdt=risk_usdt,
            setup_id=setup.id,
            idempotency_key=f"approved_decision:{log_row.id}",
            notes=f"Approved by {approver}: {log_row.reasoning or ''}"[:500],
            now=now,
        )
        log_row.position_id = f"paper:{pos.id}"
        log_row.execution_status = "EXECUTED"
        db.commit()
        return {
            "decision_id": log_row.id,
            "execution_status": "EXECUTED",
            "paper_position_id": pos.id,
            "message": f"Disetujui ({approver}) — Paper position #{pos.id} dibuat ({pos.status})",
        }

    # For position management approvals, mark executed (caller/UI handles specific mutation)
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
    """Reject a PENDING_APPROVAL AI decision log."""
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
) -> dict[str, Any]:
    """Process a single Telegram Bot API Update object (message command or inline callback_query)."""
    target_chat = str(allowed_chat_id or "").strip()

    # 1. Inline Button Callback (SEMI_AUTO Approve / Reject)
    cb = update.get("callback_query")
    if isinstance(cb, dict):
        cb_chat = str(((cb.get("message") or {}).get("chat") or {}).get("id") or "").strip()
        if not target_chat or cb_chat != target_chat:
            return {"handled": False, "unauthorized": True, "reply_text": ""}
        data = str(cb.get("data") or "").strip()
        if data.startswith("approve:"):
            try:
                dec_id = int(data.split(":", 1)[1])
                res = approve_pending_decision(db, dec_id, approver="telegram")
                return {
                    "handled": True,
                    "action": "APPROVE",
                    "callback_query_id": cb.get("id"),
                    "reply_text": f"✅ {res['message']}",
                    "result": res,
                }
            except Exception as exc:
                return {"handled": True, "action": "APPROVE_ERROR", "reply_text": f"⚠️ Gagal approve: {exc}"}
        if data.startswith("reject:"):
            try:
                dec_id = int(data.split(":", 1)[1])
                res = reject_pending_decision(db, dec_id, rejector="telegram")
                return {
                    "handled": True,
                    "action": "REJECT",
                    "callback_query_id": cb.get("id"),
                    "reply_text": f"❌ {res['message']}",
                    "result": res,
                }
            except Exception as exc:
                return {"handled": True, "action": "REJECT_ERROR", "reply_text": f"⚠️ Gagal reject: {exc}"}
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
    if decision_log.reasoning:
        lines.append(f"<i>{html_escape(decision_log.reasoning[:300])}</i>")

    payload = {
        "chat_id": target,
        "text": "\n".join(lines),
        "parse_mode": "HTML",
        "reply_markup": {
            "inline_keyboard": [
                [
                    {"text": "✅ Approve", "callback_data": f"approve:{decision_log.id}"},
                    {"text": "❌ Reject", "callback_data": f"reject:{decision_log.id}"},
                ]
            ]
        },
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
        return (True, "OK") if data.get("ok") else (False, str(data.get("description") or "Telegram error"))
    except Exception as exc:
        return False, str(exc)[:200]
    finally:
        if own_client:
            await client.aclose()
