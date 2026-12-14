"""BTC Desk — T1 "Breakout R:R Tinggi" (riset; belum dipakai live, tanpa order, tanpa AI).

Kanal Donchian N candle di timeframe sinyal (1h / 4h). Saat flat, di setiap close candle sinyal dipasang dua order
stop: beli di tertinggi kanal, jual di terendah kanal (berlaku sampai close candle sinyal berikutnya, lalu dipasang
ulang). Setelah terisi: SL = k x ATR14 (TF sinyal) dari harga isi, TP limit tetap di R x risiko, batas waktu.
Satu posisi sekaligus. Disimulasikan per candle 5m:

- candle 5m yang menyentuh kedua order sekaligus → tidak ada isi (urutan harga tidak diketahui);
- di candle pengisian hanya SL yang diperiksa; setelahnya SL dulu baru TP (konservatif);
- biaya: entry stop & keluar SL/waktu = taker + slippage, TP = maker; funding Binance dihitung tiap 8 jam selama
  posisi terbuka (long membayar funding positif, short menerimanya).

Desain & hasil: docs/btc_desk_plan.md §7.5.
"""

from __future__ import annotations

import bisect
from typing import Any, Iterable, Optional

STEP_5M = 300

DEFAULT_PARAMS: dict[str, Any] = {
    "tf": "4h",  # "1h" | "4h"
    "channel": 20,  # kanal Donchian N candle sinyal
    "sl_atr": 2.0,  # SL = k x ATR14 TF sinyal
    "tp_r": 3.0,  # TP tetap di R x risiko
    "max_hours": 168,  # batas waktu 7 hari
    "taker_fee_pct": 0.02,
    "maker_fee_pct": 0.0,
    "slippage_pct": 0.03,
}
TF_STEP = {"1h": 3600, "4h": 14400}
# Dikunci setelah grid DEV (aturan pemilihan di scripts/backtest_btc_breakout.py). None = belum dikunci.
LOCKED_PARAMS: Optional[dict[str, Any]] = {"tf": "4h", "channel": 55, "sl_atr": 2.0, "tp_r": 5.0}  # grid DEV 2026-12-14


def _atr(highs: list[float], lows: list[float], closes: list[float], k: int, period: int = 14) -> Optional[float]:
    """ATR sederhana `period` candle yang berakhir di indeks k (inklusif)."""
    if k < period:
        return None
    total = 0.0
    for i in range(k - period + 1, k + 1):
        pc = closes[i - 1]
        total += max(highs[i] - lows[i], abs(highs[i] - pc), abs(lows[i] - pc))
    return total / period


def _funding_r(funding_ts: list[int], funding_rate: list[float], start: int, end: int, side: str, entry: float, risk: float) -> float:
    """Biaya funding dalam R untuk event funding di (start, end]. Positif = biaya."""
    if not funding_ts:
        return 0.0
    i = bisect.bisect_right(funding_ts, start)
    j = bisect.bisect_right(funding_ts, end)
    d = 1.0 if side == "LONG" else -1.0
    return d * sum(funding_rate[i:j]) * entry / risk


