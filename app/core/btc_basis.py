"""BTC Desk — T2 "Premium Ekstrem Contrarian" (riset; belum dipakai live, tanpa order, tanpa AI).

Premium index perpetual (harga perp vs indeks spot, close 1h) diukur sebagai persentil bergulir 720 jam. Premium di
atas persentil `q` = long terlalu ramai → SHORT; di bawah 100 − q = short terlalu ramai → LONG.

- Episode per sisi dimulai saat premium ekstrem dan berakhir saat premium kembali normal (persentil < 90 untuk sisi
  short, > 10 untuk sisi long). Maksimal satu trade per episode.
- Konfirmasi opsional: close 1h menembus low (untuk short) / high (untuk long) candle 1h sebelumnya.
- Entry market di close 1h sinyal (taker + slippage), SL = k x ATR14 1h, TP limit R x risiko (maker),
  batas waktu 48 jam, satu posisi. Simulasi per candle 5m: SL diperiksa dulu baru TP. Funding dihitung tiap 8 jam.

Desain & hasil: docs/btc_desk_plan.md §7.6.
"""

from __future__ import annotations

import bisect
from typing import Any, Iterable, Optional

from app.core.btc_breakout import _atr, _funding_r

STEP_5M = 300
STEP_1H = 3600

DEFAULT_PARAMS: dict[str, Any] = {
    "q": 97.5,  # persentil ekstrem
    "confirm": False,  # wajib candle 1h pembalik
    "sl_atr": 1.0,
    "tp_r": 1.5,
    "window_h": 720,  # jendela persentil bergulir (30 hari)
    "reset_pct": 90.0,  # episode short selesai saat persentil < 90 (long: > 10)
    "max_hours": 48,
    "taker_fee_pct": 0.02,
    "maker_fee_pct": 0.0,
    "slippage_pct": 0.03,
}
# Dikunci setelah grid DEV (scripts/backtest_btc_basis.py). None = belum dikunci.
LOCKED_PARAMS: Optional[dict[str, Any]] = {"q": 97.5, "confirm": True, "sl_atr": 1.5, "tp_r": 2.5}  # grid DEV 2026-12-14


def percentile_ranks(premium: list[tuple[int, float]], window: int) -> dict[int, float]:
    """Persentil (0–100) premium tiap jam terhadap `window` jam sebelumnya (termasuk jam itu). Jam tanpa riwayat
    penuh tidak diberi nilai."""
    out: dict[int, float] = {}
    win: list[float] = []
    sorted_win: list[float] = []
    for t, v in premium:
        win.append(v)
        bisect.insort(sorted_win, v)
        if len(win) > window:
            old = win.pop(0)
            del sorted_win[bisect.bisect_left(sorted_win, old)]
        if len(win) == window:
            below = bisect.bisect_left(sorted_win, v)
            equal = bisect.bisect_right(sorted_win, v) - below
            out[int(t)] = (below + 0.5 * equal) / window * 100.0
    return out


