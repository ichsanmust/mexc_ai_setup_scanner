"""BTC Desk — Detektor Playbook (tahap B2, mode sinyal: tanpa AI, tanpa order).

Fungsi murni yang dipakai bersama oleh loop live (`btc_journal.run_playbook_cycle`) dan replay historis
(`scripts/replay_btc_playbooks.py`), sehingga kandidat live dan replay identik untuk candle yang sama.

Desain ulang B2 (2026-12-14): setiap kandidat adalah **order limit** (fee maker, tanpa slippage) yang berlaku
beberapa candle; terisi hanya bila candle 5m berikutnya MENEMBUS harga limit. SL minimal k x ATR 1h (SL struktur
yang lebih sempit dilebarkan ke batas itu).

- P1 Sweep & Reclaim        : sweep level kunci lalu reclaim (candle 15m); limit di level yang di-reclaim.
- P2 Trend Pullback         : regime TREND, pullback ke EMA20 1h / VWAP, candle pembalik 15m; limit di 50% badannya.
- P3 Squeeze Breakout & Retest : breakout box 15m bervolume; limit di tepi box (retest).

Pelacak (`advance_candidate`) memproses candle 5m: PENDING → (terisi) → TP / SL / trailing / batas waktu, atau
NO_FILL bila limit kedaluwarsa / target tersentuh sebelum terisi. Candle yang menyentuh SL dan target sekaligus →
SL dulu; di candle pengisian hanya SL yang diperiksa. Hasil dalam R bersih biaya. Desain: docs/btc_desk_plan.md §7.2–7.3.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Iterable, Optional

PLAYBOOKS: dict[str, str] = {
    "P1": "Sweep & Reclaim",
    "P2": "Trend Pullback",
    "P3": "Squeeze Breakout & Retest",
}

# Hasil evaluasi replay B2 (docs/btc_desk_plan.md §7.3). Hanya informasi untuk UI & B3; detektor live tetap
# mencatat semua playbook agar ada data forward. LOLOS | GAGAL | EVALUASI.
PLAYBOOK_STATUS: dict[str, dict[str, str]] = {
    "P1": {"status": "GAGAL", "note": "Diparkir: desain ulang tetap PF 0.72 di in-sample; tidak dijalankan di loop live."},
    "P2": {"status": "GAGAL", "note": "In-sample PF 1.57 (Januari 71% total R), out-of-sample Sep–Des PF 0.65 / −0.18R."},
    "P3": {"status": "GAGAL", "note": "In-sample PF 1.42 tapi paruh Mei–Agu PF 0.89."},
}

# Playbook yang dijalankan loop live. Semua dimatikan: P1–P3 gagal (P2 gagal OOS, validasi Binance 2020–2025 PF < 1).
# Penerusnya adalah paper forward T1 (app/core/btc_t1_paper.py).
LIVE_PLAYBOOKS: tuple[str, ...] = ()

STEP_5M = 300
STEP_15M = 900
STEP_1H = 3600

TREND_REGIMES = ("TREND_UP", "TREND_DOWN")
INACTIVE_REGIMES = ("SHOCK", "UNKNOWN", "", None)

DEFAULT_PARAMS: dict[str, dict[str, Any]] = {
    "common": {
        "sl_min_pct": 0.15,  # SL lebih dekat dari ini = noise
        "sl_max_pct": 2.0,  # SL lebih jauh dari ini = R tidak masuk akal untuk intraday
        # Biaya sama dengan default paper_broker. Entry limit & TP = maker tanpa slippage;
        # keluar SL / trailing / waktu = taker + slippage.
        "taker_fee_pct": 0.02,
        "maker_fee_pct": 0.0,
        "slippage_pct": 0.03,
    },
    "P1": {
        "regimes": ["RANGE", "SEPI", "MIXED", "TREND_UP", "TREND_DOWN"],
        "trigger_tf": "15m",  # "5m" atau "15m": candle pemicu sweep & reclaim
        "window_bars": 6,  # sweep harus terjadi dalam N candle pemicu terakhir
        "min_pen_atr": 0.05,  # tembusan minimal di luar level (x ATR 15m)
        "max_pen_atr": 1.0,  # tembusan lebih jauh = breakout, bukan sweep
        "vol_mult": 2.0,  # volume candle sweep/reclaim vs SMA20 volume candle pemicu
        "sl_buffer_atr": 0.5,
        "atr_floor_k": 1.0,  # SL minimal k x ATR 1h (0 = tanpa batas); P1 satu varian saja
        "limit_valid_bars_15m": 4,  # limit di level reclaim berlaku 1 jam
        "min_tp1_r": 1.0,
        "tp1_r_fixed": 1.0,  # None = TP1 di tengah range; angka = TP1 tetap di N R
        "min_tp2_r": 2.0,
        "partial_frac": 0.5,
        "max_hours": 8,
    },
    "P2": {
        "htf_mode": "not_opposite",  # "align": htf_bias wajib searah | "not_opposite": cukup tidak berlawanan
        "zone_atr1h": 0.25,  # zona pullback = EMA20 1h ± 0.25 x ATR 1h
        "vwap_zone_pct": 0.1,  # atau low/high dalam 0.1% dari VWAP harian
        "lookback_15m": 4,
        "swing_bars": 6,
        "sl_buffer_atr": 0.2,
        "atr_floor_k": 1.5,  # grid IS: 1.5 x ATR 1h terbaik (0.75 rugi, 1.0 impas)
        "limit_frac": 0.5,  # limit di 50% badan candle pemicu
        "limit_valid_bars_15m": 4,
        "opp_level_min_r": 1.5,  # level kunci berlawanan minimal 1.5R dari entry
        "lock_at_r": 1.5,  # di +1.5R SL dikunci ke +0.5R lalu trailing struktur 15m
        "lock_r": 0.5,
        "trail_bars_15m": 3,
        "tp_r": 2.5,
        "max_hours": 12,
    },
    "P3": {
        "squeeze_source": "regime",  # "regime": SQUEEZE B1 dalam 4 jam | "box": cukup box sempit
        "box_bars": 16,  # 16 candle 15m = 4 jam
        "max_box_atr": 3.5,
        "break_atr": 0.1,
        "vol_mult": 2.0,
        "min_body_frac": 0.5,
        "limit_valid_bars_15m": 8,  # retest harus datang dalam 2 jam setelah breakout
        "retest_tol_atr": 0.1,  # limit sedikit di luar tepi box
        "squeeze_lookback_h": 4,
        "sl_box_frac": 0.5,  # SL di tengah box lama
        "atr_floor_k": 1.5,  # grid IS: 1.5 terbaik, tapi paruh Mei–Agu PF < 1
        "be_at_r": 1.0,
        "trail_at_r": 2.0,
        "trail_atr": 2.0,  # chandelier: close terbaik - 2 x ATR 15m saat sinyal
        "cap_r": 8.0,
        "max_hours": 24,
    },
}


def merge_params(overrides: Optional[dict[str, dict[str, Any]]] = None) -> dict[str, dict[str, Any]]:
    params = copy.deepcopy(DEFAULT_PARAMS)
    for group, values in (overrides or {}).items():
        params.setdefault(group, {}).update(values or {})
    return params


def param_version(params: dict[str, Any]) -> str:
    """Hash pendek parameter; dicatat di setiap kandidat agar hasil bisa dilacak ke parameternya."""
    raw = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return "pv-" + hashlib.sha256(raw.encode()).hexdigest()[:8]


# ---------------------------------------------------------------------------
# Indikator kecil (murni Python, cepat untuk replay)
# ---------------------------------------------------------------------------


def atr_abs(candles: list[dict[str, Any]], period: int = 14) -> Optional[float]:
    """ATR sederhana (rata-rata True Range `period` candle terakhir), dalam satuan harga."""
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(len(candles) - period, len(candles)):
        c, prev = candles[i], candles[i - 1]
        h, l, pc = float(c["high"]), float(c["low"]), float(prev["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    val = sum(trs) / period
    return val if val > 0 else None


def ema_last(values: list[float], span: int) -> Optional[float]:
    if len(values) < span:
        return None
    k = 2.0 / (span + 1.0)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1.0 - k)
    return e


def _mean_volume(candles: list[dict[str, Any]]) -> float:
    if not candles:
        return 0.0
    return sum(float(c.get("volume") or 0.0) for c in candles) / len(candles)


def _day_key(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


# ---------------------------------------------------------------------------
# Konteks & kandidat
# ---------------------------------------------------------------------------


@dataclass
class DetectContext:
    """Semua data yang dilihat detektor pada satu titik waktu (close candle 5m terakhir)."""

    now_ts: int  # waktu close candle 5m terakhir (epoch detik)
    c5: list[dict[str, Any]]  # candle 5m tertutup, urut naik
    c15: list[dict[str, Any]]  # candle 15m tertutup
    c1h: list[dict[str, Any]]  # candle 1h tertutup
    regime: dict[str, Any]  # snapshot regime (regime, bias, htf_bias, session, levels)
    regime_history: list[tuple[int, str]] = field(default_factory=list)  # (ts, regime) beberapa jam terakhir

    @property
    def levels(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for lv in self.regime.get("levels") or []:
            try:
                out[str(lv["key"])] = float(lv["price"])
            except (KeyError, TypeError, ValueError):
                continue
        return out

    def is_15m_close(self) -> bool:
        return self.now_ts % STEP_15M == 0 and bool(self.c15) and int(self.c15[-1]["time"]) + STEP_15M == self.now_ts


def _sl_ok(entry: float, sl: float, side: str, common: dict[str, Any], p: Optional[dict[str, Any]] = None) -> bool:
    """Batas jarak SL; playbook boleh menimpa `sl_min_pct` / `sl_max_pct` milik common."""
    if entry <= 0 or sl <= 0:
        return False
    if (side == "LONG" and sl >= entry) or (side == "SHORT" and sl <= entry):
        return False
    p = p or {}
    pct = abs(entry - sl) / entry * 100.0
    return float(p.get("sl_min_pct", common["sl_min_pct"])) <= pct <= float(p.get("sl_max_pct", common["sl_max_pct"]))


def apply_atr_floor(entry: float, sl: float, side: str, k: float, atr1h: Optional[float]) -> float:
    """Lebarkan SL sampai minimal k x ATR 1h dari entry (SL struktur yang lebih lebar dibiarkan)."""
    if not k or not atr1h:
        return sl
    floor = float(k) * atr1h
    if abs(entry - sl) >= floor:
        return sl
    return entry - floor if side == "LONG" else entry + floor


def _make_candidate(
    ctx: DetectContext,
    playbook: str,
    side: str,
    entry: float,
    sl: float,
    tp1: Optional[float],
    tp2: Optional[float],
    *,
    valid_bars_15m: int,
    level_key: Optional[str],
    dedupe_key: str,
    reason: str,
    meta: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    risk = abs(entry - sl)
    session = ctx.regime.get("session")
    return {
        "playbook": playbook,
        "side": side,
        "detected_ts": ctx.now_ts,
        "entry_type": "LIMIT",
        "valid_until": ctx.now_ts + int(valid_bars_15m) * STEP_15M,
        "trigger_price": float(ctx.c5[-1]["close"]) if ctx.c5 else None,
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2) if tp1 is not None else None,
        "tp2": round(tp2, 2) if tp2 is not None else None,
        "sl_pct": round(risk / entry * 100.0, 3),
        "rr_planned": round(abs((tp2 if tp2 is not None else entry) - entry) / risk, 2) if risk > 0 else None,
        "level_key": level_key,
        "regime": ctx.regime.get("regime"),
        "session_key": session.get("key") if isinstance(session, dict) else session,
        "dedupe_key": dedupe_key,
        "reason": reason,
        "meta": meta or {},
    }


# ---------------------------------------------------------------------------
# P1 Sweep & Reclaim
# ---------------------------------------------------------------------------

P1_LEVELS = {
    "LONG": ("PDL", "PREV_SESSION_LOW", "WEEK_OPEN"),
    "SHORT": ("PDH", "PREV_SESSION_HIGH", "WEEK_OPEN"),
}
P1_HTF_LEVELS = {"PDH", "PDL", "WEEK_OPEN"}
P1_PARTNER = {
    "PDL": "PDH",
    "PDH": "PDL",
    "PREV_SESSION_LOW": "PREV_SESSION_HIGH",
    "PREV_SESSION_HIGH": "PREV_SESSION_LOW",
}
P1_TARGET_POOL = {
    "LONG": ("PDH", "PREV_SESSION_HIGH", "SESSION_HIGH"),
    "SHORT": ("PDL", "PREV_SESSION_LOW", "SESSION_LOW"),
}


def _p1_side_allowed(regime: str, side: str, level_key: str, p: dict[str, Any]) -> bool:
    if regime not in p["regimes"]:
        return False
    if regime == "TREND_UP":
        return side == "LONG" and level_key in P1_HTF_LEVELS
    if regime == "TREND_DOWN":
        return side == "SHORT" and level_key in P1_HTF_LEVELS
    return True


def detect_p1(ctx: DetectContext, params: dict[str, Any], used: set[str]) -> list[dict[str, Any]]:
    p, common = params["P1"], params["common"]
    regime = str(ctx.regime.get("regime") or "")
    if p.get("trigger_tf") == "15m":
        if not ctx.is_15m_close():
            return []
        bars = ctx.c15  # candle pemicu = 15m
    else:
        bars = ctx.c5
    w = int(p["window_bars"])
    if len(bars) < w + 22:
        return []
    atr = atr_abs(ctx.c15)
    atr1h = atr_abs(ctx.c1h)
    if atr is None:
        return []
    levels = ctx.levels
    last_i = len(bars) - 1
    day = _day_key(ctx.now_ts)

    for side in ("LONG", "SHORT"):
        long = side == "LONG"
        d = 1.0 if long else -1.0
        for key in P1_LEVELS[side]:
            if not _p1_side_allowed(regime, side, key, p):
                continue
            lvl = levels.get(key)
            if lvl is None:
                continue
            dedupe = f"P1:{day}:{key}:{side}"
            if dedupe in used:
                continue

            def pen(c: dict[str, Any]) -> float:
                return (lvl - float(c["low"])) if long else (float(c["high"]) - lvl)

            def reclaimed(c: dict[str, Any]) -> bool:
                return float(c["close"]) > lvl if long else float(c["close"]) < lvl

            start = last_i - w + 1
            i_s = max(range(start, last_i + 1), key=lambda i: pen(bars[i]))
            depth = pen(bars[i_s])
            if not (p["min_pen_atr"] * atr <= depth <= p["max_pen_atr"] * atr):
                continue
            if i_s < 21 or not reclaimed(bars[i_s - 1]):
                continue  # harus datang dari sisi dalam level (sweep), bukan merayap dari luar
            first_reclaim = next((j for j in range(i_s, last_i + 1) if reclaimed(bars[j])), None)
            if first_reclaim != last_i:
                continue  # reclaim harus terjadi tepat di candle terakhir (segar)
            vol_avg = _mean_volume(bars[i_s - 20 : i_s])
            vol_peak = max(float(c.get("volume") or 0.0) for c in bars[i_s : last_i + 1])
            if vol_avg <= 0 or vol_peak < p["vol_mult"] * vol_avg:
                continue

            entry = lvl  # limit di level yang baru di-reclaim (retest)
            ext = float(bars[i_s]["low"]) if long else float(bars[i_s]["high"])
            sl = ext - d * p["sl_buffer_atr"] * atr
            sl = apply_atr_floor(entry, sl, side, p.get("atr_floor_k", 0), atr1h)
            if not _sl_ok(entry, sl, side, common, p):
                continue
            risk = abs(entry - sl)

            def favorable(px: Optional[float]) -> bool:
                return px is not None and (px - entry) * d > 0

            opp_key = P1_PARTNER.get(key)
            opp = levels.get(opp_key) if opp_key else None
            if not favorable(opp):
                pool = [(k, levels[k]) for k in P1_TARGET_POOL[side] if favorable(levels.get(k))]
                if not pool:
                    continue
                opp_key, opp = min(pool, key=lambda kv: abs(kv[1] - entry))
            assert opp is not None
            if abs(opp - entry) / risk < p["min_tp2_r"]:
                continue
            if p.get("tp1_r_fixed"):
                tp1: Optional[float] = entry + d * float(p["tp1_r_fixed"]) * risk
            else:
                mid = (lvl + opp) / 2.0
                tp1 = mid if (mid - entry) * d >= p["min_tp1_r"] * risk else entry + d * p["min_tp1_r"] * risk
            if tp1 is not None and (tp1 - opp) * d >= 0:
                tp1 = None
            reason = (
                f"Sweep {key} {lvl:.0f} sedalam {depth / atr:.2f} ATR lalu reclaim, volume {vol_peak / vol_avg:.1f}x; "
                f"limit di level, TP2 {opp_key} {opp:.0f}"
            )
            return [
                _make_candidate(
                    ctx, "P1", side, entry, sl, tp1, opp,
                    valid_bars_15m=p["limit_valid_bars_15m"],
                    level_key=key, dedupe_key=dedupe, reason=reason,
                    meta={"atr15": round(atr, 2), "atr1h": round(atr1h or 0.0, 2), "level": lvl, "target_key": opp_key},
                )
            ]
    return []


# ---------------------------------------------------------------------------
# P2 Trend Pullback
# ---------------------------------------------------------------------------

P2_OPP_LEVELS = {"LONG": ("PDH", "PREV_SESSION_HIGH", "WEEK_OPEN"), "SHORT": ("PDL", "PREV_SESSION_LOW", "WEEK_OPEN")}


def detect_p2(ctx: DetectContext, params: dict[str, Any], used: set[str]) -> list[dict[str, Any]]:
    p, common = params["P2"], params["common"]
    if not ctx.is_15m_close():
        return []  # pemicu P2 hanya saat candle 15m ditutup
    regime = str(ctx.regime.get("regime") or "")
    if regime not in TREND_REGIMES:
        return []
    side = "LONG" if regime == "TREND_UP" else "SHORT"
    long = side == "LONG"
    d = 1.0 if long else -1.0
    htf = str(ctx.regime.get("htf_bias") or "NEUTRAL").upper()
    want = "BULLISH" if long else "BEARISH"
    opposite = "BEARISH" if long else "BULLISH"
    if htf == opposite or (p.get("htf_mode") == "align" and htf != want):
        return []
    c15, c1h = ctx.c15, ctx.c1h
    if len(c15) < 30 or len(c1h) < 60:
        return []
    dedupe = f"P2:{ctx.now_ts}:{side}"
    if dedupe in used:
        return []
    closes1h = [float(c["close"]) for c in c1h[-150:]]
    ema20, ema50 = ema_last(closes1h, 20), ema_last(closes1h, 50)
    atr1h, atr15 = atr_abs(c1h), atr_abs(c15)
    if ema20 is None or ema50 is None or atr1h is None or atr15 is None:
        return []
    last, prev = c15[-1], c15[-2]
    close, o = float(last["close"]), float(last["open"])
    if long and not (ema20 > ema50 and close > ema50):
        return []
    if not long and not (ema20 < ema50 and close < ema50):
        return []

    zone = p["zone_atr1h"] * atr1h
    recent = c15[-int(p["lookback_15m"]) :]
    probe = [float(c["low"]) if long else float(c["high"]) for c in recent]
    touched_ema = any(ema20 - zone <= x <= ema20 + zone for x in probe)
    vwap = ctx.levels.get("VWAP")
    touched_vwap = bool(vwap) and any(abs(x - vwap) / vwap * 100.0 <= p["vwap_zone_pct"] for x in probe)
    if not (touched_ema or touched_vwap):
        return []
    if long and not (close > o and close > float(prev["high"]) and close > ema20):
        return []
    if not long and not (close < o and close < float(prev["low"]) and close < ema20):
        return []

    entry = close - float(p["limit_frac"]) * (close - o)  # limit di dalam badan candle pemicu
    swing = c15[-int(p["swing_bars"]) :]
    if long:
        sl = min(float(c["low"]) for c in swing) - p["sl_buffer_atr"] * atr15
    else:
        sl = max(float(c["high"]) for c in swing) + p["sl_buffer_atr"] * atr15
    sl = apply_atr_floor(entry, sl, side, p.get("atr_floor_k", 0), atr1h)
    if not _sl_ok(entry, sl, side, common, p):
        return []
    risk = abs(entry - sl)
    opp = [(k, v) for k, v in ctx.levels.items() if k in P2_OPP_LEVELS[side] and (v - entry) * d > 0]
    if opp:
        _, v_near = min(opp, key=lambda kv: abs(kv[1] - entry))
        if abs(v_near - entry) / risk < p["opp_level_min_r"]:
            return []
    tp = entry + d * p["tp_r"] * risk
    reason = (
        f"{regime}: pullback ke {'EMA20 1h' if touched_ema else 'VWAP'} lalu candle pembalik 15m; "
        f"limit di {int(p['limit_frac'] * 100)}% badan candle, EMA20 1h {ema20:.0f} vs EMA50 {ema50:.0f}"
    )
    return [
        _make_candidate(
            ctx, "P2", side, entry, sl, None, tp,
            valid_bars_15m=p["limit_valid_bars_15m"],
            level_key="EMA20_1H" if touched_ema else "VWAP", dedupe_key=dedupe, reason=reason,
            meta={"atr15": round(atr15, 2), "atr1h": round(atr1h, 2), "ema20_1h": round(ema20, 2)},
        )
    ]


# ---------------------------------------------------------------------------
# P3 Squeeze Breakout & Retest
# ---------------------------------------------------------------------------


def detect_p3(ctx: DetectContext, params: dict[str, Any], used: set[str]) -> list[dict[str, Any]]:
    """Breakout box 15m pada candle 15m yang baru ditutup → limit di tepi box menunggu retest."""
    p, common = params["P3"], params["common"]
    if not ctx.is_15m_close():
        return []
    c15 = ctx.c15
    nb = int(p["box_bars"])
    if len(c15) < nb + 22:
        return []
    j = len(c15) - 1
    b = c15[j]
    box = c15[j - nb : j]
    hi = max(float(c["high"]) for c in box)
    lo = min(float(c["low"]) for c in box)
    atr = atr_abs(c15[:j])
    if atr is None:
        return []
    height = hi - lo
    if height <= 0 or height > p["max_box_atr"] * atr:
        return []
    bo, bc, bh, bl = float(b["open"]), float(b["close"]), float(b["high"]), float(b["low"])
    rng = bh - bl
    if rng <= 0 or abs(bc - bo) < p["min_body_frac"] * rng:
        return []
    vol_avg = _mean_volume(c15[j - 20 : j])
    if vol_avg <= 0 or float(b.get("volume") or 0.0) < p["vol_mult"] * vol_avg:
        return []
    if bc > hi + p["break_atr"] * atr:
        side, edge = "LONG", hi
    elif bc < lo - p["break_atr"] * atr:
        side, edge = "SHORT", lo
    else:
        return []
    if p.get("squeeze_source", "regime") == "regime":
        since = ctx.now_ts - int(p["squeeze_lookback_h"] * 3600)
        if not any(since <= ts <= ctx.now_ts and r == "SQUEEZE" for ts, r in ctx.regime_history):
            return []
    dedupe = f"P3:{int(b['time'])}:{side}"
    if dedupe in used:
        return []
    long = side == "LONG"
    d = 1.0 if long else -1.0
    entry = edge + d * p["retest_tol_atr"] * atr
    sl = edge - d * p["sl_box_frac"] * height
    sl = apply_atr_floor(entry, sl, side, p.get("atr_floor_k", 0), atr_abs(ctx.c1h))
    if not _sl_ok(entry, sl, side, common, p):
        return []
    risk = abs(entry - sl)
    tp = entry + d * p["cap_r"] * risk
    reason = (
        f"Box {lo:.0f}–{hi:.0f} ({height / atr:.1f} ATR) pecah {'ke atas' if long else 'ke bawah'} "
        f"(volume {float(b.get('volume') or 0.0) / vol_avg:.1f}x); limit retest di tepi box"
    )
    return [
        _make_candidate(
            ctx, "P3", side, entry, sl, None, tp,
            valid_bars_15m=p["limit_valid_bars_15m"],
            level_key="BOX_HIGH" if long else "BOX_LOW", dedupe_key=dedupe, reason=reason,
            meta={"atr15": round(atr, 2), "box_high": hi, "box_low": lo, "break_time": int(b["time"])},
        )
    ]


DETECTORS = {"P1": detect_p1, "P2": detect_p2, "P3": detect_p3}


def detect_all(
    ctx: DetectContext,
    params: Optional[dict[str, Any]] = None,
    *,
    used: Optional[set[str]] = None,
    skip: Iterable[str] = (),
    playbooks: Iterable[str] = ("P1", "P2", "P3"),
) -> list[dict[str, Any]]:
    """Jalankan detektor yang aktif. Maksimal satu kandidat per playbook per candle."""
    params = params or DEFAULT_PARAMS
    if str(ctx.regime.get("regime") or "") in INACTIVE_REGIMES:
        return []
    used = used if used is not None else set()
    skip_set = set(skip)
    out: list[dict[str, Any]] = []
    for pb in playbooks:
        if pb in skip_set:
            continue
        out.extend(DETECTORS[pb](ctx, params, used)[:1])
    return out


# ---------------------------------------------------------------------------
# Pelacak kandidat di atas kertas (per candle 5m)
# ---------------------------------------------------------------------------


def new_track_state(cand: dict[str, Any]) -> dict[str, Any]:
    is_limit = cand.get("valid_until") is not None
    return {
        "filled": not is_limit,
        "filled_ts": None if is_limit else int(cand["detected_ts"]),
        "sl": float(cand["sl"]),
        "risk": abs(float(cand["entry"]) - float(cand["sl"])),
        "open_frac": 1.0,
        "fills": [],
        "partial": False,
        "trail_active": False,
        "mfe_r": 0.0,
        "mae_r": 0.0,
        "best_close": float(cand["entry"]),
        "b15_start": None,
        "b15_low": None,
        "b15_high": None,
        "lows15": [],
        "highs15": [],
        "last_bar_ts": int(cand["detected_ts"]) - STEP_5M,
        "bars": 0,
    }


def _no_fill(st: dict[str, Any], exit_ts: int, why: str) -> dict[str, Any]:
    return {
        "outcome": "NO_FILL",
        "no_fill_reason": why,
        "filled": False,
        "filled_ts": None,
        "exit_price": None,
        "exit_ts": exit_ts,
        "r_gross": None,
        "r_net": None,
        "mfe_r": 0.0,
        "mae_r": 0.0,
        "bars_held": 0,
    }


def _finish(cand: dict[str, Any], st: dict[str, Any], params: dict[str, Any], kind: str, px: float, exit_ts: int) -> dict[str, Any]:
    st["fills"].append({"frac": st["open_frac"], "price": round(px, 2), "kind": kind})
    st["open_frac"] = 0.0
    entry, risk = float(cand["entry"]), st["risk"]
    d = 1.0 if cand["side"] == "LONG" else -1.0
    cm = params["common"]
    taker = (cm["taker_fee_pct"] + cm["slippage_pct"]) / 100.0
    maker = cm["maker_fee_pct"] / 100.0
    entry_cost = maker if cand.get("entry_type") == "LIMIT" else taker
    gross = sum(f["frac"] * (f["price"] - entry) * d for f in st["fills"]) / risk
    fee = (entry_cost * entry + sum(f["frac"] * f["price"] * (maker if f["kind"] in ("TP", "TP1") else taker) for f in st["fills"])) / risk
    exit_r = (px - entry) * d / risk
    if kind == "TP":
        outcome = "TP"
    elif kind == "TIME":
        outcome = "TIME"
    elif st["partial"]:
        outcome = "TP1_BE" if abs(exit_r) <= 0.05 else ("TP1_TRAIL" if exit_r > 0 else "TP1_SL")
    elif exit_r > 0.05:
        outcome = "TRAIL"
    elif exit_r >= -0.05:
        outcome = "BE"
    else:
        outcome = "SL"
    avg_exit = sum(f["frac"] * f["price"] for f in st["fills"])
    return {
        "outcome": outcome,
        "filled": True,
        "filled_ts": st["filled_ts"],
        "exit_price": round(avg_exit, 2),
        "exit_ts": exit_ts,
        "r_gross": round(gross, 3),
        "r_net": round(gross - fee, 3),
        "mfe_r": round(st["mfe_r"], 3),
        "mae_r": round(st["mae_r"], 3),
        "bars_held": st["bars"],
    }


def advance_candidate(
    cand: dict[str, Any],
    st: dict[str, Any],
    bar: dict[str, Any],
    params: Optional[dict[str, Any]] = None,
) -> Optional[dict[str, Any]]:
    """Proses satu candle 5m tertutup. Return hasil akhir bila kandidat selesai, else None (state diubah)."""
    params = params or DEFAULT_PARAMS
    t = int(bar["time"])
    if t <= st["last_bar_ts"] or t < int(cand["detected_ts"]):
        return None
    st["last_bar_ts"] = t
    pb = cand["playbook"]
    p = params[pb]
    long = cand["side"] == "LONG"
    d = 1.0 if long else -1.0
    entry, risk = float(cand["entry"]), st["risk"]
    o, h, l, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
    bar_close_ts = t + STEP_5M
    fav, adv = (h, l) if long else (l, h)
    sl = st["sl"]

    # 0. Order limit masih menunggu.
    if not st["filled"]:
        if t >= int(cand["valid_until"]):
            return _no_fill(st, t, "EXPIRED")
        penetrated = l < entry if long else h > entry
        if not penetrated:
            target = cand.get("tp1") if cand.get("tp1") is not None else cand.get("tp2")
            if target is not None and (fav - float(target)) * d >= 0:
                return _no_fill(st, bar_close_ts, "TARGET_FIRST")  # harga lari ke target tanpa retest
            return None
        st["filled"] = True
        st["filled_ts"] = t
        st["bars"] = 1
        st["mae_r"] = min(0.0, (adv - entry) * d / risk)
        # Di candle pengisian urutan harga tidak diketahui: hanya SL yang diperiksa (konservatif).
        if (long and l <= sl) or (not long and h >= sl):
            return _finish(cand, st, params, "SL", sl, bar_close_ts)
        st["mfe_r"] = max(0.0, (c - entry) * d / risk)
        st["best_close"] = c
        return None

    st["bars"] += 1
    st["mfe_r"] = max(st["mfe_r"], (fav - entry) * d / risk)
    st["mae_r"] = min(st["mae_r"], (adv - entry) * d / risk)

    # 1. SL dulu (konservatif). Gap melewati SL: keluar di open.
    if (long and l <= sl) or (not long and h >= sl):
        px = min(o, sl) if long else max(o, sl)
        return _finish(cand, st, params, "SL", px, bar_close_ts)

    # 2. TP1 parsial (P1): tutup sebagian, SL ke BE.
    tp1 = cand.get("tp1")
    if tp1 is not None and not st["partial"] and (fav - float(tp1)) * d >= 0:
        frac = float(p.get("partial_frac", 0.5))
        st["fills"].append({"frac": frac, "price": float(tp1), "kind": "TP1"})
        st["open_frac"] = round(1.0 - frac, 6)
        st["partial"] = True
        st["sl"] = max(sl, entry) if long else min(sl, entry)

    # 3. Target akhir.
    tp2 = cand.get("tp2")
    if tp2 is not None and (fav - float(tp2)) * d >= 0:
        return _finish(cand, st, params, "TP", float(tp2), bar_close_ts)

    # 4. Manajemen untuk candle berikutnya (hanya boleh mengetatkan SL).
    def tighten(new_sl: float) -> None:
        st["sl"] = max(st["sl"], new_sl) if long else min(st["sl"], new_sl)

    bucket = t - (t % STEP_15M)
    if st["b15_start"] != bucket:
        st["b15_start"], st["b15_low"], st["b15_high"] = bucket, l, h
    else:
        st["b15_low"], st["b15_high"] = min(st["b15_low"], l), max(st["b15_high"], h)
    b15_done = bar_close_ts % STEP_15M == 0
    if b15_done:
        st["lows15"] = (st["lows15"] + [st["b15_low"]])[-6:]
        st["highs15"] = (st["highs15"] + [st["b15_high"]])[-6:]

    if pb == "P2":
        if st["mfe_r"] >= p["lock_at_r"]:
            tighten(entry + d * p["lock_r"] * risk)
            st["trail_active"] = True
        n = int(p["trail_bars_15m"])
        if st["trail_active"] and b15_done and len(st["lows15"]) >= n:
            tighten(min(st["lows15"][-n:]) if long else max(st["highs15"][-n:]))
    elif pb == "P3":
        st["best_close"] = max(st["best_close"], c) if long else min(st["best_close"], c)
        if st["mfe_r"] >= p["be_at_r"]:
            tighten(entry)
        if st["mfe_r"] >= p["trail_at_r"]:
            atr = float((cand.get("meta") or {}).get("atr15") or 0.0)
            if atr > 0:
                tighten(st["best_close"] - d * p["trail_atr"] * atr)

    # 5. Batas waktu dihitung sejak terisi.
    start = int(st["filled_ts"] if st["filled_ts"] is not None else cand["detected_ts"])
    if bar_close_ts >= start + int(p["max_hours"] * 3600):
        return _finish(cand, st, params, "TIME", c, bar_close_ts)
    return None


# ---------------------------------------------------------------------------
# Statistik
# ---------------------------------------------------------------------------


def _max_dd(rs: list[float]) -> float:
    peak = eq = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return round(dd, 2)


def _max_losing_streak(rs: list[float]) -> int:
    best = cur = 0
    for r in rs:
        cur = cur + 1 if r <= 0 else 0
        best = max(best, cur)
    return best


def summarize(rows: list[dict[str, Any]], days: Optional[float] = None) -> dict[str, Any]:
    """Statistik satu kelompok kandidat. Trade = kandidat yang terisi dan selesai (punya r_net).
    `signals` = semua kandidat, `fill_rate` = terisi / (terisi + NO_FILL)."""
    closed = sorted((r for r in rows if r.get("r_net") is not None), key=lambda r: r["detected_ts"])
    no_fill = sum(1 for r in rows if r.get("outcome") == "NO_FILL")
    rs = [float(r["r_net"]) for r in closed]
    n = len(rs)
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    outcomes: dict[str, int] = {}
    for r in closed:
        outcomes[r.get("outcome") or "?"] = outcomes.get(r.get("outcome") or "?", 0) + 1
    month_r: dict[str, float] = {}
    for r in closed:
        m = datetime.fromtimestamp(int(r["detected_ts"]), tz=timezone.utc).strftime("%Y-%m")
        month_r[m] = round(month_r.get(m, 0.0) + float(r["r_net"]), 3)
    total = sum(rs)
    best_month_share = None
    if total > 0 and month_r:
        best_month_share = round(max(month_r.values()) / total * 100.0, 1)
    return {
        "n": n,
        "signals": len(rows),
        "no_fill": no_fill,
        "fill_rate": round(n / (n + no_fill) * 100.0, 1) if (n + no_fill) else None,
        "open": sum(1 for r in rows if r.get("r_net") is None and r.get("outcome") != "NO_FILL"),
        "per_day": round(n / days, 2) if days else None,
        "win_rate": round(len(wins) / n * 100.0, 1) if n else None,
        "avg_r": round(total / n, 3) if n else None,
        "total_r": round(total, 2),
        "pf": (round(gross_win / gross_loss, 2) if gross_loss > 0 else (None if not wins else 99.0)) if n else None,
        "max_dd_r": _max_dd(rs),
        "max_losing_streak": _max_losing_streak(rs),
        "avg_win_r": round(gross_win / len(wins), 3) if wins else None,
        "avg_loss_r": round(-gross_loss / len(losses), 3) if losses else None,
        "outcomes": outcomes,
        "by_month": month_r,
        "best_month_share_pct": best_month_share,
    }


def group_summary(rows: list[dict[str, Any]], key: str, days: Optional[float] = None) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(str(r.get(key) or "-"), []).append(r)
    return {k: summarize(v, days) for k, v in sorted(groups.items())}


def apply_b3_brakes(
    rows: list[dict[str, Any]],
    *,
    cooldown_min: int = 45,
    daily_stop_r: float = -3.0,
    max_per_day: int = 6,
) -> list[dict[str, Any]]:
    """Simulasi kasar rem B3 di atas trade B2 yang terisi: 1 posisi BTC sekaligus, cooldown setelah SL,
    stop harian −3R, maks 6 trade/hari. Trade diambil berdasarkan urutan waktu terisi."""
    taken: list[dict[str, Any]] = []
    busy_until = 0
    cooldown_until = 0
    per_day: dict[str, dict[str, float]] = {}

    def start_ts(r: dict[str, Any]) -> int:
        return int(r.get("filled_ts") or r["detected_ts"])

    for r in sorted((r for r in rows if r.get("r_net") is not None), key=start_ts):
        ts = start_ts(r)
        if ts < busy_until or ts < cooldown_until:
            continue
        day = _day_key(ts)
        stat = per_day.setdefault(day, {"n": 0, "r": 0.0})
        if stat["n"] >= max_per_day or stat["r"] <= daily_stop_r:
            continue
        taken.append(r)
        stat["n"] += 1
        stat["r"] += float(r["r_net"])
        exit_ts = int(r.get("exit_ts") or ts)
        busy_until = exit_ts
        if float(r["r_net"]) < 0:
            cooldown_until = exit_ts + cooldown_min * 60
    return taken


# ---------------------------------------------------------------------------
# Mesin replay (murni; data diberikan pemanggil)
# ---------------------------------------------------------------------------


def _closed_count(candles: list[dict[str, Any]], step: int, ts: int, start_hint: int) -> int:
    i = start_hint
    while i < len(candles) and int(candles[i]["time"]) + step <= ts:
        i += 1
    return i


def run_replay(
    c5: list[dict[str, Any]],
    c15: list[dict[str, Any]],
    c1h: list[dict[str, Any]],
    regime_series: list[dict[str, Any]],
    start_ts: int,
    end_ts: int,
    params: Optional[dict[str, Any]] = None,
    playbooks: Iterable[str] = ("P1", "P2", "P3"),
) -> list[dict[str, Any]]:
    """Jalankan detektor + pelacak per close candle 5m di [start_ts, end_ts). Kandidat yang masih menunggu /
    terbuka di akhir periode tetap dilacak sampai data habis (tanpa membuat kandidat baru)."""
    params = params or DEFAULT_PARAMS
    playbooks = tuple(playbooks)
    reg_ts = [int(s["ts"]) for s in regime_series]
    used: set[str] = set()
    open_items: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    results: list[dict[str, Any]] = []
    k15 = k1h = 0
    r_idx = -1
    for i, bar in enumerate(c5):
        t = int(bar["time"])
        close_ts = t + STEP_5M
        if close_ts <= start_ts - STEP_5M:
            continue
        # Lacak kandidat menunggu/terbuka dengan candle yang baru ditutup.
        for pb in list(open_items):
            cand, st = open_items[pb]
            res = advance_candidate(cand, st, bar, params)
            if res is not None:
                cand.update(res)
                results.append(cand)
                del open_items[pb]
        if close_ts < start_ts or close_ts >= end_ts:
            if close_ts >= end_ts and not open_items:
                break
            continue
        while r_idx + 1 < len(reg_ts) and reg_ts[r_idx + 1] <= close_ts:
            r_idx += 1
        if r_idx < 0:
            continue
        snap = regime_series[r_idx]
        if close_ts - int(snap["ts"]) > 40 * 60:
            continue  # snapshot basi: detektor diam (sama dengan live)
        k15 = _closed_count(c15, STEP_15M, close_ts, k15)
        k1h = _closed_count(c1h, STEP_1H, close_ts, k1h)
        lo_reg = r_idx
        horizon = close_ts - 6 * 3600
        while lo_reg > 0 and reg_ts[lo_reg - 1] >= horizon:
            lo_reg -= 1
        ctx = DetectContext(
            now_ts=close_ts,
            c5=c5[max(0, i - 299) : i + 1],
            c15=c15[max(0, k15 - 300) : k15],
            c1h=c1h[max(0, k1h - 200) : k1h],
            regime=snap,
            regime_history=[(reg_ts[j], regime_series[j]["regime"]) for j in range(lo_reg, r_idx + 1)],
        )
        for cand in detect_all(ctx, params, used=used, skip=open_items.keys(), playbooks=playbooks):
            used.add(cand["dedupe_key"])
            open_items[cand["playbook"]] = (cand, new_track_state(cand))
    for cand, st in open_items.values():
        cand.update({
            "outcome": None, "r_net": None, "filled": st["filled"], "filled_ts": st["filled_ts"],
            "mfe_r": round(st["mfe_r"], 3), "mae_r": round(st["mae_r"], 3),
        })
        results.append(cand)
    results.sort(key=lambda r: r["detected_ts"])
    return results


def compact_regime(snap: dict[str, Any], ts: int) -> dict[str, Any]:
    """Ringkas snapshot B1 menjadi bagian yang dibaca detektor (dipakai replay & test paritas)."""
    session = snap.get("session")
    return {
        "ts": int(ts),
        "regime": snap.get("regime"),
        "bias": snap.get("bias"),
        "htf_bias": snap.get("htf_bias"),
        "session": {"key": session.get("key")} if isinstance(session, dict) else {"key": session},
        "levels": [{"key": lv["key"], "price": lv["price"]} for lv in snap.get("levels") or []],
    }


__all__ = [
    "DEFAULT_PARAMS",
    "DetectContext",
    "PLAYBOOKS",
    "PLAYBOOK_STATUS",
    "LIVE_PLAYBOOKS",
    "advance_candidate",
    "apply_atr_floor",
    "apply_b3_brakes",
    "compact_regime",
    "detect_all",
    "detect_p1",
    "detect_p2",
    "detect_p3",
    "group_summary",
    "merge_params",
    "new_track_state",
    "param_version",
    "run_replay",
    "summarize",
]
