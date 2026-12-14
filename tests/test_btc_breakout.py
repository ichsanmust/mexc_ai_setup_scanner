"""BTC Desk T1: breakout Donchian dengan R:R tetap — isi order stop, SL/TP, batas waktu, biaya & funding."""

from app.core import btc_breakout as bb

T0 = 1_780_000_000 - (1_780_000_000 % 3600)
P = {"tf": "1h", "channel": 3, "sl_atr": 1.0, "tp_r": 3.0, "max_hours": 24}


def bar(t, o, h, l, c):
    return {"time": int(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": 1.0}


def sig_candles(n=20, price=100.0, half=1.0):
    # Candle 1h datar: high 101, low 99 → ATR = 2, kanal 99–101.
    return [bar(T0 + i * 3600, price, price + half, price - half, price) for i in range(n)]


def five_min(start, rows):
    return [bar(start + i * 300, *r) for i, r in enumerate(rows)]


START = T0 + 20 * 3600  # semua candle sinyal di atas sudah tertutup


def run(c5, **kw):
    return bb.run_breakout(c5, sig_candles(), START, START + 10 * 86400, {**P, **kw.pop("params", {})}, **kw)


def test_long_breakout_fills_at_channel_and_hits_target():
    c5 = five_min(START, [
        (100, 100.5, 99.5, 100.2),  # di dalam kanal
        (100.2, 101.5, 100.1, 101.4),  # tembus 101 → long di 101, risiko 2, SL 99, TP 107
        (101.4, 104, 101, 103.8),
        (103.8, 107.2, 103.5, 107),  # TP
    ])
    (tr,) = run(c5)
    assert tr["side"] == "LONG" and tr["entry"] == 101.0 and tr["sl"] == 99.0 and tr["tp"] == 107.0
    assert tr["outcome"] == "TP" and tr["r_gross"] == 3.0
    # entry taker 0.05% dari 101 dibagi risiko 2; TP maker 0%
    assert abs(tr["fee_r"] - 0.0005 * 101 / 2) < 0.001
    assert tr["r_net"] == round(3.0 - tr["fee_r"], 3)


def test_short_breakout_with_gap_fills_at_open_and_stops_out():
    c5 = five_min(START, [
        (98.5, 98.8, 98.0, 98.2),  # gap di bawah kanal → isi di open 98.5, SL 100.5
        (98.2, 100.7, 98.1, 100.6),  # SL
    ])
    (tr,) = run(c5)
    assert tr["side"] == "SHORT" and tr["entry"] == 98.5 and tr["outcome"] == "SL"
    assert tr["r_gross"] == -1.0


def test_fill_bar_checks_only_stop():
    # SL 0.5 x ATR (risiko 1, SL 100): candle pengisian turun ke 99.9 → SL langsung, walau TP tak relevan.
    (tr,) = run(five_min(START, [(100, 101.2, 99.9, 99.95)]), params={"sl_atr": 0.5})
    assert tr["outcome"] == "SL" and tr["entry"] == 101.0 and tr["exit_price"] == 100.0


def test_both_sides_touched_means_no_fill():
    trades = run(five_min(START, [(100, 102, 98, 100)] + [(100, 100.4, 99.6, 100)] * 5))
    assert trades == []


def test_time_stop_and_funding_cost():
    rows = [(100.2, 101.5, 100.1, 101.4)] + [(102, 102.5, 101.5, 102)] * 300
    funding = [(START + 3600 * h, 0.0001) for h in (8, 16, 24, 32)]
    (tr,) = run(five_min(START, rows), funding=funding)
    assert tr["outcome"] == "TIME" and tr["hours"] == 24.0
    # Tiga event funding (8, 16, 24 jam) selama 24 jam posisi long: 3 x 0.01% x 101 / 2
    assert abs(tr["funding_r"] - 3 * 0.0001 * 101 / 2) < 0.001
    assert tr["r_net"] < tr["r_gross"] - tr["fee_r"]


def test_no_entries_outside_period_and_rearm_after_exit():
    rows = [(100.2, 101.5, 100.1, 101.4), (101.4, 101.5, 98.5, 98.9)]  # long → SL
    rows += [(98.9, 99.5, 98.6, 99)] * 30  # flat; kanal baru belum dipasang sampai close candle 1h berikutnya
    trades = run(five_min(START, rows))
    assert len(trades) == 1
    assert bb.run_breakout(five_min(START, rows), sig_candles(), START + 86400, START + 2 * 86400, P) == []
