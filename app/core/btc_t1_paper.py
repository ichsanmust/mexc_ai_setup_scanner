"""BTC Desk — paper forward T1 "Breakout R:R Tinggi" (docs/btc_desk_plan.md §7.8).

Dua varian dicatat bersamaan dari data yang sama: T1 (tanpa filter) dan T1A (+ ADX14 4h ≥ 20). Paritas dengan
backtest dijamin dengan desain: setiap siklus memutar ulang `btc_breakout.run_breakout` (fungsi backtest yang sama)
dari tanggal mulai paper yang dikunci, di atas candle 5m/4h dan riwayat funding MEXC, lalu hasilnya di-upsert ke
`btc_playbook_candidates` (source PAPER). Trade yang sudah CLOSED tidak pernah ditimpa; bila hasil ulang berbeda,
dicatat sebagai masalah paritas.

Tanpa order, tanpa AI, tanpa Telegram. Tidak menyentuh tabel paper/automation alt maupun LIVE.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import AppSetting, BtcPlaybookCandidate, utcnow
from ..scanner.mexc_public import MexcPublicClient
from . import btc_breakout as bb
from . import btc_playbooks as bp
from .market_mover import BTC_SYMBOL

log = logging.getLogger(__name__)

SOURCE = "PAPER"
VARIANTS: dict[str, dict[str, Any]] = {"T1": {"filter": None}, "T1A": {"filter": "adx"}}
LABELS = {"T1": "T1 tanpa filter", "T1A": "T1 + ADX ≥ 20"}
# Ekspektasi dari backtest (Binance 2020-08 → 2025-11 + MEXC 2026, §7.7) sebagai pembanding di UI.
EXPECTED = {
    "T1": {"avg_r": 0.165, "pf": 1.24, "win_rate": 32.2, "trades_per_month": 4.6, "max_dd_r": -17.1},
    "T1A": {"avg_r": 0.221, "pf": 1.34, "win_rate": 35.0, "trades_per_month": 3.9, "max_dd_r": -15.3},
}
# Kriteria evaluasi (ditetapkan sebelum data terkumpul).
EVAL_MIN_TRADES = 30
EVAL_MIN_PF = 1.1

KEY_ENABLED = "btc_t1_paper_enabled"
KEY_START = "btc_t1_paper_start_ts"
KEY_CAPITAL = "btc_t1_paper_capital"
KEY_RISK = "btc_t1_paper_risk_pct"
KEY_STATUS = "btc_t1_paper_status"
DEFAULT_CAPITAL = 1000.0
DEFAULT_RISK_PCT = 1.0

STEP = {"Min5": 300, "Hour4": 14400}
WARMUP_4H = 300  # candle 4h sebelum mulai: kanal 55 + ATR14 + pemanasan ADX Wilder
FAR_FUTURE = 4_102_444_800  # 2100-01-01: entry boleh sampai data terakhir

_CACHE: dict[str, Any] = {"start_ts": None, "Min5": {}, "Hour4": {}, "funding": {}}


def variant_params(variant: str) -> dict[str, Any]:
    return {**bb.DEFAULT_PARAMS, **(bb.LOCKED_PARAMS or {}), **VARIANTS[variant]}


def param_version(variant: str) -> str:
    return bp.param_version(variant_params(variant))


# ---------------------------------------------------------------------------
# Setting
# ---------------------------------------------------------------------------


def _get(db: Session, key: str) -> Optional[str]:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    return row.value if row else None


def _set(db: Session, key: str, value: str, description: str) -> None:
    row = db.query(AppSetting).filter(AppSetting.key == key).first()
    if row:
        row.value = value
    else:
        db.add(AppSetting(key=key, value=value, description=description))


def paper_settings(db: Session) -> dict[str, Any]:
    def num(key: str, default: float) -> float:
        try:
            v = float(_get(db, key) or default)
            return v if v > 0 else default
        except (TypeError, ValueError):
            return default

    raw_start = _get(db, KEY_START)
    return {
        "enabled": (_get(db, KEY_ENABLED) or "true").strip().lower() not in ("0", "false", "no", "off"),
        "start_ts": int(raw_start) if raw_start and raw_start.strip().isdigit() else None,
        "capital": num(KEY_CAPITAL, DEFAULT_CAPITAL),
        "risk_pct": num(KEY_RISK, DEFAULT_RISK_PCT),
    }


def set_enabled(db: Session, enabled: bool) -> None:
    _set(db, KEY_ENABLED, "true" if enabled else "false", "BTC Desk: paper forward T1/T1A (tanpa order, tanpa AI)")
    db.commit()


def ensure_start(db: Session, now_ts: int) -> int:
    """Kunci tanggal mulai paper sekali (dibulatkan ke close 5m)."""
    st = paper_settings(db)["start_ts"]
    if st:
        return st
    st = now_ts - now_ts % STEP["Min5"]
    _set(db, KEY_START, str(st), "BTC Desk: awal paper forward T1 (epoch detik UTC, dikunci saat pertama jalan)")
    db.commit()
    return st


# ---------------------------------------------------------------------------
# Data MEXC (cache memori, diambil bertahap)
# ---------------------------------------------------------------------------


async def _fetch_range(mexc: MexcPublicClient, iv: str, start: int, end: int) -> list[dict[str, Any]]:
    step = STEP[iv]
    out: list[dict[str, Any]] = []
    s = start
    while s < end:
        e = min(end, s + step * 1900)
        out += list(await mexc.get_kline(BTC_SYMBOL, interval=iv, limit=2000, start_ts=s, end_ts=e) or [])
        s = e
    return out


async def _fetch_funding(mexc: MexcPublicClient, since: int) -> dict[int, float]:
    out: dict[int, float] = {}
    for page in range(1, 60):
        data = await mexc._get_json(
            "/api/v1/contract/funding_rate/history",
            params={"symbol": BTC_SYMBOL, "page_num": page, "page_size": 100},
        )
        items = (data or {}).get("resultList") if isinstance(data, dict) else None
        if not items:
            break
        for it in items:
            out[int(it["settleTime"]) // 1000] = float(it["fundingRate"])
        if min(int(it["settleTime"]) // 1000 for it in items) < since:
            break
    return out


async def refresh_data(rt_cfg: dict[str, Any], start_ts: int, now_ts: int) -> dict[str, Any]:
    """Isi/ perbarui cache candle 5m & 4h (hanya yang sudah tertutup) dan funding sejak mulai paper."""
    if _CACHE["start_ts"] != start_ts:
        _CACHE.update({"start_ts": start_ts, "Min5": {}, "Hour4": {}, "funding": {}})
    async with MexcPublicClient(
        base_url=rt_cfg["mexc_base_url"],
        proxy_url=rt_cfg.get("mexc_proxy_url") or "",
        max_concurrency=rt_cfg.get("mexc_max_concurrency") or 3,
    ) as mexc:
        for iv, first in (("Min5", start_ts - STEP["Min5"] * 12), ("Hour4", start_ts - STEP["Hour4"] * WARMUP_4H)):
            cache: dict[int, dict[str, Any]] = _CACHE[iv]
            since = max(cache) - STEP[iv] * 3 if cache else first
            for c in await _fetch_range(mexc, iv, since, now_ts):
                t = int(c["time"])
                if t + STEP[iv] <= now_ts:
                    cache[t] = c
        fund_since = max(_CACHE["funding"]) - 1 if _CACHE["funding"] else start_ts - 86400
        _CACHE["funding"].update(await _fetch_funding(mexc, fund_since))
    return _CACHE


def _sorted(cache: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    return [cache[t] for t in sorted(cache)]


def _gaps(candles: list[dict[str, Any]], step: int) -> int:
    return sum(1 for a, b in zip(candles, candles[1:]) if int(b["time"]) - int(a["time"]) != step)


# ---------------------------------------------------------------------------
# Simulasi + jurnal (murni-DB, dipakai loop & test)
# ---------------------------------------------------------------------------


def _dt(ts: int) -> datetime:
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(tzinfo=None)


def _dedupe(variant: str, filled_ts: int, side: str) -> str:
    return f"{variant}:{filled_ts}:{side}"


def simulate(
    c5: list[dict[str, Any]],
    c4h: list[dict[str, Any]],
    funding: list[tuple[int, float]],
    start_ts: int,
) -> dict[str, dict[str, Any]]:
    """Jalankan kedua varian dengan fungsi backtest yang sama. Return {varian: {trades, state, adx}}."""
    out: dict[str, dict[str, Any]] = {}
    for variant in VARIANTS:
        state: dict[str, Any] = {}
        trades = bb.run_breakout(c5, c4h, start_ts, FAR_FUTURE, variant_params(variant), funding, state=state)
        out[variant] = {"trades": trades, "state": state}
    adx = bb.adx_series([float(c["high"]) for c in c4h], [float(c["low"]) for c in c4h], [float(c["close"]) for c in c4h])
    out["_adx"] = {"value": round(adx[-1], 2) if adx and adx[-1] is not None else None,
                   "min": float(bb.DEFAULT_PARAMS["adx_min"])}
    return out


def _apply_trade(row: BtcPlaybookCandidate, tr: dict[str, Any]) -> None:
    row.status = "CLOSED"
    row.outcome = tr["outcome"]
    row.exit_price = tr["exit_price"]
    row.exit_at = _dt(tr["exit_ts"])
    row.r_net = tr["r_net"]
    row.bars_held = int(round(tr["hours"] * 12))
    row.payload = {**(row.payload or {}), "trade": tr, "open": None}


def _new_row(variant: str, side: str, filled_ts: int, entry: float, sl: float, tp: float, sl_pct: float) -> BtcPlaybookCandidate:
    p = variant_params(variant)
    return BtcPlaybookCandidate(
        source=SOURCE,
        replay_run_id=None,
        sample=SOURCE,
        param_version=param_version(variant),
        playbook=variant,
        side=side,
        detected_at=_dt(filled_ts),
        regime=None,
        session_key=None,
        level_key="DONCHIAN55_4H",
        dedupe_key=_dedupe(variant, filled_ts, side),
        entry=entry,
        sl=sl,
        tp1=None,
        tp2=tp,
        sl_pct=sl_pct,
        rr_planned=p["tp_r"],
        status="OPEN",
        reason=f"Breakout kanal {p['channel']} candle 4h ({'ADX ≥ 20' if p.get('filter') == 'adx' else 'tanpa filter'}); "
               f"SL {p['sl_atr']} ATR, TP {p['tp_r']}R",
        payload={"filled_ts": filled_ts},
    )


def sync_journal(db: Session, sim: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Upsert hasil simulasi ke jurnal PAPER. CLOSED tidak ditimpa; selisih dicatat sebagai masalah paritas."""
    result: dict[str, Any] = {"new": [], "closed": [], "parity_issues": []}
    for variant in VARIANTS:
        res = sim[variant]
        rows = {r.dedupe_key: r for r in db.query(BtcPlaybookCandidate).filter(
            BtcPlaybookCandidate.source == SOURCE, BtcPlaybookCandidate.playbook == variant).all()}
        seen: set[str] = set()
        for tr in res["trades"]:
            key = _dedupe(variant, tr["filled_ts"], tr["side"])
            seen.add(key)
            row = rows.get(key)
            if row is None:
                row = _new_row(variant, tr["side"], tr["filled_ts"], tr["entry"], tr["sl"], tr["tp"], tr["sl_pct"])
                db.add(row)
                _apply_trade(row, tr)
                result["new"].append(key)
                result["closed"].append(key)
            elif row.status == "OPEN":
                _apply_trade(row, tr)
                result["closed"].append(key)
            elif row.status == "CLOSED":
                if row.outcome != tr["outcome"] or abs(float(row.r_net or 0) - tr["r_net"]) > 0.002:
                    result["parity_issues"].append({"key": key, "journal": [row.outcome, float(row.r_net or 0)],
                                                    "replay": [tr["outcome"], tr["r_net"]]})
        op = (res["state"] or {}).get("open")
        if op:
            key = _dedupe(variant, op["filled_ts"], op["side"])
            seen.add(key)
            row = rows.get(key)
            if row is None:
                row = _new_row(variant, op["side"], op["filled_ts"], op["entry"], op["sl"], op["tp"], op["sl_pct"])
                db.add(row)
                result["new"].append(key)
            if row.status == "OPEN":
                row.payload = {**(row.payload or {}), "open": op}
                row.mfe_r = max(float(row.mfe_r or 0), op["r_open"])
                row.mae_r = min(float(row.mae_r or 0), op["r_open"])
            elif row.status == "CLOSED":
                result["parity_issues"].append({"key": key, "journal": [row.outcome], "replay": ["OPEN"]})
        for key, row in rows.items():
            if key not in seen and row.status == "OPEN":
                row.status = "VOID"  # posisi terbuka di jurnal hilang dari hasil ulang → tandai, jangan hapus
                result["parity_issues"].append({"key": key, "journal": ["OPEN"], "replay": ["hilang"]})
    db.commit()
    return result