def run_basis(
    c5: list[dict[str, Any]],
    c1h: list[dict[str, Any]],
    ranks: dict[int, float],
    start_ts: int,
    end_ts: int,
    params: Optional[dict[str, Any]] = None,
    funding: Iterable[tuple[int, float]] = (),
) -> list[dict[str, Any]]:
    """Backtest T2 untuk entry di [start_ts, end_ts). `ranks` dikunci ke waktu buka candle 1h premium."""
    p = {**DEFAULT_PARAMS, **(params or {})}
    q = float(p["q"])
    taker = (p["taker_fee_pct"] + p["slippage_pct"]) / 100.0
    maker = p["maker_fee_pct"] / 100.0
    max_sec = int(p["max_hours"] * 3600)
    f_pairs = sorted(funding)
    f_ts = [int(t) for t, _ in f_pairs]
    f_rate = [float(r) for _, r in f_pairs]

    idx1h = {int(c["time"]): i for i, c in enumerate(c1h)}
    h_high = [float(c["high"]) for c in c1h]
    h_low = [float(c["low"]) for c in c1h]
    h_close = [float(c["close"]) for c in c1h]

    trades: list[dict[str, Any]] = []
    pos: Optional[dict[str, Any]] = None
    episode = {"SHORT": False, "LONG": False}  # episode ekstrem sedang berjalan
    used = {"SHORT": False, "LONG": False}  # episode ini sudah dipakai untuk trade

    def close_pos(kind: str, px: float, exit_ts: int) -> None:
        nonlocal pos
        assert pos is not None
        entry, risk, side = pos["entry"], pos["risk"], pos["side"]
        d = 1.0 if side == "LONG" else -1.0
        gross = d * (px - entry) / risk
        fee = (taker * entry + (maker if kind == "TP" else taker) * px) / risk
        fund = _funding_r(f_ts, f_rate, pos["filled_ts"], exit_ts, side, entry, risk)
        trades.append({
            "playbook": "T2",
            "side": side,
            "detected_ts": pos["filled_ts"],
            "filled_ts": pos["filled_ts"],
            "exit_ts": exit_ts,
            "entry": round(entry, 2),
            "sl": round(pos["sl"], 2),
            "tp": round(pos["tp"], 2),
            "exit_price": round(px, 2),
            "outcome": kind,
            "rank": round(pos["rank"], 2),
            "r_gross": round(gross, 3),
            "fee_r": round(fee, 3),
            "funding_r": round(fund, 3),
            "r_net": round(gross - fee - fund, 3),
            "sl_pct": round(risk / entry * 100.0, 3),
            "hours": round((exit_ts - pos["filled_ts"]) / 3600.0, 1),
        })
        pos = None

    for bar in c5:
        t = int(bar["time"])
        if t < start_ts - STEP_1H:
            continue
        o, h, l, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
        bar_close = t + STEP_5M

        # 1. Close candle 1h (open time t - 1h): perbarui episode & mungkin entry di awal bar ini.
        if t % STEP_1H == 0:
            k = idx1h.get(t - STEP_1H)
            rank = ranks.get(t - STEP_1H)
            if rank is not None:
                if rank >= q:
                    episode["SHORT"] = True
                elif rank < p["reset_pct"]:
                    episode["SHORT"], used["SHORT"] = False, False
                if rank <= 100.0 - q:
                    episode["LONG"] = True
                elif rank > 100.0 - p["reset_pct"]:
                    episode["LONG"], used["LONG"] = False, False
            if pos is None and k is not None and k >= 15 and start_ts <= t < end_ts and rank is not None:
                for side in ("SHORT", "LONG"):
                    if not episode[side] or used[side]:
                        continue
                    if p["confirm"]:
                        ok = h_close[k] < h_low[k - 1] if side == "SHORT" else h_close[k] > h_high[k - 1]
                        if not ok:
                            continue
                    atr = _atr(h_high, h_low, h_close, k)
                    if not atr:
                        continue
                    d = 1.0 if side == "LONG" else -1.0
                    entry = h_close[k]
                    risk = float(p["sl_atr"]) * atr
                    pos = {"side": side, "entry": entry, "risk": risk, "sl": entry - d * risk,
                           "tp": entry + d * float(p["tp_r"]) * risk, "filled_ts": t, "rank": rank}
                    used[side] = True
                    break

        # 2. Kelola posisi dengan candle 5m ini (SL dulu, lalu TP, lalu batas waktu).
        if pos is not None:
            long = pos["side"] == "LONG"
            if (long and l <= pos["sl"]) or (not long and h >= pos["sl"]):
                close_pos("SL", min(o, pos["sl"]) if long else max(o, pos["sl"]), bar_close)
            elif (long and h >= pos["tp"]) or (not long and l <= pos["tp"]):
                close_pos("TP", pos["tp"], bar_close)
            elif bar_close >= pos["filled_ts"] + max_sec:
                close_pos("TIME", c, bar_close)
        elif t >= end_ts:
            break
    return trades


__all__ = ["DEFAULT_PARAMS", "LOCKED_PARAMS", "percentile_ranks", "run_basis"]
