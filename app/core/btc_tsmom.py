"""BTC Desk — TSMOM harian (time-series momentum + volatility targeting). Riset saja: tanpa order, tanpa AI.

Setiap close candle harian (00:00 UTC):
- skor = rata-rata tanda return N hari untuk tiap lookback (mis. 20/60/120 → -1, -1/3, +1/3, +1);
  mode "long_flat" memotong skor negatif ke 0;
- eksposur target = skor x target_vol / vol realisasi (stdev log return `vol_days` hari, disetahunkan 365),
  dibatasi `max_lev`;
- rebalance "daily": eksposur disesuaikan bila arah berubah, ke/dari 0, atau selisih dengan eksposur berjalan
  > `band` x max(|berjalan|, |target|); "weekly": hanya di close hari Minggu (keputusan untuk Senin), langsung ke target.

Posisi memegang jumlah kontrak tetap antar rebalance, jadi eksposur berjalan ikut bergeser dengan harga dan ekuitas.
Biaya: |perubahan eksposur| x (taker + slippage). Funding Binance tiap 8 jam: long membayar funding positif.
Return harian dinyatakan sebagai fraksi ekuitas.
"""

from __future__ import annotations

import bisect
import math
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

DAY = 86400

DEFAULT_PARAMS: dict[str, Any] = {
    "lookbacks": (20, 60, 120),
    "mode": "long_short",  # "long_short" | "long_flat" | "always_long" (pembanding buy-and-hold)
    "rebalance": "daily",  # "daily" (dengan pita) | "weekly"
    "band": 0.25,
    "target_vol": 0.40,
    "vol_days": 30,
    "max_lev": 2.0,
    "taker_fee_pct": 0.02,
    "slippage_pct": 0.03,
}
# Dikunci setelah grid DEV (aturan di scripts/backtest_btc_tsmom.py). None = belum dikunci.
LOCKED_PARAMS: Optional[dict[str, Any]] = {"lookbacks": (20, 60, 120), "mode": "long_flat", "rebalance": "daily"}  # grid DEV 2026-12-14


def _sign(x: float) -> float:
    return 1.0 if x > 0 else (-1.0 if x < 0 else 0.0)


def score_at(closes: list[float], i: int, lookbacks: Iterable[int], mode: str) -> Optional[float]:
    """Skor momentum memakai close sampai indeks i (inklusif). None bila data belum cukup."""
    lbs = list(lookbacks)
    if mode == "always_long":
        return 1.0
    if i < max(lbs):
        return None
    s = sum(_sign(closes[i] / closes[i - n] - 1.0) for n in lbs) / len(lbs)
    return max(s, 0.0) if mode == "long_flat" else s


def realized_vol(closes: list[float], i: int, days: int) -> Optional[float]:
    """Stdev sampel log return `days` hari yang berakhir di i, disetahunkan (365)."""
    if i < days:
        return None
    rets = [math.log(closes[k] / closes[k - 1]) for k in range(i - days + 1, i + 1)]
    m = sum(rets) / days
    var = sum((r - m) ** 2 for r in rets) / (days - 1)
    return math.sqrt(var) * math.sqrt(365.0)


def target_exposure(closes: list[float], i: int, p: dict[str, Any]) -> Optional[float]:
    s = score_at(closes, i, p["lookbacks"], p["mode"])
    v = realized_vol(closes, i, int(p["vol_days"]))
    if s is None or v is None:
        return None
    if s == 0.0:
        return 0.0
    return s * min(float(p["max_lev"]), float(p["target_vol"]) / v) if v > 0 else s * float(p["max_lev"])


def needs_trade(cur: float, tgt: float, band: float) -> bool:
    if tgt == cur:
        return False
    if _sign(tgt) != _sign(cur):
        return True
    return abs(tgt - cur) > band * max(abs(cur), abs(tgt))


