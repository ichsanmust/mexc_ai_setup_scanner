"""Dual setup invalidation checker: deterministic background check (Option 1) & on-demand AI evaluation (Option 2)."""

from datetime import datetime, timedelta
import json
import logging
from typing import Any, Optional

import httpx
from sqlalchemy.orm import Session

from ..ai.analyzer import (
    _build_llm_request,
    _extract_choice_fields,
    _extract_json_content,
    _post_llm_with_temp_fallback,
    resolve_active_llm_config,
)
from ..config import settings
from ..models import TradeSetup, utcnow
from ..scanner.features import summarize_timeframe
from ..scanner.mexc_public import MexcPublicClient
from ..web.ws_manager import ws_manager
from .market_mover import detect_btc_intraday_reversal
from .runtime_settings import resolve_runtime_settings

log = logging.getLogger(__name__)

ACTIVE_INVALIDATION_STATUSES = ("OPEN", "ENTRY_HIT", "EXTENDED", "MANUAL_TAKEN")


def _fmt_price_str(value: float) -> str:
    return f"{float(value):.8f}".rstrip("0").rstrip(".")


def _resolve_setup_timeframes(setup: TradeSetup) -> tuple[str, str]:
    """Read HTF and LTF intervals from setup's original snapshot, falling back to config defaults."""
    snap = setup.features_snapshot if isinstance(setup.features_snapshot, dict) else {}
    htf_iv = str((snap.get("htf_1h") or {}).get("interval") or settings.htf_interval or "Min60")
    ltf_iv = str((snap.get("ltf_15m") or {}).get("interval") or settings.ltf_interval or "Min15")
    return htf_iv, ltf_iv


