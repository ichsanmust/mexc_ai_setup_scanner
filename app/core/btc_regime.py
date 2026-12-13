"""BTC Desk — Regime Engine (tahap B1, read-only, 0 token AI).

Satu sumber kondisi BTC_USDT: regime, bias, volatilitas (persentil 30 hari), sesi, level kunci
(PDH/PDL, open harian & mingguan, VWAP harian, high/low sesi), funding dan open interest.
Dihitung deterministik setiap candle 15m ditutup dan disimpan ke tabel `btc_regime_snapshots`.

Juga berisi Gerbang Regime BTC (`regime_gate`) untuk scanner alt. Di B1 gerbang ini berjalan dalam
mode bayangan (dicatat ke `btc_gate_shadow_logs`) dan hanya menggantikan filter F4/F6 bila setting
`btc_filter_source` = REGIME. Desain: docs/btc_desk_plan.md.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Any, Optional

from sqlalchemy.orm import Session

from ..models import BtcGateShadowLog, BtcRegimeSnapshot, utcnow
from ..scanner.features import INTERVAL_SECONDS_MAP, filter_closed_candles
from ..scanner.mexc_public import MexcPublicClient
from .market_mover import BTC_SYMBOL, analyze_btc_market_mover

log = logging.getLogger(__name__)

REGIMES = ("TREND_UP", "TREND_DOWN", "RANGE", "SQUEEZE", "SHOCK", "SEPI", "MIXED", "UNKNOWN")
BTC_FILTER_SOURCES = {"LEGACY", "REGIME"}

# Kline yang diambil per siklus. Min60 750 candle = ±31 hari untuk persentil volatilitas.
REGIME_INTERVALS: list[tuple[str, int]] = [
    ("Min5", 250),
    ("Min15", 250),
    ("Min30", 250),
    ("Min60", 750),
    ("Hour4", 220),
    ("Day1", 120),
]

SQUEEZE_COMPRESSION_MAX = 0.48  # sama dengan ambang "kompresi range" Market Mover
SEPI_VOL_PERCENTILE_MAX = 20.0  # ATR% 1h di bawah persentil 20 dari 30 hari = market sepi
LEVEL_PROXIMITY_PCT = 0.25  # harga BTC dianggap "menempel" level kunci bila jaraknya <= 0.25%
REGIME_FRESH_MAX_MINUTES = 40  # snapshot lebih tua dari ini dianggap basi (gerbang kembali ke filter lama)

# Sesi pasar (UTC). NY dimulai 13:30 UTC = pembukaan NYSE musim dingin (21:30 WIB).
SESSIONS: list[tuple[str, str, int, int]] = [
    ("ASIA", "Asia", 0, 7 * 60),
    ("LONDON", "London", 7 * 60, 13 * 60 + 30),
    ("NY", "New York", 13 * 60 + 30, 21 * 60),
    ("LATE", "Akhir US", 21 * 60, 24 * 60),
]

REGIME_LABELS: dict[str, str] = {
    "TREND_UP": "Tren naik",
    "TREND_DOWN": "Tren turun",
    "RANGE": "Range / sideways",
    "SQUEEZE": "Squeeze (range menyempit)",
    "SHOCK": "Shock / sangat volatil",
    "SEPI": "Market sepi",
    "MIXED": "Transisi / mixed",
    "UNKNOWN": "Data belum cukup",
}


# ---------------------------------------------------------------------------
# Sesi & waktu
# ---------------------------------------------------------------------------


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def session_for(dt: datetime) -> dict[str, Any]:
    """Return sesi pasar untuk waktu UTC `dt` beserta batas awal/akhirnya (UTC, aware)."""
    dt = _as_utc(dt)
    minute = dt.hour * 60 + dt.minute
    day_start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    for idx, (key, label, start_m, end_m) in enumerate(SESSIONS):
        if start_m <= minute < end_m:
            return {
                "key": key,
                "label": label,
                "index": idx,
                "start": day_start + timedelta(minutes=start_m),
                "end": day_start + timedelta(minutes=end_m),
                "weekend": dt.weekday() >= 5,
            }
    raise AssertionError("SESSIONS harus menutup 24 jam")  # pragma: no cover


def previous_session_window(dt: datetime) -> tuple[str, datetime, datetime]:
    """Sesi tepat sebelum sesi yang sedang berjalan: (label, start, end) dalam UTC aware."""
    cur = session_for(dt)
    if cur["index"] > 0:
        key, label, start_m, end_m = SESSIONS[cur["index"] - 1]
        day_start = cur["start"].replace(hour=0, minute=0)
        return label, day_start + timedelta(minutes=start_m), day_start + timedelta(minutes=end_m)
    key, label, start_m, end_m = SESSIONS[-1]
    prev_day = cur["start"] - timedelta(days=1)
    return label, prev_day + timedelta(minutes=start_m), prev_day + timedelta(minutes=end_m)


# ---------------------------------------------------------------------------
# Volatilitas
# ---------------------------------------------------------------------------


def atr_pct_series(candles: list[dict[str, Any]], period: int = 14) -> list[float]:
    """Rolling ATR (rata-rata True Range sederhana) dalam % dari close, satu nilai per candle setelah warm-up."""
    if len(candles) <= period:
        return []
    trs: list[float] = []
    prev_close: Optional[float] = None
    for c in candles:
        high, low, close = float(c["high"]), float(c["low"]), float(c["close"])
        tr = high - low if prev_close is None else max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
        prev_close = close
    out: list[float] = []
    window_sum = sum(trs[1 : period + 1])
    for i in range(period, len(candles)):
        if i > period:
            window_sum += trs[i] - trs[i - period]
        close = float(candles[i]["close"])
        if close > 0:
            out.append(window_sum / period / close * 100.0)
    return out


def percentile_rank(values: list[float], current: float) -> Optional[float]:
    """Persentase nilai dalam `values` yang <= `current` (0-100)."""
    if not values:
        return None
    below = sum(1 for v in values if v <= current)
    return round(below / len(values) * 100.0, 1)


# ---------------------------------------------------------------------------
# Level kunci
# ---------------------------------------------------------------------------


def _window(candles: list[dict[str, Any]], start: datetime, end: datetime) -> list[dict[str, Any]]:
    s, e = int(start.timestamp()), int(end.timestamp())
    return [c for c in candles if s <= int(c["time"]) < e]


def _hl(candles: list[dict[str, Any]]) -> tuple[Optional[float], Optional[float]]:
    if not candles:
        return None, None
    return max(float(c["high"]) for c in candles), min(float(c["low"]) for c in candles)


def compute_key_levels(
    candles_15m: list[dict[str, Any]],
    candles_1h: list[dict[str, Any]],
    now: datetime,
    price: float,
) -> dict[str, Any]:
    """Level kunci BTC dari candle 15m dan 1h (semua batas memakai UTC)."""
    now = _as_utc(now)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = day_start - timedelta(days=now.weekday())

    levels: list[dict[str, Any]] = []

    def add(key: str, label: str, value: Optional[float]) -> None:
        if value is not None and value > 0 and math.isfinite(value):
            levels.append({"key": key, "label": label, "price": round(float(value), 2)})

    pdh, pdl = _hl(_window(candles_1h, day_start - timedelta(days=1), day_start))
    add("PDH", "High kemarin (PDH)", pdh)
    add("PDL", "Low kemarin (PDL)", pdl)

    today_1h = _window(candles_1h, day_start, now + timedelta(hours=1))
    add("DAY_OPEN", "Open harian", float(today_1h[0]["open"]) if today_1h else None)

    week_1h = _window(candles_1h, week_start, now + timedelta(hours=1))
    add("WEEK_OPEN", "Open mingguan", float(week_1h[0]["open"]) if week_1h else None)

    today_15m = _window(candles_15m, day_start, now + timedelta(minutes=15))
    vol_sum = sum(float(c.get("volume") or 0.0) for c in today_15m)
    if today_15m and vol_sum > 0:
        vwap = sum((float(c["high"]) + float(c["low"]) + float(c["close"])) / 3.0 * float(c.get("volume") or 0.0) for c in today_15m) / vol_sum
        add("VWAP", "VWAP harian", vwap)

    cur = session_for(now)
    sh, sl = _hl(_window(candles_15m, cur["start"], now + timedelta(minutes=15)))
    add("SESSION_HIGH", f"High sesi {cur['label']}", sh)
    add("SESSION_LOW", f"Low sesi {cur['label']}", sl)

    prev_label, prev_start, prev_end = previous_session_window(now)
    ph, pl = _hl(_window(candles_15m, prev_start, prev_end))
    add("PREV_SESSION_HIGH", f"High sesi {prev_label}", ph)
    add("PREV_SESSION_LOW", f"Low sesi {prev_label}", pl)

    for lv in levels:
        lv["dist_pct"] = round((lv["price"] - price) / price * 100.0, 3) if price > 0 else None
    levels.sort(key=lambda lv: lv["price"], reverse=True)

    above = [lv for lv in levels if lv["price"] > price]
    below = [lv for lv in levels if lv["price"] <= price]
    return {
        "levels": levels,
        "nearest_above": min(above, key=lambda lv: lv["price"]) if above else None,
        "nearest_below": max(below, key=lambda lv: lv["price"]) if below else None,
    }


# ---------------------------------------------------------------------------
# Regime
# ---------------------------------------------------------------------------


def classify_regime(
    mover: dict[str, Any],
    vol_percentile: Optional[float],
    shock: Optional[dict[str, Any]] = None,
) -> tuple[str, list[str]]:
    """Map hasil Market Mover + persentil volatilitas + alert BTC Radar ke regime BTC Desk."""
    base = str(mover.get("overall_regime") or "UNKNOWN").upper()
    intraday_ltf = ((mover.get("styles") or {}).get("INTRADAY") or {}).get("ltf") or {}
    comp = intraday_ltf.get("compression_ratio")
    comp = float(comp) if comp is not None else None
    reasons: list[str] = []

    if isinstance(shock, dict) and shock.get("direction") in ("UP", "DOWN"):
        reasons.append(f"BTC Radar: balik arah {shock['direction']} ({shock.get('move_pct', 0):+.2f}%)")
        return "SHOCK", reasons
    if base == "HIGH_VOLATILITY":
        reasons.append("volatilitas EXTREME di timeframe intraday")
        return "SHOCK", reasons
    if base == "TRENDING_UP":
        reasons.append("Market Mover intraday TRENDING_UP")
        return "TREND_UP", reasons
    if base == "TRENDING_DOWN":
        reasons.append("Market Mover intraday TRENDING_DOWN")
        return "TREND_DOWN", reasons
    if base in ("RANGING", "MIXED"):
        if comp is not None and comp <= SQUEEZE_COMPRESSION_MAX:
            reasons.append(f"{base}, kompresi 15m {comp:.2f} <= {SQUEEZE_COMPRESSION_MAX}")
            return "SQUEEZE", reasons
        if vol_percentile is not None and vol_percentile <= SEPI_VOL_PERCENTILE_MAX:
            reasons.append(f"{base}, volatilitas 1h persentil {vol_percentile:.0f} <= {SEPI_VOL_PERCENTILE_MAX:.0f}")
            return "SEPI", reasons
        reasons.append(f"Market Mover intraday {base}")
        return ("RANGE" if base == "RANGING" else "MIXED"), reasons
    return "UNKNOWN", ["data candle BTC belum cukup"]


def oi_change_pct(current: Optional[float], past: Optional[float]) -> Optional[float]:
    if current is None or past is None or current <= 0 or past <= 0:
        return None
    return round((current - past) / past * 100.0, 2)


def build_regime_snapshot(
    candles_by_iv: dict[str, list[dict[str, Any]]],
    ticker: Optional[dict[str, Any]] = None,
    *,
    now: Optional[datetime] = None,
    shock: Optional[dict[str, Any]] = None,
    oi_1h_ago: Optional[float] = None,
    oi_4h_ago: Optional[float] = None,
) -> dict[str, Any]:
    """Bangun snapshot regime BTC lengkap (murni, tanpa I/O)."""
    now = _as_utc(now or datetime.now(timezone.utc))
    now_ts = int(now.timestamp())
    mover = analyze_btc_market_mover(candles_by_iv, ticker=ticker, now_ts=now_ts)

    c1h_closed, _ = filter_closed_candles(candles_by_iv.get("Min60") or [], "Min60", now_ts=now_ts)
    atr_hist = atr_pct_series(c1h_closed)
    atr_now = atr_hist[-1] if atr_hist else None
    vol_pct = percentile_rank(atr_hist, atr_now) if atr_now is not None else None

    regime, reasons = classify_regime(mover, vol_pct, shock)

    t = ticker or {}
    price = float(mover.get("last_price") or 0.0)
    levels = compute_key_levels(candles_by_iv.get("Min15") or [], candles_by_iv.get("Min60") or [], now, price)
    sess = session_for(now)
    open_interest = float(t.get("holdVol") or 0.0) or None

    swing = (mover.get("styles") or {}).get("SWING") or {}
    return {
        "symbol": BTC_SYMBOL,
        "computed_at": now.replace(tzinfo=None).isoformat(),
        "price": round(price, 2),
        "change_24h_pct": mover.get("change_24h_pct"),
        "regime": regime,
        "regime_label": REGIME_LABELS.get(regime, regime),
        "regime_reasons": reasons,
        "bias": mover.get("overall_bias") or "NEUTRAL",
        "htf_bias": swing.get("bias") or "NEUTRAL",
        "base_regime": mover.get("overall_regime"),
        "volatility_state": mover.get("volatility_state"),
        "atr_1h_pct": round(atr_now, 3) if atr_now is not None else None,
        "vol_percentile": vol_pct,
        "session": {"key": sess["key"], "label": sess["label"], "weekend": sess["weekend"]},
        "funding_rate_pct": mover.get("funding_rate_pct"),
        "funding_extreme": bool(mover.get("funding_extreme")),
        "open_interest": open_interest,
        "oi_chg_1h_pct": oi_change_pct(open_interest, oi_1h_ago),
        "oi_chg_4h_pct": oi_change_pct(open_interest, oi_4h_ago),
        "shock": (
            {k: shock.get(k) for k in ("direction", "move_pct", "reason", "detected_at")}
            if isinstance(shock, dict) and shock.get("direction")
            else None
        ),
        **levels,
        "styles": {
            k: {kk: v.get(kk) for kk in ("label", "regime", "bias", "volatility_state", "summary")}
            for k, v in (mover.get("styles") or {}).items()
        },
    }


# ---------------------------------------------------------------------------
# Gerbang Regime BTC untuk scanner alt
# ---------------------------------------------------------------------------


def strategy_bucket(strategy: str) -> str:
    """TREND | BREAKOUT | SCALP | CONTRARIAN dari nama strategi."""
    name = (strategy or "").strip().upper()
    if "CONTRARIAN" in name:
        return "CONTRARIAN"
    if "MEAN_REVERSION" in name or "SCALP" in name:
        return "SCALP"
    if "BREAKOUT" in name:
        return "BREAKOUT"
    return "TREND"


def is_regime_fresh(snap: Optional[dict[str, Any]], now: Optional[datetime] = None) -> bool:
    if not isinstance(snap, dict) or not snap.get("computed_at") or snap.get("regime") in (None, "UNKNOWN"):
        return False
    try:
        computed = datetime.fromisoformat(str(snap["computed_at"]))
    except ValueError:
        return False
    ref = (now or utcnow()).replace(tzinfo=None)
    return (ref - computed.replace(tzinfo=None)) <= timedelta(minutes=REGIME_FRESH_MAX_MINUTES)


def regime_gate(
    strategy: str,
    decision: str,
    confidence: int,
    regime_snap: Optional[dict[str, Any]],
    *,
    mode: str = "SOFT",
    neutral_min_confidence: int = 85,
) -> tuple[bool, str]:
    """Putuskan apakah setup alt LONG/SHORT lolos berdasarkan regime BTC. Return (lolos, alasan)."""
    side = (decision or "").strip().upper()
    if side not in ("LONG", "SHORT"):
        return True, "bukan LONG/SHORT"
    if not isinstance(regime_snap, dict):
        return True, "snapshot regime BTC tidak ada"
    mode = (mode or "SOFT").strip().upper()
    regime = str(regime_snap.get("regime") or "UNKNOWN").upper()
    bias = str(regime_snap.get("bias") or "NEUTRAL").upper()
    bucket = strategy_bucket(strategy)
    tag = f"Gerbang Regime BTC ({mode}, {regime}, {bucket})"

    def neutral(why: str) -> tuple[bool, str]:
        if mode == "STRICT":
            return False, f"{tag}: {why}"
        if confidence >= neutral_min_confidence:
            return True, f"{tag}: {why}, lolos karena confidence {confidence} >= {neutral_min_confidence}"
        return False, f"{tag}: {why}, confidence {confidence} < {neutral_min_confidence}"

    trend_dir = {"TREND_UP": "LONG", "TREND_DOWN": "SHORT"}.get(regime)
    if mode == "OFF":
        # Setara F4: strategi scalp tetap dilarang melawan BTC yang sedang trending.
        if bucket == "SCALP" and trend_dir and side != trend_dir:
            return False, f"{tag}: scalp {side} melawan BTC {regime}"
        return True, f"{tag}: gerbang OFF"

    verdict: tuple[bool, str]
    if regime == "SHOCK":
        shock_dir = ((regime_snap.get("shock") or {}).get("direction") or "").upper()
        if (shock_dir == "UP" and side == "SHORT") or (shock_dir == "DOWN" and side == "LONG"):
            return False, f"{tag}: {side} melawan BTC yang baru berbalik {shock_dir}"
        verdict = neutral("BTC sangat volatil")
    elif trend_dir:
        if side == trend_dir:
            verdict = (True, f"{tag}: searah BTC")
        elif bucket == "CONTRARIAN":
            verdict = neutral(f"contrarian {side} melawan BTC {regime}")
        else:
            return False, f"{tag}: {side} melawan BTC {regime}"
    elif regime in ("RANGE", "SEPI"):
        verdict = (True, f"{tag}: cocok untuk BTC {regime}") if bucket in ("SCALP", "CONTRARIAN") else neutral(f"BTC {regime}, belum ada tren")
    elif regime == "SQUEEZE":
        verdict = (True, f"{tag}: BTC squeeze, peluang breakout") if bucket in ("BREAKOUT", "CONTRARIAN") else neutral("BTC squeeze, arah belum pecah")
    else:  # MIXED / UNKNOWN: pakai bias
        bias_dir = {"BULLISH": "LONG", "BEARISH": "SHORT"}.get(bias)
        if bias_dir == side:
            verdict = (True, f"{tag}: searah bias BTC {bias}")
        elif bias_dir:
            if bucket in ("TREND", "BREAKOUT"):
                return False, f"{tag}: {side} melawan bias BTC {bias}"
            verdict = neutral(f"{side} melawan bias BTC {bias}")
        else:
            verdict = (True, f"{tag}: bias netral") if bucket in ("SCALP", "CONTRARIAN") else neutral("bias BTC netral")

    if not verdict[0] or bucket not in ("TREND", "BREAKOUT"):
        return verdict

    # Level kunci: LONG tepat di bawah resistance / SHORT tepat di atas support rawan stop hunt.
    key = regime_snap.get("nearest_above") if side == "LONG" else regime_snap.get("nearest_below")
    if isinstance(key, dict) and key.get("dist_pct") is not None and abs(float(key["dist_pct"])) <= LEVEL_PROXIMITY_PCT:
        if key.get("key") in ("PDH", "PDL", "PREV_SESSION_HIGH", "PREV_SESSION_LOW", "WEEK_OPEN"):
            return neutral(f"BTC menempel {key.get('label')} ({float(key['dist_pct']):+.2f}%)")
    return verdict


def legacy_btc_gate_preview(
    strategy: str,
    decision: str,
    symbol: str,
    confidence: int,
    snap_btc: Optional[dict[str, Any]],
    *,
    mode: str,
    neutral_min_confidence: int,
) -> tuple[bool, str]:
    """Keputusan filter BTC lama (F4 + F6) tanpa menjalankan validator lengkap; untuk perbandingan bayangan."""
    from .validator import legacy_btc_f4_check, legacy_btc_f6_check  # hindari import melingkar

    ok, reason = legacy_btc_f4_check(strategy.strip().upper(), decision, snap_btc)
    if not ok:
        return ok, reason
    ok, reason = legacy_btc_f6_check(decision, symbol, confidence, snap_btc, mode, neutral_min_confidence)
    return ok, reason or "lolos filter BTC lama"


# ---------------------------------------------------------------------------
# Persistensi
# ---------------------------------------------------------------------------


def save_regime_snapshot(db: Session, snap: dict[str, Any]) -> BtcRegimeSnapshot:
    row = BtcRegimeSnapshot(
        computed_at=datetime.fromisoformat(snap["computed_at"]),
        price=snap.get("price"),
        regime=snap.get("regime") or "UNKNOWN",
        bias=snap.get("bias"),
        volatility_state=snap.get("volatility_state"),
        vol_percentile=snap.get("vol_percentile"),
        session_key=(snap.get("session") or {}).get("key"),
        funding_rate_pct=snap.get("funding_rate_pct"),
        open_interest=snap.get("open_interest"),
        payload=snap,
    )
    db.add(row)
    db.commit()
    return row


def load_latest_regime(db: Session) -> Optional[dict[str, Any]]:
    row = db.query(BtcRegimeSnapshot).order_by(BtcRegimeSnapshot.computed_at.desc(), BtcRegimeSnapshot.id.desc()).first()
    return dict(row.payload) if row is not None and isinstance(row.payload, dict) else None


def load_regime_history(db: Session, hours: int = 24) -> list[dict[str, Any]]:
    since = utcnow() - timedelta(hours=hours)
    rows = (
        db.query(BtcRegimeSnapshot)
        .filter(BtcRegimeSnapshot.computed_at >= since)
        .order_by(BtcRegimeSnapshot.computed_at.asc())
        .all()
    )
    return [
        {
            "computed_at": r.computed_at.isoformat(),
            "regime": r.regime,
            "bias": r.bias,
            "price": float(r.price) if r.price is not None else None,
            "vol_percentile": float(r.vol_percentile) if r.vol_percentile is not None else None,
        }
        for r in rows
    ]


def _oi_near(db: Session, target: datetime, tolerance_min: int = 20) -> Optional[float]:
    row = (
        db.query(BtcRegimeSnapshot)
        .filter(
            BtcRegimeSnapshot.computed_at >= target - timedelta(minutes=tolerance_min),
            BtcRegimeSnapshot.computed_at <= target + timedelta(minutes=tolerance_min),
            BtcRegimeSnapshot.open_interest.isnot(None),
        )
        .order_by(BtcRegimeSnapshot.computed_at.desc())
        .first()
    )
    return float(row.open_interest) if row is not None and row.open_interest is not None else None


def prune_regime_snapshots(db: Session, keep_days: int = 90) -> int:
    cutoff = utcnow() - timedelta(days=keep_days)
    n = db.query(BtcRegimeSnapshot).filter(BtcRegimeSnapshot.computed_at < cutoff).delete(synchronize_session=False)
    db.commit()
    return int(n or 0)


async def run_regime_cycle(
    db: Session,
    rt_cfg: dict[str, Any],
    shock: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Ambil data BTC dari MEXC publik, hitung snapshot regime, simpan ke DB."""
    async with MexcPublicClient(
        base_url=rt_cfg["mexc_base_url"],
        proxy_url=rt_cfg["mexc_proxy_url"],
        max_concurrency=rt_cfg["mexc_max_concurrency"],
    ) as mexc:
        results = await asyncio.gather(
            mexc.get_all_tickers(),
            *(mexc.get_kline(BTC_SYMBOL, interval=iv, limit=lim) for iv, lim in REGIME_INTERVALS),
        )
    tickers = results[0] if isinstance(results[0], dict) else {}
    candles_by_iv = {iv: c for (iv, _), c in zip(REGIME_INTERVALS, results[1:])}
    now = utcnow()
    snap = build_regime_snapshot(
        candles_by_iv,
        tickers.get(BTC_SYMBOL),
        now=now,
        shock=shock,
        oi_1h_ago=_oi_near(db, now - timedelta(hours=1)),
        oi_4h_ago=_oi_near(db, now - timedelta(hours=4)),
    )
    save_regime_snapshot(db, snap)
    return snap


