"""BTC Desk T2: premium ekstrem contrarian — persentil bergulir, episode, konfirmasi, SL/TP."""

from app.core import btc_basis as bt

T0 = 1_780_000_000 - (1_780_000_000 % 3600)
P = {"q": 97.5, "confirm": False, "sl_atr": 1.0, "tp_r": 2.0, "max_hours": 48}


def bar(t, o, h, l, c):
    return {"time": int(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": 1.0}


def hourly(n=40):
    # 1h datar 99–101 (ATR 2), close 100.
    return [bar(T0 + i * 3600, 100, 101, 99, 100) for i in range(n)]


def flat5(start, n, price=100.0):
    return [bar(start + i * 300, price, price + 0.2, price - 0.2, price) for i in range(n)]


def test_percentile_ranks_rolling_window():
    prem = [(i, float(v)) for i, v in enumerate([1, 2, 3, 4, 5, 6])]
    r = bt.percentile_ranks(prem, 4)
    assert set(r) == {3, 4, 5}
    assert r[5] == 87.5  # 6 adalah tertinggi dari [3,4,5,6] → (3 + 0.5) / 4
    assert bt.percentile_ranks([(0, 1.0), (1, 1.0)], 2)[1] == 50.0


def test_short_on_extreme_premium_hits_target_once_per_episode():
    c1h = hourly()
    sig_open = T0 + 30 * 3600  # candle 1h ke-30 ditutup di T0 + 31h
    entry_ts = sig_open + 3600
    ranks = {T0 + i * 3600: 50.0 for i in range(40)}
    ranks[sig_open] = 99.0
    ranks[sig_open + 3600] = 99.0  # masih episode yang sama → tidak ada trade kedua
    c5 = flat5(entry_ts, 3) + [bar(entry_ts + 900, 100, 100.1, 95.9, 96.2)] + flat5(entry_ts + 1200, 30, 96.0)
    trades = bt.run_basis(c5, c1h, ranks, T0 + 20 * 3600, T0 + 40 * 3600, P)
    assert len(trades) == 1
    tr = trades[0]
    assert tr["side"] == "SHORT" and tr["entry"] == 100.0 and tr["sl"] == 102.0 and tr["tp"] == 96.0
    assert tr["outcome"] == "TP" and tr["r_gross"] == 2.0 and tr["filled_ts"] == entry_ts


def test_confirmation_required_and_episode_reset_allows_new_trade():
    c1h = hourly()
    sig_open = T0 + 30 * 3600
    ranks = {T0 + i * 3600: 50.0 for i in range(40)}
    ranks[sig_open] = 99.0
    c5 = flat5(sig_open + 3600, 12 * 6)
    # Dengan konfirmasi: close 100 tidak di bawah low 99 candle sebelumnya → tidak ada trade.
    assert bt.run_basis(c5, c1h, ranks, T0, T0 + 40 * 3600, {**P, "confirm": True}) == []
    # Candle sinyal ditutup di bawah low sebelumnya → terkonfirmasi.
    c1h_conf = hourly()
    c1h_conf[30] = bar(sig_open, 100, 100.5, 98.5, 98.8)
    (tr,) = bt.run_basis(c5, c1h_conf, ranks, T0, T0 + 40 * 3600, {**P, "confirm": True, "max_hours": 1})
    assert tr["side"] == "SHORT" and tr["entry"] == 98.8 and tr["outcome"] in ("TIME", "SL")
    # Episode selesai (persentil < 90) lalu ekstrem lagi → boleh trade baru.
    ranks2 = dict(ranks)
    ranks2[sig_open + 3 * 3600] = 99.0
    trades = bt.run_basis(c5, c1h, ranks2, T0, T0 + 40 * 3600, {**P, "max_hours": 1})
    assert [t["filled_ts"] for t in trades] == [sig_open + 3600, sig_open + 4 * 3600]


def test_long_on_negative_extreme_stops_out():
    c1h = hourly()
    sig_open = T0 + 30 * 3600
    ranks = {T0 + i * 3600: 50.0 for i in range(40)}
    ranks[sig_open] = 1.0
    c5 = [bar(sig_open + 3600, 100, 100.3, 97.5, 97.8)]
    (tr,) = bt.run_basis(c5, c1h, ranks, T0, T0 + 40 * 3600, P)
    assert tr["side"] == "LONG" and tr["outcome"] == "SL" and tr["r_gross"] == -1.0
    assert tr["r_net"] < -1.0