def evaluate_setup_invalidation_deterministic(
    setup: TradeSetup,
    *,
    htf_summary: dict[str, Any],
    ltf_summary: dict[str, Any],
    live_price: Optional[float] = None,
    btc_reversal: Optional[dict[str, Any]] = None,
) -> tuple[str, str]:
    """Evaluate a single active setup deterministically against live HTF/LTF closed candles.

    Returns (status, detail) where status is one of: VALID, WARNING, INVALIDATED.
    """
    decision = (setup.decision or "LONG").strip().upper()
    is_long = decision != "SHORT"
    eff_entry = float(setup.manual_entry_price if setup.manual_entry_price is not None else setup.entry_price)
    sl = float(setup.stop_loss)
    inv_price = float(setup.invalidation_price) if setup.invalidation_price is not None and float(setup.invalidation_price) > 0 else None

    # Use invalidation_price only if it lies on the risk side of entry; otherwise fall back to SL
    trigger_price = sl
    trigger_label = "Stop Loss"
    if inv_price is not None:
        if (is_long and inv_price < eff_entry) or (not is_long and inv_price > eff_entry):
            trigger_price = inv_price
            trigger_label = "Level Invalidasi"

    ltf_close = float(ltf_summary.get("close") or 0.0)
    ltf_ema50 = float(ltf_summary.get("ema50") or 0.0)
    ltf_bias = str(ltf_summary.get("ema_bias") or "").upper()
    ltf_iv = str(ltf_summary.get("interval") or "LTF")
    htf_bias = str(htf_summary.get("ema_bias") or "").upper()
    htf_iv = str(htf_summary.get("interval") or "HTF")
    ref_price = float(live_price) if live_price and live_price > 0 else ltf_close

    stage_hint = (
        "Setup masih OPEN — pertimbangkan batalkan/skip order entry."
        if setup.status in ("OPEN", "EXTENDED")
        else "Posisi sudah ENTRY — pertimbangkan cut loss lebih cepat atau evaluasi ulang risiko."
    )

    # Rule 1 (Strict): Only declare INVALIDATED automatically when a closed LTF candle
    # actually breaches the explicit invalidation_price or Stop Loss level.
    if ltf_close > 0:
        if is_long and ltf_close < trigger_price:
            return (
                "INVALIDATED",
                f"Candle {ltf_iv} close ({_fmt_price_str(ltf_close)}) menembus di bawah {trigger_label} "
                f"({_fmt_price_str(trigger_price)}). {stage_hint}",
            )
        if not is_long and ltf_close > trigger_price:
            return (
                "INVALIDATED",
                f"Candle {ltf_iv} close ({_fmt_price_str(ltf_close)}) menembus di atas {trigger_label} "
                f"({_fmt_price_str(trigger_price)}). {stage_hint}",
            )

    risk_dist = abs(eff_entry - sl)
    adverse_ratio = 0.0
    if risk_dist > 0 and ref_price > 0:
        adverse_move = (eff_entry - ref_price) if is_long else (ref_price - eff_entry)
        adverse_ratio = adverse_move / risk_dist

    # Rule 2 (Warning): Price moved >= 75% of risk distance toward Stop Loss
    if adverse_ratio >= 0.75:
        pct = min(99, int(round(adverse_ratio * 100)))
        return (
            "WARNING",
            f"Waspada: harga ({_fmt_price_str(ref_price)}) sudah bergerak {pct}% menuju Stop Loss "
            f"({_fmt_price_str(sl)}). Biarkan SL bekerja — jangan geser SL menjauh; cut manual di sini "
            "secara historis tidak lebih baik dari menunggu SL.",
        )

    # Rule 3 (Warning): HTF trend opposing setup + LTF broke EMA 50 while price is already adverse
    if is_long and htf_bias == "BEARISH_ALIGNED" and ltf_ema50 > 0 and ltf_close < ltf_ema50 and adverse_ratio >= 0.25:
        return (
            "WARNING",
            f"Waspada: tren {htf_iv} BEARISH_ALIGNED dan close {ltf_iv} ({_fmt_price_str(ltf_close)}) "
            f"di bawah EMA 50 ({_fmt_price_str(ltf_ema50)}). Pantau ketat level {_fmt_price_str(trigger_price)}.",
        )
    if not is_long and htf_bias == "BULLISH_ALIGNED" and ltf_ema50 > 0 and ltf_close > ltf_ema50 and adverse_ratio >= 0.25:
        return (
            "WARNING",
            f"Waspada: tren {htf_iv} BULLISH_ALIGNED dan close {ltf_iv} ({_fmt_price_str(ltf_close)}) "
            f"di atas EMA 50 ({_fmt_price_str(ltf_ema50)}). Pantau ketat level {_fmt_price_str(trigger_price)}.",
        )

    # Rule 4 (Warning): LTF EMA bias opposing setup while price already moved adversely (>= 35% to SL)
    if is_long and ltf_bias == "BEARISH_ALIGNED" and adverse_ratio >= 0.35:
        return (
            "WARNING",
            f"Waspada: struktur {ltf_iv} melemah (EMA bias BEARISH_ALIGNED) berlawanan dengan LONG. "
            f"Pantau level {_fmt_price_str(trigger_price)}.",
        )
    if not is_long and ltf_bias == "BULLISH_ALIGNED" and adverse_ratio >= 0.35:
        return (
            "WARNING",
            f"Waspada: struktur {ltf_iv} berbalik (EMA bias BULLISH_ALIGNED) berlawanan dengan SHORT. "
            f"Pantau level {_fmt_price_str(trigger_price)}.",
        )

    # Rule 5 (Warning): Live BTC intraday reversal opposing altcoin setup direction
    if (
        isinstance(btc_reversal, dict)
        and (setup.symbol or "").strip().upper() != "BTC_USDT"
        and btc_reversal.get("direction") in ("UP", "DOWN")
    ):
        rev_dir = str(btc_reversal["direction"]).upper()
        # Replay 4-12 Des 2026: posisi yang kena peringatan ini rata-rata lebih baik ditutup di harga saat itu
        # daripada ditahan sampai SL/TP (+8.7R pada 22 trade searah BTC HTF, ambang 1.5%).
        btc_hint = (
            "Setup masih OPEN — pertimbangkan batalkan order entry."
            if setup.status in ("OPEN", "EXTENDED")
            else "Posisi sudah ENTRY — pertimbangkan tutup posisi / kecilkan risiko sekarang, jangan tunggu SL."
        )
        rev_reason = str(btc_reversal.get("reason") or f"{float(btc_reversal.get('move_pct') or 0.0):+.2f}%")
        if not is_long and rev_dir == "UP":
            return (
                "WARNING",
                f"Waspada BTC Reversal UP ({rev_reason}): BTC_USDT berbalik naik kuat melawan setup SHORT. {btc_hint}",
            )
        if is_long and rev_dir == "DOWN":
            return (
                "WARNING",
                f"Waspada BTC Reversal DOWN ({rev_reason}): BTC_USDT berbalik turun kuat melawan setup LONG. {btc_hint}",
            )

    return (
        "VALID",
        f"Struktur {htf_iv}/{ltf_iv} dan harga ({_fmt_price_str(ref_price)}) masih dalam batas aman untuk setup {decision}.",
    )