def _row_trade(r: BtcPlaybookCandidate) -> dict[str, Any]:
    payload = r.payload or {}
    tr = payload.get("trade") or {}
    op = payload.get("open") or {}
    filled_ts = int(payload.get("filled_ts") or 0)
    return {
        "id": r.id,
        "variant": r.playbook,
        "side": r.side,
        "status": r.status,
        "detected_ts": filled_ts,
        "filled_at": r.detected_at.isoformat() if r.detected_at else None,
        "entry": float(r.entry),
        "sl": float(r.sl),
        "tp": float(r.tp2) if r.tp2 is not None else None,
        "sl_pct": float(r.sl_pct) if r.sl_pct is not None else None,
        "outcome": r.outcome,
        "exit_price": float(r.exit_price) if r.exit_price is not None else None,
        "exit_at": r.exit_at.isoformat() if r.exit_at else None,
        "exit_ts": tr.get("exit_ts"),
        "r_net": float(r.r_net) if r.r_net is not None else None,
        "r_gross": tr.get("r_gross"),
        "fee_r": tr.get("fee_r"),
        "funding_r": tr.get("funding_r"),
        "hours": tr.get("hours"),
        "r_open": op.get("r_open"),
        "mark": op.get("mark"),
        "expires_ts": op.get("expires_ts"),
    }


