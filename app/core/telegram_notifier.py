"""Lightweight async Telegram Bot notifier for trade setups and MEXC-executed order lifecycle."""

import asyncio
from html import escape as html_escape
import logging
from typing import Any, Coroutine, Optional

import httpx

from .agent_activity import emit_agent_event

log = logging.getLogger(__name__)

TELEGRAM_API_BASE = "https://api.telegram.org"


def _fmt_price(val: float | None) -> str:
    """Format price as clean copy-pasteable decimal (no thousands comma for exchange inputs)."""
    if val is None:
        return "-"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return "-"
    if f == 0:
        return "0"
    if abs(f) >= 1000:
        return f"{f:.2f}".rstrip("0").rstrip(".")
    if abs(f) >= 1:
        return f"{f:.4f}".rstrip("0").rstrip(".")
    return f"{f:.8f}".rstrip("0").rstrip(".")


async def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    client: Optional[httpx.AsyncClient] = None,
    timeout_seconds: float = 10.0,
) -> tuple[bool, str]:
    """Send an HTML-formatted message via Telegram Bot API. Never raises."""
    token = (bot_token or "").strip()
    target = (chat_id or "").strip()
    if not token or not target:
        return False, "Telegram Bot Token atau Chat ID belum diisi."

    url = f"{TELEGRAM_API_BASE}/bot{token}/sendMessage"
    payload = {
        "chat_id": target,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    own_client = False
    if client is None:
        client = httpx.AsyncClient(timeout=httpx.Timeout(timeout_seconds))
        own_client = True

    try:
        resp = await client.post(url, json=payload)
        if resp.is_error:
            detail = resp.text[:250]
            log.warning("Telegram sendMessage failed HTTP %s: %s", resp.status_code, detail)
            return False, f"HTTP {resp.status_code}: {detail}"
        data = resp.json()
        if not data.get("ok"):
            desc = str(data.get("description") or "Unknown Telegram error")
            log.warning("Telegram API error: %s", desc)
            return False, desc
        return True, "OK"
    except Exception as exc:
        log.warning("Telegram sendMessage exception: %s", exc)
        return False, str(exc)[:250]
    finally:
        if own_client:
            await client.aclose()


async def test_telegram_connection(bot_token: str, chat_id: str) -> dict[str, Any]:
    """Send a test ping message to verify Telegram Bot Token and Chat ID."""
    ok, detail = await send_telegram_message(
        bot_token,
        chat_id,
        "<b>MEXC AI Setup Scanner</b>\nNotifikasi Telegram berhasil terhubung.",
    )
    return {
        "success": ok,
        "message": "Pesan uji berhasil dikirim ke Telegram." if ok else f"Gagal kirim ke Telegram: {detail}",
    }


def _is_enabled(rt_cfg: dict[str, Any], flag_key: str) -> tuple[bool, str, str]:
    if not rt_cfg.get("telegram_enabled"):
        return False, "", ""
    if not rt_cfg.get(flag_key, True):
        return False, "", ""
    token = str(rt_cfg.get("telegram_bot_token") or "").strip()
    chat_id = str(rt_cfg.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return False, "", ""
    return True, token, chat_id


async def notify_new_setup(
    rt_cfg: dict[str, Any],
    setup_info: dict[str, Any],
    *,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when any scan mode creates a valid TradeSetup."""
    ok_cfg, token, chat_id = _is_enabled(rt_cfg, "telegram_notify_new_setup")
    if not ok_cfg:
        return False

    decision = str(setup_info.get("decision") or "LONG").upper()
    icon = "🟢" if decision == "LONG" else "🔴"
    sym = html_escape(str(setup_info.get("symbol") or "-"))
    strat = html_escape(str(setup_info.get("strategy_used") or "-"))
    entry_type = html_escape(str(setup_info.get("entry_type") or "LIMIT"))
    mode = html_escape(str(setup_info.get("pair_selection_mode") or "-"))
    conf = setup_info.get("confidence")
    rr = setup_info.get("risk_reward_ratio")
    triggers = setup_info.get("event_triggers") or []
    rationale = html_escape(str(setup_info.get("rationale") or "").strip()[:260])

    lines = [
        f"{icon} <b>SETUP BARU: <code>{sym}</code> ({decision})</b>",
        f"Strategi: <code>{strat}</code> | Mode: <code>{mode}</code>",
        f"Entry ({entry_type}): <code>{_fmt_price(setup_info.get('entry_price'))}</code>",
        f"SL: <code>{_fmt_price(setup_info.get('stop_loss'))}</code> | TP: <code>{_fmt_price(setup_info.get('take_profit'))}</code>",
        f"R:R: <b>{float(rr):.2f}</b> | Confidence: <b>{conf}%</b>" if rr is not None else f"Confidence: <b>{conf}%</b>",
    ]
    if setup_info.get("quiet_market_mode"):
        lines.append("🌙 <b>Mode Market Sepi</b> — filter dilonggarkan, pertimbangkan ukuran posisi lebih kecil")
    critic = setup_info.get("ai_critic") or {}
    if critic.get("verdict") == "REJECT":
        crit_txt = html_escape(str(critic.get("reason") or "; ".join(critic.get("risk_flags") or []) or "-")[:200])
        lines.append(f"⚠️ <b>Critic: berisiko</b> — {crit_txt}")
    if triggers:
        lines.append(f"Radar Trigger: <code>{html_escape(', '.join(str(t) for t in triggers[:4]))}</code>")
    if rationale:
        lines.append(f"<i>{rationale}</i>")

    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    if ok:
        raw_sym = str(setup_info.get("symbol") or "")
        emit_agent_event(
            "telegram_bot",
            "SUCCESS",
            f"Notif Setup Baru {raw_sym} ({decision})",
            symbol=raw_sym,
            detail=f"{setup_info.get('strategy_used') or '-'} • Conf {conf}%",
            handoff_from="analyzer",
            handoff_label=f"Notif {raw_sym}",
        )
    return ok


async def notify_mexc_entry_hit(
    rt_cfg: dict[str, Any],
    *,
    symbol: str,
    decision: str,
    strategy: str,
    fill_price: float,
    stop_loss: float,
    take_profit: float,
    order_id: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when a MEXC LIMIT order fills (MEXC orders only)."""
    ok_cfg, token, chat_id = _is_enabled(rt_cfg, "telegram_notify_entry_hit")
    if not ok_cfg:
        return False

    dec = str(decision or "LONG").upper()
    icon = "✅"
    lines = [
        f"{icon} <b>ENTRY HIT (MEXC): <code>{html_escape(symbol)}</code> ({dec})</b>",
        f"Strategi: <code>{html_escape(strategy)}</code>",
        f"Fill Price: <code>{_fmt_price(fill_price)}</code>",
        f"SL: <code>{_fmt_price(stop_loss)}</code> | TP: <code>{_fmt_price(take_profit)}</code>",
    ]
    if order_id:
        lines.append(f"Order ID: <code>{html_escape(str(order_id))}</code>")

    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    return ok


async def notify_mexc_tp50_bep(
    rt_cfg: dict[str, Any],
    *,
    symbol: str,
    decision: str,
    event_label: str,
    price: float,
    bep_price: Optional[float] = None,
    pct: int = 50,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when a MEXC position hits TP50 milestone or Auto SL->BEP."""
    ok_cfg, token, chat_id = _is_enabled(rt_cfg, "telegram_notify_tp50_bep")
    if not ok_cfg:
        return False

    dec = str(decision or "LONG").upper()
    lines = [
        f"🛡️ <b>{html_escape(event_label)} (MEXC): <code>{html_escape(symbol)}</code> ({dec})</b>",
        f"Harga: <code>{_fmt_price(price)}</code> (Target ≥{int(pct)}% TP)",
    ]
    if bep_price is not None and bep_price > 0:
        lines.append(f"SL BEP Baru: <code>{_fmt_price(bep_price)}</code>")

    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    return ok


async def notify_mexc_position_closed(
    rt_cfg: dict[str, Any],
    *,
    symbol: str,
    decision: str,
    new_status: str,
    close_reason: str,
    close_price: float,
    realized_pnl: float,
    fee_usdt: float,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when a MEXC position closes (HIT_TP / HIT_SL / BEP)."""
    ok_cfg, token, chat_id = _is_enabled(rt_cfg, "telegram_notify_tp_sl")
    if not ok_cfg:
        return False

    st = str(new_status or "").upper()
    if st == "HIT_TP":
        icon, title = "🎯", "HIT TP"
    elif st == "HIT_SL":
        icon, title = "🛑", "HIT SL"
    elif st == "BEP":
        icon, title = "⚖️", "CLOSED BEP"
    else:
        icon, title = "📌", st or "CLOSED"

    dec = str(decision or "LONG").upper()
    lines = [
        f"{icon} <b>{title} (MEXC): <code>{html_escape(symbol)}</code> ({dec})</b>",
        f"Close Price: <code>{_fmt_price(close_price)}</code> ({html_escape(close_reason)})",
        f"Realized PnL: <b>{realized_pnl:+.4f} USDT</b> | Fee: {fee_usdt:.4f} USDT",
    ]
    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    return ok


async def notify_btc_reversal(
    rt_cfg: dict[str, Any],
    *,
    direction: str,
    btc_price: float,
    move_pct: float,
    reason: str,
    affected_setups: list[dict[str, Any]],
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when BTC intraday reversal threatens active opposing setups."""
    if not rt_cfg.get("telegram_enabled"):
        return False
    token = str(rt_cfg.get("telegram_bot_token") or "").strip()
    chat_id = str(rt_cfg.get("telegram_chat_id") or "").strip()
    if not token or not chat_id:
        return False

    rev_dir = str(direction or "").upper()
    opposing_dir = "SHORT" if rev_dir == "UP" else "LONG"
    icon = "🚨📈" if rev_dir == "UP" else "🚨📉"
    arrow_txt = "NAIK (Reversal UP)" if rev_dir == "UP" else "TURUN (Reversal DOWN)"

    lines = [
        f"{icon} <b>PERINGATAN BTC BALIK ARAH {arrow_txt}</b>",
        f"BTC_USDT: <code>{_fmt_price(btc_price)}</code> ({move_pct:+.2f}%)",
        f"Sinyal: {html_escape(reason or '-')}",
    ]
    if affected_setups:
        syms = ", ".join(
            f"<code>{html_escape(str(s.get('symbol') or '-'))}</code> ({html_escape(str(s.get('status') or '-'))})"
            for s in affected_setups[:8]
        )
        extra = f" +{len(affected_setups) - 8} lainnya" if len(affected_setups) > 8 else ""
        lines.append(f"⚠️ <b>{len(affected_setups)} setup {opposing_dir} aktif berlawanan:</b> {syms}{extra}")
        lines.append(
            f"Saran: pertimbangkan batalkan limit {opposing_dir} yang masih OPEN, atau ketatkan SL / evaluasi posisi aktif."
        )

    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    if ok:
        emit_agent_event(
            "telegram_bot",
            "SUCCESS",
            f"Kirim Alert BTC Reversal {direction}",
            symbol="BTC_USDT",
            detail=f"Move {move_pct:+.2f}%",
            handoff_from="btc_radar",
            handoff_label=f"BTC {direction}",
        )
    return ok


async def notify_ai_position_entry(
    rt_cfg: dict[str, Any],
    *,
    venue_tag: str = "PAPER",
    symbol: str,
    direction: str,
    entry_type: str = "LIMIT",
    entry_price: float,
    stop_loss: float,
    take_profit: float,
    leverage: int = 5,
    margin_usdt: float = 0.0,
    risk_usdt: float = 0.0,
    position_id: Optional[int | str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when AI Automation opens/fills a position (Paper Shadow or Phase 6 Live)."""
    ok_cfg, token, chat_id = _is_enabled(rt_cfg, "telegram_notify_entry_hit")
    if not ok_cfg:
        return False
    dir_u = str(direction or "LONG").upper()
    vtag = str(venue_tag or "PAPER").upper()
    icon = "🟢" if dir_u == "LONG" else "🔴"
    sym_esc = html_escape(symbol)
    pos_txt = f" (#{position_id})" if position_id is not None else ""
    tp_txt = _fmt_price(take_profit) if take_profit and take_profit > 0 else "Open (Trailing)"
    lines = [
        f"{icon} <b>[{html_escape(vtag)}] ENTRY TERISI: <code>{sym_esc}</code> ({dir_u}){pos_txt}</b>",
        f"Tipe: <code>{html_escape(entry_type)}</code> | Leverage: <b>{int(leverage)}x</b>",
        f"Entry: <code>{_fmt_price(entry_price)}</code> | SL: <code>{_fmt_price(stop_loss)}</code> | TP: <code>{tp_txt}</code>",
        f"Margin: <b>${float(margin_usdt):.2f}</b> | Risk: <b>${float(risk_usdt):.2f}</b>",
    ]
    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    if ok:
        emit_agent_event(
            "telegram_bot",
            "SUCCESS",
            f"[{vtag}] Notif Entry {symbol} ({dir_u})",
            symbol=symbol,
            detail=f"Entry @ {_fmt_price(entry_price)}",
            handoff_from="risk_broker",
            handoff_label="Entry Hit",
        )
    return ok


async def notify_ai_position_action(
    rt_cfg: dict[str, Any],
    *,
    venue_tag: str = "PAPER",
    symbol: str,
    direction: str,
    action_label: str,
    mark_price: Optional[float] = None,
    stop_loss: Optional[float] = None,
    take_profit: Optional[float] = None,
    detail: str = "",
    position_id: Optional[int | str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when AI Position Manager executes PARTIAL_CLOSE, MOVE_SL, SL-BEP, TRAILING SL, or TP EXT/OPEN."""
    ok_cfg, token, chat_id = _is_enabled(rt_cfg, "telegram_notify_tp50_bep")
    if not ok_cfg:
        return False
    dir_u = str(direction or "LONG").upper()
    vtag = str(venue_tag or "PAPER").upper()
    sym_esc = html_escape(symbol)
    pos_txt = f" (#{position_id})" if position_id is not None else ""
    tp_txt = _fmt_price(take_profit) if (take_profit is not None and take_profit > 0) else "Open (Trailing)"
    lines = [
        f"🛡️ <b>[{html_escape(vtag)}] AI {html_escape(action_label)}: <code>{sym_esc}</code> ({dir_u}){pos_txt}</b>",
    ]
    px_parts = []
    if mark_price is not None and mark_price > 0:
        px_parts.append(f"Mark: <code>{_fmt_price(mark_price)}</code>")
    if stop_loss is not None and stop_loss > 0:
        px_parts.append(f"SL: <code>{_fmt_price(stop_loss)}</code>")
    if take_profit is not None:
        px_parts.append(f"TP: <code>{tp_txt}</code>")
    if px_parts:
        lines.append(" | ".join(px_parts))
    if detail:
        lines.append(f"<i>{html_escape(detail[:260])}</i>")
    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    if ok:
        emit_agent_event(
            "telegram_bot",
            "SUCCESS",
            f"[{vtag}] Notif {action_label} {symbol}",
            symbol=symbol,
            detail=detail[:160],
            handoff_from="risk_broker",
            handoff_label=action_label[:20],
        )
    return ok


async def notify_ai_position_closed(
    rt_cfg: dict[str, Any],
    *,
    venue_tag: str = "PAPER",
    symbol: str,
    direction: str,
    close_reason: str,
    entry_price: Optional[float] = None,
    close_price: Optional[float] = None,
    realized_pnl_usdt: float = 0.0,
    position_id: Optional[int | str] = None,
    client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """Notify Telegram when an AI-managed position closes (HIT_TP, TRAILING_TP, SL_HIT, BEP, AI_CLOSE)."""
    ok_cfg, token, chat_id = _is_enabled(rt_cfg, "telegram_notify_tp_sl")
    if not ok_cfg:
        return False
    dir_u = str(direction or "LONG").upper()
    vtag = str(venue_tag or "PAPER").upper()
    reason_u = str(close_reason or "CLOSED").upper()
    pnl = float(realized_pnl_usdt or 0.0)
    if reason_u in ("TP_HIT", "TRAILING_TP") or pnl > 0.005:
        icon = "🎯"
    elif reason_u == "BEP" or abs(pnl) <= 0.005:
        icon = "🛡️"
    else:
        icon = "🛑"
    pnl_sign = "+" if pnl >= 0 else ""
    sym_esc = html_escape(symbol)
    pos_txt = f" (#{position_id})" if position_id is not None else ""
    lines = [
        f"{icon} <b>[{html_escape(vtag)}] CLOSED ({html_escape(reason_u)}): <code>{sym_esc}</code> ({dir_u}){pos_txt}</b>",
        f"Entry: <code>{_fmt_price(entry_price)}</code> → Close: <code>{_fmt_price(close_price)}</code>",
        f"Realized PnL: <b>{pnl_sign}${pnl:.4f} USDT</b>",
    ]
    ok, _ = await send_telegram_message(token, chat_id, "\n".join(lines), client=client)
    if ok:
        emit_agent_event(
            "telegram_bot",
            "SUCCESS",
            f"[{vtag}] Closed {symbol} ({pnl_sign}${pnl:.2f})",
            symbol=symbol,
            detail=f"{reason_u} @ {_fmt_price(close_price)}",
            handoff_from="risk_broker",
            handoff_label=reason_u,
        )
    return ok


def schedule_telegram_notification(coro: Coroutine[Any, Any, Any]) -> None:
    """Fire-and-forget a Telegram coroutine on the running event loop without blocking callers."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        coro.close()
        return
    task = loop.create_task(coro)

    def _done(t: asyncio.Task[Any]) -> None:
        try:
            exc = t.exception()
            if exc is not None:
                log.debug("Background Telegram task error: %s", exc)
        except asyncio.CancelledError:
            pass

    task.add_done_callback(_done)