def seconds_until_next_close(now: datetime, interval: str = "Min15", delay_seconds: int = 8) -> float:
    """Detik sampai candle `interval` berikutnya ditutup (+ jeda agar candle sudah final di MEXC)."""
    step = INTERVAL_SECONDS_MAP.get(interval, 900)
    ts = _as_utc(now).timestamp()
    next_close = (math.floor(ts / step) + 1) * step + delay_seconds
    return max(1.0, next_close - ts)


# ---------------------------------------------------------------------------
# Log bayangan gerbang
# ---------------------------------------------------------------------------


def record_gate_shadow(
    db: Session,
    *,
    scan_run_id: Optional[int],
    symbol: str,
    strategy: str,
    decision: str,
    confidence: int,
    snap_btc: Optional[dict[str, Any]],
    regime_snap: Optional[dict[str, Any]],
    rt_cfg: dict[str, Any],
    final_valid: bool,
    final_reason: str,
) -> Optional[BtcGateShadowLog]:
    """Catat keputusan filter BTC lama vs Gerbang Regime untuk satu setup alt LONG/SHORT (tidak commit)."""
    side = (decision or "").strip().upper()
    if side not in ("LONG", "SHORT") or (symbol or "").strip().upper() == BTC_SYMBOL:
        return None
    mode = str(rt_cfg.get("btc_alignment_mode") or "SOFT").upper()
    neutral_conf = int(rt_cfg.get("btc_alignment_neutral_min_confidence", 85))
    legacy_ok, legacy_reason = legacy_btc_gate_preview(
        strategy, side, symbol, confidence, snap_btc, mode=mode, neutral_min_confidence=neutral_conf
    )
    fresh = is_regime_fresh(regime_snap)
    if fresh:
        regime_ok, regime_reason = regime_gate(
            strategy, side, confidence, regime_snap, mode=mode, neutral_min_confidence=neutral_conf
        )
        regime_verdict = "PASS" if regime_ok else "REJECT"
    else:
        regime_verdict, regime_reason = "NO_DATA", "snapshot regime BTC kosong/basi"
    row = BtcGateShadowLog(
        scan_run_id=scan_run_id,
        symbol=symbol,
        strategy_used=strategy,
        decision=side,
        confidence=int(confidence or 0),
        legacy_verdict="PASS" if legacy_ok else "REJECT",
        legacy_reason=(legacy_reason or "")[:255],
        regime_verdict=regime_verdict,
        regime_reason=(regime_reason or "")[:255],
        regime=(regime_snap or {}).get("regime") if fresh else None,
        source_used=str(rt_cfg.get("btc_filter_source") or "LEGACY").upper(),
        final_valid=bool(final_valid),
        final_reason=(final_reason or "")[:255],
    )
    db.add(row)
    return row