def equity_curve(trades: list[dict[str, Any]], capital: float, risk_pct: float) -> list[dict[str, Any]]:
    """Modal virtual majemuk: tiap trade mengubah equity sebesar risk% x R bersih."""
    eq = capital
    pts = []
    for tr in sorted(trades, key=lambda t: t.get("exit_ts") or t["detected_ts"]):
        eq *= 1.0 + risk_pct / 100.0 * float(tr["r_net"])
        pts.append({"ts": tr.get("exit_ts") or tr["detected_ts"], "equity": round(eq, 2)})
    return pts


def paper_summary(db: Session) -> dict[str, Any]:
    cfg = paper_settings(db)
    status_raw = _get(db, KEY_STATUS)
    try:
        status = json.loads(status_raw) if status_raw else {}
    except ValueError:
        status = {}
    now_ts = int(datetime.now(timezone.utc).timestamp())
    days = (now_ts - cfg["start_ts"]) / 86400.0 if cfg["start_ts"] else None
    rows = db.query(BtcPlaybookCandidate).filter(BtcPlaybookCandidate.source == SOURCE).all()
    variants: dict[str, Any] = {}
    for variant in VARIANTS:
        items = [_row_trade(r) for r in rows if r.playbook == variant]
        closed = [t for t in items if t["status"] == "CLOSED"]
        stats = bp.summarize(closed, days)
        curve = equity_curve(closed, cfg["capital"], cfg["risk_pct"])
        stats["trades_per_month"] = round(len(closed) / days * 30.4, 2) if days and days >= 1 else None
        evaluable = len(closed) >= EVAL_MIN_TRADES
        variants[variant] = {
            "label": LABELS[variant],
            "param_version": param_version(variant),
            "params": variant_params(variant),
            "stats": stats,
            "expected": EXPECTED[variant],
            "equity": curve[-1]["equity"] if curve else cfg["capital"],
            "equity_curve": curve,
            "open": next((t for t in items if t["status"] == "OPEN"), None),
            "armed": (status.get("variants") or {}).get(variant, {}).get("armed"),
            "evaluation": {
                "min_trades": EVAL_MIN_TRADES,
                "min_pf": EVAL_MIN_PF,
                "ready": evaluable,
                "passed": bool(evaluable and (stats["pf"] or 0) >= EVAL_MIN_PF and (stats["avg_r"] or 0) > 0),
            },
        }
    return {
        "enabled": cfg["enabled"],
        "start_ts": cfg["start_ts"],
        "days": round(days, 1) if days else None,
        "capital": cfg["capital"],
        "risk_pct": cfg["risk_pct"],
        "variants": variants,
        "status": status,
    }