async def check_setups_invalidation(
    db: Session,
    mexc: MexcPublicClient,
    setup_ids: Optional[list[int]] = None,
) -> dict[str, Any]:
    """Run deterministic invalidation checks (Option 1) across all active setups."""
    query = db.query(TradeSetup).filter(TradeSetup.status.in_(ACTIVE_INVALIDATION_STATUSES))
    if setup_ids:
        query = query.filter(TradeSetup.id.in_(setup_ids))
    active_setups = query.order_by(TradeSetup.created_at.desc()).all()

    summary: dict[str, Any] = {
        "checked": 0,
        "valid": 0,
        "warning": 0,
        "invalidated": 0,
        "errors": 0,
    }
    if not active_setups:
        return summary

    # Group unique (symbol, interval) pairs to avoid duplicate MEXC API requests
    tf_cache: dict[tuple[str, str], dict[str, Any]] = {}
    ticker_cache: dict[str, float] = {}

    try:
        tickers = await mexc.get_all_tickers()
        for sym, t in tickers.items():
            lp = float(t.get("lastPrice") or t.get("fairPrice") or 0.0)
            if sym and lp > 0:
                ticker_cache[sym.upper()] = lp
    except Exception as exc:
        log.warning("Invalidation checker ticker fetch failed (continuing with candle close): %s", exc)

    now = utcnow()
    ai_grace_cutoff = now - timedelta(minutes=30)

    # Fetch live BTC_USDT 15m/1h context ONCE per batch when BTC Reversal Guard is enabled
    rt_cfg = resolve_runtime_settings(db)
    btc_reversal: Optional[dict[str, Any]] = None
    if rt_cfg.get("btc_reversal_guard_enabled", True) and any(
        (s.symbol or "").strip().upper() != "BTC_USDT" for s in active_setups
    ):
        try:
            btc_15m = await mexc.get_kline("BTC_USDT", interval="Min15", limit=120)
            btc_60m = await mexc.get_kline("BTC_USDT", interval="Min60", limit=120)
            btc_ltf_sum = summarize_timeframe(btc_15m, "Min15") if btc_15m and len(btc_15m) >= 30 else {}
            btc_htf_sum = summarize_timeframe(btc_60m, "Min60") if btc_60m and len(btc_60m) >= 30 else {}
            if btc_ltf_sum:
                btc_reversal = detect_btc_intraday_reversal(
                    btc_ltf_sum,
                    btc_htf_sum,
                    live_price=ticker_cache.get("BTC_USDT"),
                    pct_threshold=float(rt_cfg.get("btc_reversal_pct_threshold", 1.5)),
                )
        except Exception as exc:
            log.debug("Invalidation checker BTC context fetch failed (continuing without BTC check): %s", exc)

    for setup in active_setups:
        htf_iv, ltf_iv = _resolve_setup_timeframes(setup)
        try:
            for iv in (htf_iv, ltf_iv):
                key = (setup.symbol, iv)
                if key not in tf_cache:
                    candles = await mexc.get_kline(setup.symbol, interval=iv, limit=220)
                    if not candles or len(candles) < 30:
                        tf_cache[key] = {}
                    else:
                        tf_cache[key] = summarize_timeframe(candles, iv)

            htf_sum = tf_cache.get((setup.symbol, htf_iv)) or {}
            ltf_sum = tf_cache.get((setup.symbol, ltf_iv)) or {}
            if not ltf_sum:
                summary["errors"] += 1
                continue

            status, detail = evaluate_setup_invalidation_deterministic(
                setup,
                htf_summary=htf_sum,
                ltf_summary=ltf_sum,
                live_price=ticker_cache.get(setup.symbol.upper()),
                btc_reversal=btc_reversal,
            )

            # Respect recent on-demand AI verdict (<10m) unless deterministic rule sees hard INVALIDATED
            if (
                setup.invalidation_source == "AI"
                and setup.invalidation_checked_at is not None
                and setup.invalidation_checked_at >= ai_grace_cutoff
                and status != "INVALIDATED"
            ):
                summary["checked"] += 1
                cur = (setup.invalidation_status or "VALID").upper()
                if cur == "INVALIDATED":
                    summary["invalidated"] += 1
                elif cur == "WARNING":
                    summary["warning"] += 1
                else:
                    summary["valid"] += 1
                continue

            setup.invalidation_status = status
            setup.invalidation_detail = detail
            setup.invalidation_source = "AUTO"
            setup.invalidation_checked_at = now

            summary["checked"] += 1
            if status == "INVALIDATED":
                summary["invalidated"] += 1
            elif status == "WARNING":
                summary["warning"] += 1
            else:
                summary["valid"] += 1
        except Exception as exc:
            summary["errors"] += 1
            log.warning("Auto invalidation check failed for setup #%s (%s): %s", setup.id, setup.symbol, exc)

    db.commit()
    if summary.get("invalidated", 0) > 0 or summary.get("warning", 0) > 0:
        await ws_manager.broadcast("setups_updated", {"source": "invalidation", "stats": summary})
    return summary