def run_tsmom(
    daily: list[dict[str, Any]],
    start_ts: int,
    end_ts: int,
    params: Optional[dict[str, Any]] = None,
    funding: Iterable[tuple[int, float]] = (),
) -> list[dict[str, Any]]:
    """Simulasi untuk hari-hari ber-return di [start_ts, end_ts) (waktu buka candle harian).

    Keputusan di close hari i berlaku untuk return hari i+1 (close i → close i+1). Mengembalikan satu baris per hari:
    `ts` (waktu buka hari ber-return), `ret` (bersih), `gross`, `cost`, `funding`, `exp` (eksposur awal hari),
    `turnover` (|perubahan eksposur| di close sebelumnya)."""
    p = {**DEFAULT_PARAMS, **(params or {})}
    cost_rate = (float(p["taker_fee_pct"]) + float(p["slippage_pct"])) / 100.0
    band = float(p["band"])
    f_pairs = sorted(funding)
    f_ts = [int(t) for t, _ in f_pairs]
    f_cum = [0.0]
    for _, r in f_pairs:
        f_cum.append(f_cum[-1] + float(r))

    times = [int(c["time"]) for c in daily]
    closes = [float(c["close"]) for c in daily]
    out: list[dict[str, Any]] = []
    cur = 0.0  # eksposur berjalan (notional / ekuitas)
    for i in range(len(daily) - 1):
        t_next = times[i + 1]
        if t_next < start_ts or t_next >= end_ts:
            continue  # pemanasan / di luar periode: flat
        tgt = target_exposure(closes, i, p)
        turnover = 0.0
        if tgt is not None:
            if p["rebalance"] == "weekly":
                # hanya di close hari Minggu (candle i dibuka Minggu → hari ber-return i+1 = Senin), langsung ke target
                trade = datetime.fromtimestamp(times[i], tz=timezone.utc).weekday() == 6 and tgt != cur
            else:
                trade = needs_trade(cur, tgt, band)
            if trade:
                turnover = abs(tgt - cur)
                cur = tgt
        price_ret = closes[i + 1] / closes[i] - 1.0
        # funding yang jatuh di (close i, close i+1]
        a = bisect.bisect_right(f_ts, times[i] + DAY)
        b = bisect.bisect_right(f_ts, t_next + DAY)
        fund = cur * (f_cum[b] - f_cum[a])
        cost = turnover * cost_rate
        gross = cur * price_ret
        ret = gross - cost - fund
        out.append({"ts": t_next, "ret": ret, "gross": gross, "cost": cost, "funding": fund, "exp": cur,
                    "turnover": turnover})
        # drift: jumlah kontrak tetap → eksposur berubah dengan harga & ekuitas
        cur = cur * (1.0 + price_ret) / (1.0 + ret) if (1.0 + ret) > 0 else 0.0
    return out


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Metrik deret return harian: Sharpe (365), return tahunan, CAGR, vol, maxDD, turnover & biaya per tahun."""
    n = len(rows)
    if n < 2:
        return {"n_days": n, "sharpe": None, "ann_ret": None, "cagr": None, "ann_vol": None, "max_dd": 0.0,
                "total": 0.0, "turnover_yr": 0.0, "cost_yr": 0.0, "funding_yr": 0.0, "avg_abs_exp": 0.0}
    r = [x["ret"] for x in rows]
    m = sum(r) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))
    eq, peak, dd = 1.0, 1.0, 0.0
    for x in r:
        eq *= 1.0 + x
        peak = max(peak, eq)
        dd = min(dd, eq / peak - 1.0)
    yrs = n / 365.0
    return {
        "n_days": n,
        "sharpe": round(m / sd * math.sqrt(365.0), 3) if sd > 0 else None,
        "ann_ret": round(m * 365.0 * 100, 2),
        "cagr": round(((eq ** (1.0 / yrs)) - 1.0) * 100, 2) if eq > 0 else -100.0,
        "ann_vol": round(sd * math.sqrt(365.0) * 100, 2),
        "max_dd": round(dd * 100, 2),
        "total": round((eq - 1.0) * 100, 2),
        "turnover_yr": round(sum(x["turnover"] for x in rows) / yrs, 2),
        "cost_yr": round(sum(x["cost"] for x in rows) / yrs * 100, 2),
        "funding_yr": round(sum(x["funding"] for x in rows) / yrs * 100, 2),
        "avg_abs_exp": round(sum(abs(x["exp"]) for x in rows) / n, 3),
    }


def yearly(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for x in rows:
        out.setdefault(datetime.fromtimestamp(int(x["ts"]), tz=timezone.utc).strftime("%Y"), []).append(x)
    return out


def correlation(a: list[float], b: list[float]) -> Optional[float]:
    n = len(a)
    if n != len(b) or n < 3:
        return None
    ma, mb = sum(a) / n, sum(b) / n
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    if sa == 0 or sb == 0:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb)
