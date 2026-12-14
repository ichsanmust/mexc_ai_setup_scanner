"""BTC Desk TSMOM harian: skor, vol targeting, pita rebalance, biaya, funding, drift eksposur."""

import math

from app.core import btc_tsmom as ts

DAY = 86400
T0 = 1_767_225_600  # 2026-01-01 00:00 UTC (Kamis)


def candles(closes, t0=T0):
    return [{"time": t0 + i * DAY, "open": c, "high": c, "low": c, "close": float(c)} for i, c in enumerate(closes)]


def zigzag_up(n, start=100.0, drift=0.01, amp=0.02):
    """Naik rata-rata `drift` per hari dengan goyangan ±amp supaya vol > 0."""
    out, p = [], start
    for i in range(n):
        p *= 1.0 + drift + (amp if i % 2 else -amp)
        out.append(p)
    return out


def test_score_ensemble_and_modes():
    closes = [100.0] * 121
    closes[-1] = 110.0  # naik vs 20/60/120 hari lalu
    assert ts.score_at(closes, 120, (20, 60, 120), "long_short") == 1.0
    closes[100] = 120.0  # 20 hari lalu lebih tinggi → satu suara turun
    assert math.isclose(ts.score_at(closes, 120, (20, 60, 120), "long_short"), 1 / 3)
    down = [100.0] * 121
    down[-1] = 90.0
    assert ts.score_at(down, 120, (20, 60, 120), "long_short") == -1.0
    assert ts.score_at(down, 120, (20, 60, 120), "long_flat") == 0.0
    assert ts.score_at(down, 50, (20, 60, 120), "long_short") is None
    assert ts.score_at(down, 0, (20, 60, 120), "always_long") == 1.0


def test_vol_target_and_leverage_cap():
    closes = zigzag_up(200)
    p = {**ts.DEFAULT_PARAMS, "lookbacks": (20,), "target_vol": 0.40, "max_lev": 2.0}
    v = ts.realized_vol(closes, 150, 30)
    assert v > 0
    assert math.isclose(ts.target_exposure(closes, 150, p), min(2.0, 0.40 / v))
    calm = [100.0 * (1.0001 ** i) * (1.0 + (0.0001 if i % 2 else 0)) for i in range(200)]
    assert ts.target_exposure(calm, 150, p) == 2.0  # vol sangat kecil → dibatasi max_lev


def test_band_rule():
    assert not ts.needs_trade(1.0, 1.2, 0.25)  # 0.2 <= 0.25 x 1.2
    assert ts.needs_trade(1.0, 1.5, 0.25)
    assert ts.needs_trade(0.5, -0.5, 0.25)  # balik arah selalu
    assert ts.needs_trade(0.5, 0.0, 0.25)  # ke flat selalu
    assert not ts.needs_trade(0.0, 0.0, 0.25)


def test_no_position_during_warmup_and_entry_cost():
    closes = zigzag_up(160)
    d = candles(closes)
    p = {"lookbacks": (20,), "vol_days": 30, "mode": "long_short"}
    rows = ts.run_tsmom(d, d[0]["time"], d[-1]["time"] + DAY, p)
    # hari ber-return pertama = candle 1; sebelum indeks 30 (vol) belum ada posisi
    assert all(r["exp"] == 0.0 for r in rows[:30])
    first = next(r for r in rows if r["exp"] != 0.0)
    assert first["turnover"] > 0
    assert math.isclose(first["cost"], first["turnover"] * 0.0005)
    assert math.isclose(first["ret"], first["gross"] - first["cost"] - first["funding"])


def test_gross_return_and_drift():
    # posisi 1x long, harga naik 10% → gross 10%; eksposur berjalan tetap 1 bila ret = price_ret
    d = candles([100, 100, 110, 121])
    p = {"mode": "always_long", "vol_days": 2, "target_vol": 1e9, "max_lev": 1.0, "taker_fee_pct": 0.0,
         "slippage_pct": 0.0}
    rows = ts.run_tsmom(d, d[0]["time"], d[-1]["time"] + DAY, p)
    r = [x for x in rows if x["exp"] != 0.0]
    assert r and math.isclose(r[0]["gross"], 0.10)
    assert math.isclose(r[0]["exp"], 1.0)


def test_funding_long_pays_short_receives():
    closes = [100.0] * 5
    closes[2] = 100.0001  # vol > 0
    d = candles(closes)
    # funding 0.01% tiap 8 jam selama hari ber-return ke-4 (close candle 2 → close candle 3)
    day_start = d[3]["time"]
    funding = [(day_start + h * 3600, 0.0001) for h in (8, 16, 24)]
    base = {"vol_days": 2, "target_vol": 1e9, "max_lev": 1.0, "taker_fee_pct": 0.0, "slippage_pct": 0.0}
    long_rows = ts.run_tsmom(d, d[0]["time"], d[-1]["time"] + DAY, {**base, "mode": "always_long"}, funding)
    day = next(r for r in long_rows if r["ts"] == day_start)
    assert math.isclose(day["funding"], day["exp"] * 0.0003)
    assert day["funding"] > 0  # long membayar


def test_weekly_trades_only_on_sunday_close():
    closes = zigzag_up(120)
    d = candles(closes)
    p = {"lookbacks": (20,), "vol_days": 30, "rebalance": "weekly"}
    rows = ts.run_tsmom(d, d[0]["time"], d[-1]["time"] + DAY, p)
    from datetime import datetime, timezone
    for r in rows:
        if r["turnover"] > 0:
            assert datetime.fromtimestamp(r["ts"], tz=timezone.utc).weekday() == 0  # hari ber-return = Senin


def test_summarize_and_correlation():
    rows = [{"ts": T0 + i * DAY, "ret": 0.01 if i % 2 else -0.005, "cost": 0.0, "funding": 0.0, "turnover": 0.0,
             "exp": 1.0} for i in range(365)]
    s = ts.summarize(rows)
    assert s["sharpe"] > 0 and s["max_dd"] <= 0 and s["n_days"] == 365
    assert math.isclose(ts.correlation([1, 2, 3, 4], [2, 4, 6, 8]), 1.0)
    assert ts.correlation([1, 1, 1], [1, 2, 3]) is None