def run_breakout(
    c5: list[dict[str, Any]],
    csig: list[dict[str, Any]],
    start_ts: int,
    end_ts: int,
    params: Optional[dict[str, Any]] = None,
    funding: Iterable[tuple[int, float]] = (),
) -> list[dict[str, Any]]:
    """Backtest T1 untuk entry di [start_ts, end_ts). Posisi yang masih terbuka di end_ts dilacak sampai selesai."""
    p = {**DEFAULT_PARAMS, **(params or {})}
    step = TF_STEP[p["tf"]]
    n = int(p["channel"])
    taker = (p["taker_fee_pct"] + p["slippage_pct"]) / 100.0
    maker = p["maker_fee_pct"] / 100.0
    max_sec = int(p["max_hours"] * 3600)
    f_pairs = sorted(funding)
    f_ts = [int(t) for t, _ in f_pairs]
    f_rate = [float(r) for _, r in f_pairs]

    s_time = [int(c["time"]) for c in csig]
    s_high = [float(c["high"]) for c in csig]
    s_low = [float(c["low"]) for c in csig]
    s_close = [float(c["close"]) for c in csig]

    trades: list[dict[str, Any]] = []
    armed: Optional[dict[str, float]] = None
    pos: Optional[dict[str, Any]] = None

    def close_pos(kind: str, px: float, exit_ts: int) -> None:
        nonlocal pos
        assert pos is not None
        entry, risk, side = pos["entry"], pos["risk"], pos["side"]
        d = 1.0 if side == "LONG" else -1.0
        gross = d * (px - entry) / risk
        fee = (taker * entry + (maker if kind == "TP" else taker) * px) / risk
        fund = _funding_r(f_ts, f_rate, pos["filled_ts"], exit_ts, side, entry, risk)
        trades.append({
            "playbook": "T1",
            "side": side,
            "detected_ts": pos["filled_ts"],
            "filled_ts": pos["filled_ts"],
            "exit_ts": exit_ts,
            "entry": round(entry, 2),
            "sl": round(pos["sl"], 2),
            "tp": round(pos["tp"], 2),
            "exit_price": round(px, 2),
            "outcome": kind,
            "r_gross": round(gross, 3),
            "fee_r": round(fee, 3),
            "funding_r": round(fund, 3),
            "r_net": round(gross - fee - fund, 3),
            "sl_pct": round(risk / entry * 100.0, 3),
            "hours": round((exit_ts - pos["filled_ts"]) / 3600.0, 1),
        })
        pos = None

    k_sig = -1  # indeks candle sinyal tertutup terakhir
    for bar in c5:
        t = int(bar["time"])
        if t < start_ts - step:
            continue
        o, h, l, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
        bar_close = t + STEP_5M

        # Candle sinyal yang sudah tertutup pada awal bar ini.
        new_sig = False
        while k_sig + 1 < len(s_time) and s_time[k_sig + 1] + step <= t:
            k_sig += 1
            new_sig = True

        # 1. Kelola posisi terbuka.
        if pos is not None:
            long = pos["side"] == "LONG"
            if (long and l <= pos["sl"]) or (not long and h >= pos["sl"]):
                close_pos("SL", min(o, pos["sl"]) if long else max(o, pos["sl"]), bar_close)
            elif (long and h >= pos["tp"]) or (not long and l <= pos["tp"]):
                close_pos("TP", pos["tp"], bar_close)
            elif bar_close >= pos["filled_ts"] + max_sec:
                close_pos("TIME", c, bar_close)
            if pos is None:
                armed = None  # pasang ulang di close candle sinyal berikutnya
            continue

        # 2. Flat: pasang ulang order di setiap close candle sinyal (hanya dalam periode entry).
        if new_sig:
            armed = None
            if start_ts <= t < end_ts and k_sig >= n:
                atr = _atr(s_high, s_low, s_close, k_sig)
                if atr:
                    armed = {
                        "hi": max(s_high[k_sig - n + 1 : k_sig + 1]),
                        "lo": min(s_low[k_sig - n + 1 : k_sig + 1]),
                        "risk": float(p["sl_atr"]) * atr,
                    }
        if armed is None:
            if t >= end_ts:
                break
            continue

        hit_long = h >= armed["hi"]
        hit_short = l <= armed["lo"]
        if hit_long and hit_short:
            continue  # ambigu → tidak ada isi di candle ini
        if not (hit_long or hit_short):
            continue
        side = "LONG" if hit_long else "SHORT"
        d = 1.0 if hit_long else -1.0
        entry = max(o, armed["hi"]) if hit_long else min(o, armed["lo"])
        risk = armed["risk"]
        pos = {
            "side": side,
            "entry": entry,
            "risk": risk,
            "sl": entry - d * risk,
            "tp": entry + d * float(p["tp_r"]) * risk,
            "filled_ts": t,
        }
        armed = None
        # Candle pengisian: hanya SL.
        if (hit_long and l <= pos["sl"]) or (hit_short and h >= pos["sl"]):
            close_pos("SL", pos["sl"], bar_close)
    return trades


def yearly(trades: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    from datetime import datetime, timezone

    out: dict[str, list[dict[str, Any]]] = {}
    for tr in trades:
        y = datetime.fromtimestamp(int(tr["detected_ts"]), tz=timezone.utc).strftime("%Y")
        out.setdefault(y, []).append(tr)
    return out


__all__ = ["DEFAULT_PARAMS", "LOCKED_PARAMS", "TF_STEP", "run_breakout", "yearly"]