def gate_shadow_summary(db: Session, hours: int = 24, limit: int = 50) -> dict[str, Any]:
    since = utcnow() - timedelta(hours=hours)
    rows = (
        db.query(BtcGateShadowLog)
        .filter(BtcGateShadowLog.created_at >= since)
        .order_by(BtcGateShadowLog.created_at.desc())
        .all()
    )
    compared = [r for r in rows if r.regime_verdict in ("PASS", "REJECT")]
    diffs = [r for r in compared if r.regime_verdict != r.legacy_verdict]

    def to_dict(r: BtcGateShadowLog) -> dict[str, Any]:
        return {
            "id": r.id,
            "created_at": r.created_at.isoformat(),
            "symbol": r.symbol,
            "strategy": r.strategy_used,
            "decision": r.decision,
            "confidence": r.confidence,
            "legacy_verdict": r.legacy_verdict,
            "legacy_reason": r.legacy_reason,
            "regime_verdict": r.regime_verdict,
            "regime_reason": r.regime_reason,
            "regime": r.regime,
            "source_used": r.source_used,
            "final_valid": r.final_valid,
        }

    return {
        "hours": hours,
        "total": len(rows),
        "compared": len(compared),
        "same": len(compared) - len(diffs),
        "different": len(diffs),
        "regime_stricter": sum(1 for r in diffs if r.regime_verdict == "REJECT"),
        "regime_looser": sum(1 for r in diffs if r.regime_verdict == "PASS"),
        "no_data": len(rows) - len(compared),
        "diffs": [to_dict(r) for r in diffs[:limit]],
        "recent": [to_dict(r) for r in rows[:limit]],
    }


__all__ = [
    "BTC_FILTER_SOURCES",
    "REGIMES",
    "build_regime_snapshot",
    "classify_regime",
    "compute_key_levels",
    "gate_shadow_summary",
    "is_regime_fresh",
    "load_latest_regime",
    "load_regime_history",
    "record_gate_shadow",
    "regime_gate",
    "run_regime_cycle",
    "session_for",
    "strategy_bucket",
]
