"""Paper forward T1 / T1+ADX: state akhir mesin, paritas jurnal vs backtest, siklus & API."""

import asyncio
from datetime import datetime, timezone

from app.core import btc_breakout as bb
from app.core import btc_t1_paper as t1p
from app.models import BtcPlaybookCandidate

H4 = 14400
T0 = 1_780_000_000 - (1_780_000_000 % H4)
N4 = 80
START = T0 + N4 * H4  # semua candle 4h di bawah sudah tertutup


def bar(t, o, h, l, c):
    return {"time": int(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": 1.0}


def c4h_flat():
    # Kanal 55 = 99–101, ATR 2 → risiko 2 x 2 = 4. Candle datar → ADX tidak terbentuk → T1A tidak memasang order.
    return [bar(T0 + i * H4, 100, 101, 99, 100) for i in range(N4)]


def five_min(rows, start=START):
    return [bar(start + i * 300, *r) for i, r in enumerate(rows)]


ROWS = [
    (100, 100.5, 99.5, 100.2),
    (100.2, 101.5, 100.1, 101.4),  # tembus 101 → LONG 101, SL 97, TP 121
    (101.4, 104, 101, 103.8),
    (103.8, 110, 103.5, 109),
    (109, 121.5, 108, 121),  # TP
    (121, 122, 120, 121),
]
FUNDING = [(START + 600, 0.0001)]  # long bayar funding positif selama posisi


def test_engine_state_reports_armed_and_open():
    st = {}
    bb.run_breakout(five_min(ROWS[:1]), c4h_flat(), START, t1p.FAR_FUTURE, t1p.variant_params("T1"), [], state=st)
    assert st["open"] is None and st["armed"] == {"long_stop": 101.0, "short_stop": 99.0, "risk": 4.0}
    assert st["last_sig_ts"] == T0 + (N4 - 1) * H4

    st = {}
    bb.run_breakout(five_min(ROWS[:3]), c4h_flat(), START, t1p.FAR_FUTURE, t1p.variant_params("T1"), [], state=st)
    op = st["open"]
    assert op["side"] == "LONG" and op["entry"] == 101.0 and op["sl"] == 97.0 and op["tp"] == 121.0
    assert op["mark"] == 103.8 and abs(op["r_open"] - 0.7) < 1e-9 and st["armed"] is None

    st = {}
    bb.run_breakout(five_min(ROWS[:1]), c4h_flat(), START, t1p.FAR_FUTURE, t1p.variant_params("T1A"), [], state=st)
    assert st["armed"] is None  # ADX belum ≥ 20 → filter menahan kedua sisi


def test_journal_tracks_open_then_closed_with_backtest_parity(db_session):
    _, TestingSessionLocal, _ = db_session
    db = TestingSessionLocal()
    c4 = c4h_flat()

    res = t1p.sync_journal(db, t1p.simulate(five_min(ROWS[:3]), c4, FUNDING, START))
    assert res["new"] == [f"T1:{START + 300}:LONG"] and res["closed"] == [] and res["parity_issues"] == []
    row = db.query(BtcPlaybookCandidate).filter_by(source="PAPER").one()
    assert row.playbook == "T1" and row.status == "OPEN" and float(row.entry) == 101.0 and float(row.tp2) == 121.0
    assert float(row.mfe_r) == 0.7

    full = five_min(ROWS)
    res = t1p.sync_journal(db, t1p.simulate(full, c4, FUNDING, START))
    assert res["new"] == [] and res["closed"] == [f"T1:{START + 300}:LONG"] and res["parity_issues"] == []
    db.refresh(row)
    (expected,) = bb.run_breakout(full, c4, START, t1p.FAR_FUTURE, t1p.variant_params("T1"), FUNDING)
    assert row.status == "CLOSED" and row.outcome == "TP" == expected["outcome"]
    assert float(row.r_net) == expected["r_net"] and expected["funding_r"] > 0
    assert db.query(BtcPlaybookCandidate).filter_by(source="PAPER").count() == 1  # T1A tidak trade

    # Idempoten: putar ulang tanpa perubahan.
    res = t1p.sync_journal(db, t1p.simulate(full, c4, FUNDING, START))
    assert res == {"new": [], "closed": [], "parity_issues": []}

    # Jurnal yang berbeda dari hasil ulang dilaporkan, tidak ditimpa.
    row.r_net = 1.0
    db.commit()
    res = t1p.sync_journal(db, t1p.simulate(full, c4, FUNDING, START))
    assert len(res["parity_issues"]) == 1
    db.refresh(row)
    assert float(row.r_net) == 1.0
    db.close()


def test_equity_curve_compounds_risk_pct():
    trades = [{"detected_ts": 1, "exit_ts": 2, "r_net": 2.0}, {"detected_ts": 3, "exit_ts": 4, "r_net": -1.0}]
    assert t1p.equity_curve(trades, 1000.0, 1.0) == [{"ts": 2, "equity": 1020.0}, {"ts": 4, "equity": 1009.8}]


def _fake_refresh(c5, c4):
    async def fake(rt_cfg, start_ts, now_ts):
        return {"Min5": {int(c["time"]): c for c in c5}, "Hour4": {int(c["time"]): c for c in c4},
                "funding": dict(FUNDING)}
    return fake


def test_paper_cycle_locks_start_and_api(db_session, api_client, monkeypatch):
    _, TestingSessionLocal, _ = db_session
    db = TestingSessionLocal()
    monkeypatch.setattr(t1p, "refresh_data", _fake_refresh(five_min(ROWS), c4h_flat()))
    now = datetime.fromtimestamp(START + 2 * 3600, tz=timezone.utc)
    # START sudah kelipatan 5m → tanggal mulai dikunci tepat di START.
    monkeypatch.setattr(t1p, "ensure_start", lambda db_, now_ts: START)
    res = asyncio.run(t1p.run_paper_cycle(db, {"mexc_base_url": "x"}, now=now))
    assert len(res["closed"]) == 1 and res["status"]["gaps_5m"] == 0
    assert res["status"]["variants"]["T1"]["armed"] is None  # flat lagi: dipasang ulang di close 4h berikutnya
    db.close()

    sm = api_client.get("/api/btc/t1-paper/summary").json()
    t1 = sm["variants"]["T1"]
    assert sm["enabled"] is True and t1["stats"]["n"] == 1 and t1["equity"] > 1000.0
    assert t1["evaluation"] == {"min_trades": 30, "min_pf": 1.1, "ready": False, "passed": False}
    assert sm["variants"]["T1A"]["stats"]["n"] == 0
    items = api_client.get("/api/btc/t1-paper/trades?variant=T1").json()["items"]
    assert items[0]["outcome"] == "TP" and items[0]["funding_r"] > 0

    assert api_client.post("/api/btc/t1-paper/settings", json={"enabled": False}).json() == {"enabled": False}
    assert api_client.get("/api/btc/t1-paper/summary").json()["enabled"] is False


def test_ensure_start_is_locked_once(db_session):
    _, TestingSessionLocal, _ = db_session
    db = TestingSessionLocal()
    assert t1p.ensure_start(db, START + 123) == START  # dibulatkan ke close 5m
    assert t1p.paper_settings(db)["start_ts"] == START
    assert t1p.ensure_start(db, START + 99_999) == START  # tidak bergeser setelah dikunci
    db.close()