def _build_ai_invalidation_schema() -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "mexc_setup_invalidation_check",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "enum": ["VALID", "WARNING", "INVALIDATED"],
                    },
                    "summary": {
                        "type": "string",
                        "description": "Analisis singkat 1-2 kalimat dalam Bahasa Indonesia terkait apakah kondisi invalidation_reason sudah terpicu oleh price action terbaru.",
                    },
                    "suggested_action": {
                        "type": "string",
                        "enum": ["HOLD", "TUNGGU_ENTRY", "PERTIMBANGKAN_EXIT", "BATALKAN_SETUP"],
                    },
                },
                "required": ["status", "summary", "suggested_action"],
                "additionalProperties": False,
            },
        },
    }


async def evaluate_setup_invalidation_with_ai(
    db: Session,
    setup: TradeSetup,
    mexc: MexcPublicClient,
) -> dict[str, Any]:
    """Run on-demand AI invalidation check (Option 2) against setup's invalidation_reason and fresh candles."""
    rt_cfg = resolve_runtime_settings(db)
    llm_cfg = resolve_active_llm_config(db)
    api_key = llm_cfg.get("api_key", "").strip()
    base_url = llm_cfg.get("base_url", "").strip()
    model_id = llm_cfg.get("model_id", "").strip()
    provider = llm_cfg.get("provider", "commandcode").strip()
    api_format = llm_cfg.get("api_format")

    if not api_key:
        raise RuntimeError(f"API Key untuk provider '{provider}' belum diisi.")
    if not base_url:
        raise RuntimeError(f"Base URL untuk provider '{provider}' belum diisi.")

    htf_iv, ltf_iv = _resolve_setup_timeframes(setup)
    htf_candles = await mexc.get_kline(setup.symbol, interval=htf_iv, limit=220)
    ltf_candles = await mexc.get_kline(setup.symbol, interval=ltf_iv, limit=220)
    if not ltf_candles or len(ltf_candles) < 30:
        raise RuntimeError(f"Data candle {setup.symbol} ({ltf_iv}) tidak mencukupi untuk pengecekan.")

    htf_sum = summarize_timeframe(htf_candles, htf_iv) if htf_candles and len(htf_candles) >= 30 else {}
    ltf_sum = summarize_timeframe(ltf_candles, ltf_iv)

    live_price = float(ltf_sum.get("close") or 0.0)
    btc_live_price: Optional[float] = None
    try:
        tickers = await mexc.get_all_tickers()
        ticker = tickers.get(setup.symbol) or tickers.get(setup.symbol.upper())
        if ticker and float(ticker.get("lastPrice") or ticker.get("fairPrice") or 0.0) > 0:
            live_price = float(ticker.get("lastPrice") or ticker.get("fairPrice"))
        btc_t = tickers.get("BTC_USDT")
        if btc_t and float(btc_t.get("lastPrice") or btc_t.get("fairPrice") or 0.0) > 0:
            btc_live_price = float(btc_t.get("lastPrice") or btc_t.get("fairPrice"))
    except Exception:
        pass

    # Include live BTC_USDT 15m/1h context so AI on-demand check also catches BTC intraday reversals
    btc_context_payload: Optional[dict[str, Any]] = None
    if (setup.symbol or "").strip().upper() != "BTC_USDT":
        try:
            btc_15m = await mexc.get_kline("BTC_USDT", interval="Min15", limit=120)
            btc_60m = await mexc.get_kline("BTC_USDT", interval="Min60", limit=120)
            btc_ltf_sum = summarize_timeframe(btc_15m, "Min15") if btc_15m and len(btc_15m) >= 30 else {}
            btc_htf_sum = summarize_timeframe(btc_60m, "Min60") if btc_60m and len(btc_60m) >= 30 else {}
            if btc_ltf_sum:
                btc_rev = detect_btc_intraday_reversal(
                    btc_ltf_sum,
                    btc_htf_sum,
                    live_price=btc_live_price,
                    pct_threshold=float(rt_cfg.get("btc_reversal_pct_threshold", 1.5)),
                )
                btc_context_payload = {
                    "symbol": "BTC_USDT",
                    "live_price": btc_live_price or btc_ltf_sum.get("close"),
                    "ltf_15m": {
                        "close": btc_ltf_sum.get("close"),
                        "ema_bias": btc_ltf_sum.get("ema_bias"),
                        "ema21_slope_pct": btc_ltf_sum.get("ema21_slope_pct"),
                        "return_1h_pct": btc_ltf_sum.get("return_1h_pct"),
                        "rsi14": btc_ltf_sum.get("rsi14"),
                        "structure_bias": btc_ltf_sum.get("structure_bias"),
                    },
                    "htf_1h": {
                        "ema_bias": btc_htf_sum.get("ema_bias"),
                        "structure_bias": btc_htf_sum.get("structure_bias"),
                    } if btc_htf_sum else None,
                    "reversal_signal": btc_rev,
                }
        except Exception as exc:
            log.debug("AI invalidation check BTC context fetch failed: %s", exc)

    eff_entry = float(setup.manual_entry_price if setup.manual_entry_price is not None else setup.entry_price)
    context_payload = {
        "setup": {
            "id": setup.id,
            "symbol": setup.symbol,
            "strategy_used": setup.strategy_used,
            "decision": setup.decision,
            "status": setup.status,
            "entry_price": eff_entry,
            "stop_loss": float(setup.stop_loss),
            "take_profit": float(setup.take_profit),
            "invalidation_price": float(setup.invalidation_price) if setup.invalidation_price is not None else None,
            "invalidation_reason": setup.invalidation_reason,
            "rationale": setup.rationale,
        },
        "current_market": {
            "live_price": live_price,
            "htf": {
                "interval": htf_iv,
                "close": htf_sum.get("close"),
                "ema_bias": htf_sum.get("ema_bias"),
                "structure_bias": htf_sum.get("structure_bias"),
                "ema21": htf_sum.get("ema21"),
                "ema50": htf_sum.get("ema50"),
                "rsi14": htf_sum.get("rsi14"),
            },
            "ltf": {
                "interval": ltf_iv,
                "close": ltf_sum.get("close"),
                "ema_bias": ltf_sum.get("ema_bias"),
                "structure_bias": ltf_sum.get("structure_bias"),
                "ema21": ltf_sum.get("ema21"),
                "ema50": ltf_sum.get("ema50"),
                "rsi14": ltf_sum.get("rsi14"),
                "dss": ltf_sum.get("dss"),
                "dss_signal": ltf_sum.get("dss_signal"),
                "recent_candles": (ltf_sum.get("compact_candles_15") or [])[-10:],
            },
        },
        "btc_context": btc_context_payload,
    }

    system_prompt = (
        "Anda adalah risk manager Crypto Futures yang objektif. "
        "Tugas Anda mengevaluasi apakah sebuah setup trading aktif masih VALID, mulai WASPADA (WARNING), "
        "atau sudah INVALIDATED berdasarkan `invalidation_reason` asli, kondisi market pair terbaru, "
        "dan konteks pembalikan arah BTC (`btc_context`) bila tersedia. "
        "Kembalikan HANYA JSON valid sesuai schema."
    )
    user_prompt = (
        "Evaluasi validitas setup berikut berdasarkan `invalidation_reason`, data market terbaru, dan `btc_context`.\n"
        "- VALID: kondisi invalidasi belum terpicu dan struktur pair maupun BTC masih mendukung setup.\n"
        "- WARNING: struktur mulai melemah / harga mendekati area invalidasi / momentum berbalik sebagian / "
        "`btc_context.reversal_signal.direction` berbalik kuat melawan arah setup (UP melawan SHORT, atau DOWN melawan LONG).\n"
        "- INVALIDATED: kondisi `invalidation_reason` sudah terpenuhi atau struktur utama sudah patah.\n"
        "Jawab ringkas dalam Bahasa Indonesia (maks 2 kalimat untuk summary).\n"
        'Kembalikan HANYA JSON valid tanpa teks tambahan:\n'
        '{"status":"VALID|WARNING|INVALIDATED","summary":"<penjelasan singkat>","suggested_action":"HOLD|TUNGGU_ENTRY|PERTIMBANGKAN_EXIT|BATALKAN_SETUP"}\n\n'
        f"DATA:\n{json.dumps(context_payload, ensure_ascii=False)}"
    )

    eff_max_tokens = min(8192, max(1500, int(rt_cfg.get("llm_max_tokens") or 1500)))
    inv_messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    async def _call_inv_llm(
        client: httpx.AsyncClient,
        msgs: list[dict[str, str]],
        req_max_tokens: int,
        force_plain: bool = False,
    ) -> dict[str, Any]:
        endpoint_url, headers, payload_plain, eff_fmt = _build_llm_request(
            provider=provider,
            base_url=base_url,
            api_key=api_key,
            model_id=model_id,
            messages=msgs,
            max_tokens=req_max_tokens,
            temperature=0.1,
            api_format=api_format,
            response_format=None,
        )
        if force_plain or eff_fmt == "anthropic_messages":
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_plain)
        else:
            _, _, payload_schema, _ = _build_llm_request(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                model_id=model_id,
                messages=msgs,
                max_tokens=req_max_tokens,
                temperature=0.1,
                api_format=api_format,
                response_format=_build_ai_invalidation_schema(),
            )
            resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_schema)
            if resp.status_code in (400, 422):
                _, _, payload_fallback, _ = _build_llm_request(
                    provider=provider,
                    base_url=base_url,
                    api_key=api_key,
                    model_id=model_id,
                    messages=msgs,
                    max_tokens=req_max_tokens,
                    temperature=0.1,
                    api_format=api_format,
                    response_format={"type": "json_object"},
                )
                resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_fallback)
                if resp.status_code in (400, 422):
                    resp = await _post_llm_with_temp_fallback(client, endpoint_url, headers, payload_plain)
        resp.raise_for_status()
        return resp.json()

    def _try_parse_inv_json(raw_text: str) -> dict[str, Any] | None:
        cleaned = _extract_json_content(raw_text or "")
        if not cleaned:
            return None
        try:
            obj = json.loads(cleaned)
            return obj if isinstance(obj, dict) else None
        except ValueError:
            # Fallback: extract first JSON object if wrapped in prose
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start != -1 and end > start:
                try:
                    obj = json.loads(cleaned[start : end + 1])
                    return obj if isinstance(obj, dict) else None
                except ValueError:
                    return None
            return None

    async with httpx.AsyncClient(timeout=httpx.Timeout(rt_cfg["llm_timeout_seconds"])) as client:
        raw_resp = await _call_inv_llm(client, inv_messages, eff_max_tokens)
        content, reasoning, finish_reason = _extract_choice_fields(raw_resp)
        parsed = _try_parse_inv_json(content) or _try_parse_inv_json(reasoning)

        if parsed is None:
            retry_max = min(8192, max(eff_max_tokens * 2, 4096))
            log.warning(
                "AI invalidation check for %s (%s) returned empty/invalid JSON (finish_reason=%s); "
                "retrying once with max_tokens=%s",
                setup.symbol,
                model_id,
                finish_reason or "unknown",
                retry_max,
            )
            retry_messages = [
                inv_messages[0],
                {
                    "role": "user",
                    "content": (
                        f"{inv_messages[1]['content']}\n\n"
                        'PENTING: Berpikir singkat saja dan langsung tulis JSON valid '
                        '{"status":"VALID|WARNING|INVALIDATED","summary":"...","suggested_action":"..."} '
                        "tanpa teks pembuka/penutup."
                    ),
                },
            ]
            raw_resp = await _call_inv_llm(client, retry_messages, retry_max, force_plain=True)
            content, reasoning, finish_reason = _extract_choice_fields(raw_resp)
            parsed = _try_parse_inv_json(content) or _try_parse_inv_json(reasoning)

    if parsed is None:
        reason_hint = f" (finish_reason={finish_reason})" if finish_reason else ""
        raise RuntimeError(
            f"Model '{model_id}' mengembalikan respons kosong/bukan JSON saat cek validitas{reason_hint}."
        )

    status = str(parsed.get("status") or "VALID").strip().upper()
    if status not in {"VALID", "WARNING", "INVALIDATED"}:
        status = "WARNING"
    summary_text = str(parsed.get("summary") or "").strip() or "Evaluasi AI selesai."
    suggested_action = str(parsed.get("suggested_action") or "").strip().upper()

    action_labels = {
        "HOLD": "Saran: Pertahankan posisi sesuai rencana.",
        "TUNGGU_ENTRY": "Saran: Tetap tunggu harga menyentuh area entry.",
        "PERTIMBANGKAN_EXIT": "Saran: Pertimbangkan cut loss / kurangi risiko lebih awal.",
        "BATALKAN_SETUP": "Saran: Batalkan / skip order entry setup ini.",
    }
    action_note = action_labels.get(suggested_action, "")
    detail_text = f"{summary_text} {action_note}".strip()

    now = utcnow()
    setup.invalidation_status = status
    setup.invalidation_detail = detail_text
    setup.invalidation_source = "AI"
    setup.invalidation_checked_at = now
    db.commit()
    db.refresh(setup)

    return {
        "setup_id": setup.id,
        "symbol": setup.symbol,
        "invalidation_status": setup.invalidation_status,
        "invalidation_detail": setup.invalidation_detail,
        "invalidation_source": setup.invalidation_source,
        "invalidation_checked_at": setup.invalidation_checked_at.isoformat() if setup.invalidation_checked_at else None,
        "suggested_action": suggested_action or None,
        "live_price": live_price,
        "llm_provider": provider,
        "llm_model": model_id,
    }