def list_trades(db: Session, variant: Optional[str] = None, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    q = db.query(BtcPlaybookCandidate).filter(BtcPlaybookCandidate.source == SOURCE)
    if variant:
        q = q.filter(BtcPlaybookCandidate.playbook == variant)
    total = q.count()
    rows = q.order_by(BtcPlaybookCandidate.detected_at.desc(), BtcPlaybookCandidate.id.desc()).offset(offset).limit(limit).all()
    return {"total": total, "items": [_row_trade(r) for r in rows]}


async def run_paper_cycle(db: Session, rt_cfg: dict[str, Any], now: Optional[datetime] = None) -> dict[str, Any]:
    """Satu siklus paper: perbarui data, putar ulang kedua varian sejak awal paper, sinkronkan jurnal."""
    now = now or utcnow()
    now_ts = int(now.replace(tzinfo=timezone.utc).timestamp()) if now.tzinfo is None else int(now.timestamp())
    start_ts = ensure_start(db, now_ts)
    cache = await refresh_data(rt_cfg, start_ts, now_ts)
    c5 = _sorted(cache["Min5"])
    c4h = _sorted(cache["Hour4"])
    funding = sorted(cache["funding"].items())
    sim = simulate(c5, c4h, funding, start_ts)
    res = sync_journal(db, sim)
    status = {
        "updated_at": now_ts,
        "last_bar_ts": int(c5[-1]["time"]) if c5 else None,
        "bars_5m": len(c5),
        "gaps_5m": _gaps([c for c in c5 if int(c["time"]) >= start_ts], STEP["Min5"]),
        "gaps_4h": _gaps(c4h, STEP["Hour4"]),
        "adx": sim["_adx"],
        "funding_events": len(funding),
        "parity_issues": res["parity_issues"][-20:],
        "variants": {v: {"armed": sim[v]["state"].get("armed"), "open": sim[v]["state"].get("open")} for v in VARIANTS},
    }
    _set(db, KEY_STATUS, json.dumps(status), "BTC Desk: status siklus paper T1 terakhir (otomatis)")
    db.commit()
    if res["parity_issues"]:
        log.warning("BTC T1 paper: %d masalah paritas: %s", len(res["parity_issues"]), res["parity_issues"][:3])
    return {**res, "status": status}


__all__ = [
    "EXPECTED",
    "LABELS",
    "VARIANTS",
    "equity_curve",
    "list_trades",
    "paper_settings",
    "paper_summary",
    "run_paper_cycle",
    "set_enabled",
    "simulate",
    "sync_journal",
]
