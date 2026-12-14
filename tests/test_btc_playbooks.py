"""BTC Desk B2: Detektor Playbook P1–P3, pelacak kandidat di atas kertas, paritas live vs replay, jurnal & API."""

from datetime import datetime, timezone

from app.core import btc_journal as bj
from app.core import btc_playbooks as bp
from app.models import BtcPlaybookCandidate

T0 = int(datetime(2026, 6, 10, 0, 0, tzinfo=timezone.utc).timestamp())  # Rabu 00:00 UTC
# Skenario sintetis memakai parameter eksplisit agar tidak ikut berubah saat DEFAULT_PARAMS disetel ulang.
PARAMS = bp.merge_params(
    {
        "common": {"sl_min_pct": 0.1},
        "P1": {"trigger_tf": "5m", "vol_mult": 1.5, "sl_buffer_atr": 0.25, "tp1_r_fixed": None, "atr_floor_k": 0},
        "P2": {"tp_r": 3.0, "atr_floor_k": 0},
        "P3": {"max_box_atr": 2.5, "vol_mult": 1.5, "sl_box_frac": 0.35, "atr_floor_k": 0},
    }
)


def bar(t, o, h, l, c, v=10.0):
    return {"time": int(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": float(v)}


def flat(start, step, n, price=100_000.0, half_range=100.0, v=10.0):
    return [bar(start + i * step, price, price + half_range, price - half_range, price, v) for i in range(n)]


def regime(name="RANGE", levels=None, ts=None, htf_bias="NEUTRAL"):
    return {
        "ts": ts or 0,
        "regime": name,
        "bias": "NEUTRAL",
        "htf_bias": htf_bias,
        "session": {"key": "ASIA"},
        "levels": [{"key": k, "price": v} for k, v in (levels or {}).items()],
    }


# ---------------------------------------------------------------------------
# Skenario P1: sweep PDL lalu reclaim di candle 5m terakhir
# ---------------------------------------------------------------------------


def p1_scenario():
    """40 candle 5m datar di 100k, sweep PDL 99.900 dua candle sebelum akhir, reclaim di candle terakhir."""
    start = T0 + 4 * 3600
    c5 = flat(start, 300, 38, half_range=50.0)
    t = start + 38 * 300
    c5.append(bar(t, 100_000, 100_010, 99_850, 99_880, v=60))  # sweep: low di bawah PDL, close di bawah
    c5.append(bar(t + 300, 99_880, 99_970, 99_870, 99_960, v=20))  # reclaim
    now_ts = t + 600
    c15 = flat(now_ts - 40 * 900, 900, 40)  # ATR 15m = 200
    c1h = flat(now_ts - 80 * 3600, 3600, 80)
    reg = regime("RANGE", {"PDL": 99_900.0, "PDH": 101_000.0, "WEEK_OPEN": 100_400.0}, ts=now_ts - 300)
    return now_ts, c5, c15, c1h, reg


def ctx_of(now_ts, c5, c15, c1h, reg, history=None):
    return bp.DetectContext(now_ts=now_ts, c5=c5, c15=c15, c1h=c1h, regime=reg, regime_history=history or [])


def test_p1_detects_sweep_and_reclaim():
    now_ts, c5, c15, c1h, reg = p1_scenario()
    cands = bp.detect_p1(ctx_of(now_ts, c5, c15, c1h, reg), PARAMS, set())
    assert len(cands) == 1
    c = cands[0]
    assert c["playbook"] == "P1" and c["side"] == "LONG" and c["level_key"] == "PDL"
    assert c["entry_type"] == "LIMIT" and c["entry"] == 99_900.0  # limit di level yang di-reclaim
    assert c["valid_until"] == now_ts + 4 * 900
    assert c["sl"] == 99_800.0  # low sweep 99.850 - 0.25 x ATR 200
    assert c["tp2"] == 101_000.0  # sisi seberang range = PDH
    assert c["tp1"] == 100_450.0  # tengah PDL–PDH (>= 1R)
    # Batas SL k x ATR 1h (ATR 1h = 200): SL struktur 100 dilebarkan ke 1.0 x 200.
    floored = bp.detect_p1(ctx_of(now_ts, c5, c15, c1h, reg), bp.merge_params({**PARAMS, "P1": {**PARAMS["P1"], "atr_floor_k": 1.0}}), set())
    assert floored[0]["sl"] == 99_700.0
    assert c["dedupe_key"].startswith("P1:2026-06-10:PDL:LONG")


def test_p1_respects_regime_dedupe_and_fresh_reclaim():
    now_ts, c5, c15, c1h, reg = p1_scenario()
    # Regime SHOCK: semua detektor diam.
    assert bp.detect_all(ctx_of(now_ts, c5, c15, c1h, {**reg, "regime": "SHOCK"}), PARAMS) == []
    # TREND_DOWN: P1 hanya SHORT, jadi sweep PDL (LONG) tidak dicatat.
    assert bp.detect_p1(ctx_of(now_ts, c5, c15, c1h, {**reg, "regime": "TREND_DOWN"}), PARAMS, set()) == []
    # Level yang sama sudah dipakai hari ini.
    assert bp.detect_p1(ctx_of(now_ts, c5, c15, c1h, reg), PARAMS, {"P1:2026-06-10:PDL:LONG"}) == []
    # Reclaim sudah terjadi satu candle sebelumnya → candle berikutnya tidak memicu lagi.
    nxt = bar(now_ts, 99_960, 99_990, 99_940, 99_970)
    assert bp.detect_p1(ctx_of(now_ts + 300, c5 + [nxt], c15, c1h, reg), PARAMS, set()) == []
    # Volume sweep biasa (tidak di atas rata-rata) → tidak ada kandidat.
    quiet = [dict(c, volume=10.0) for c in c5]
    assert bp.detect_p1(ctx_of(now_ts, quiet, c15, c1h, reg), PARAMS, set()) == []


# ---------------------------------------------------------------------------
# P2: trend pullback
# ---------------------------------------------------------------------------


def p2_scenario():
    now_ts = T0 + 20 * 3600  # kelipatan 15m
    c1h = [bar(now_ts - (120 - i) * 3600, 90_000 + i * 80, 90_000 + i * 80 + 150, 90_000 + i * 80 - 150, 90_000 + i * 80 + 60)
           for i in range(120)]
    ema20 = bp.ema_last([c["close"] for c in c1h], 20)
    base = ema20 + 400
    c15 = flat(now_ts - 40 * 900, 900, 36, price=base, half_range=120.0)
    t = now_ts - 4 * 900
    c15.append(bar(t, base, base + 50, base - 200, base - 180))
    c15.append(bar(t + 900, base - 180, base - 150, ema20 + 50, ema20 + 120))  # menyentuh zona EMA20 1h
    c15.append(bar(t + 1800, ema20 + 120, ema20 + 200, ema20 + 60, ema20 + 150))
    c15.append(bar(t + 2700, ema20 + 150, ema20 + 420, ema20 + 140, ema20 + 400))  # pembalik: close > high sebelumnya
    reg = regime("TREND_UP", {"PDH": ema20 + 4_000}, ts=now_ts, htf_bias="BULLISH")
    return now_ts, c15, c1h, reg, ema20


def test_p2_detects_trend_pullback():
    now_ts, c15, c1h, reg, ema20 = p2_scenario()
    c5 = flat(now_ts - 30 * 300, 300, 30, price=ema20 + 400)
    cands = bp.detect_p2(ctx_of(now_ts, c5, c15, c1h, reg), PARAMS, set())
    assert len(cands) == 1
    c = cands[0]
    assert c["side"] == "LONG" and c["level_key"] == "EMA20_1H"
    last = c15[-1]
    assert abs(c["entry"] - (last["open"] + last["close"]) / 2) < 0.05  # limit di 50% badan candle pemicu
    risk = c["entry"] - c["sl"]
    assert abs(c["tp2"] - (c["entry"] + 3 * risk)) < 0.05
    # Bukan close 15m → tidak dievaluasi; HTF bearish → tidak searah.
    assert bp.detect_p2(ctx_of(now_ts + 300, c5, c15, c1h, reg), PARAMS, set()) == []
    assert bp.detect_p2(ctx_of(now_ts, c5, c15, c1h, {**reg, "htf_bias": "BEARISH"}), PARAMS, set()) == []
    # Level kunci berlawanan terlalu dekat (< 1.5R) → dibuang.
    near = {**reg, "levels": [{"key": "PDH", "price": c["entry"] + risk}]}
    assert bp.detect_p2(ctx_of(now_ts, c5, c15, c1h, near), PARAMS, set()) == []


# ---------------------------------------------------------------------------
# P3: squeeze breakout & retest
# ---------------------------------------------------------------------------


def p3_scenario():
    start = T0
    c15 = flat(start, 900, 40, half_range=200.0)  # box 99.800–100.200, ATR 400
    tb = start + 40 * 900
    c15.append(bar(tb, 100_150, 100_750, 100_100, 100_700, v=60))  # breakout bervolume
    now_ts = tb + 900
    c5 = flat(now_ts - 30 * 300, 300, 30, price=100_600, half_range=60.0)
    c1h = flat(now_ts - 80 * 3600, 3600, 80)
    history = [(tb - 1800, "SQUEEZE"), (tb, "SQUEEZE")]
    reg = regime("MIXED", ts=tb)
    return now_ts, c5, c15, c1h, reg, history


def test_p3_detects_breakout_with_limit_at_box_edge():
    now_ts, c5, c15, c1h, reg, hist = p3_scenario()
    cands = bp.detect_p3(ctx_of(now_ts, c5, c15, c1h, reg, hist), PARAMS, set())
    assert len(cands) == 1
    c = cands[0]
    assert c["side"] == "LONG" and c["entry"] == 100_240.0  # tepi box 100.200 + 0.1 x ATR 400
    assert c["sl"] == 100_060.0  # tepi box - 0.35 x 400
    assert c["valid_until"] == now_ts + 8 * 900
    # Sumber squeeze = regime: tanpa SQUEEZE sebelum breakout → tidak ada kandidat.
    assert bp.detect_p3(ctx_of(now_ts, c5, c15, c1h, reg, [(0, "RANGE")]), PARAMS, set()) == []
    # Sumber squeeze = box: cukup box sempit.
    box_params = bp.merge_params({**PARAMS, "P3": {**PARAMS["P3"], "squeeze_source": "box"}})
    assert len(bp.detect_p3(ctx_of(now_ts, c5, c15, c1h, reg, [(0, "RANGE")]), box_params, set())) == 1
    # Bukan close 15m → tidak dievaluasi.
    assert bp.detect_p3(ctx_of(now_ts + 300, c5, c15, c1h, reg, hist), PARAMS, set()) == []


# ---------------------------------------------------------------------------
# Pelacak
# ---------------------------------------------------------------------------


def cand(playbook="P1", side="LONG", entry=100.0, sl=99.0, tp1=None, tp2=103.0, ts=T0, atr=1.0):
    return {"playbook": playbook, "side": side, "entry": entry, "sl": sl, "tp1": tp1, "tp2": tp2,
            "detected_ts": ts, "meta": {"atr15": atr}}


def run(c, bars):
    st = bp.new_track_state(c)
    for b in bars:
        res = bp.advance_candidate(c, st, b, PARAMS)
        if res:
            return res, st
    return None, st


def test_tracker_sl_first_when_same_bar_touches_both():
    res, _ = run(cand(), [bar(T0, 100, 103.5, 98.9, 101)])
    assert res["outcome"] == "SL" and res["r_gross"] == -1.0 and res["r_net"] < -1.0


def test_tracker_partial_tp1_then_breakeven():
    c = cand(tp1=101.0, tp2=103.0)
    res, st = run(c, [bar(T0, 100, 101.2, 99.5, 100.8), bar(T0 + 300, 100.8, 100.9, 99.9, 100.2)])
    assert st["partial"] and res["outcome"] == "TP1_BE"
    assert res["r_gross"] == 0.5


def test_tracker_full_target_and_short_side():
    res, _ = run(cand(side="SHORT", entry=100.0, sl=101.0, tp2=97.0), [bar(T0, 100, 100.5, 99, 99.2), bar(T0 + 300, 99.2, 99.4, 96.8, 97.1)])
    assert res["outcome"] == "TP" and res["r_gross"] == 3.0 and 2.9 < res["r_net"] < 3.0


def test_tracker_p2_locks_profit_then_trails():
    c = cand(playbook="P2", tp2=103.0)
    bars = [bar(T0, 100, 101.6, 99.8, 101.5), bar(T0 + 300, 101.5, 101.6, 100.4, 100.45)]
    res, st = run(c, bars)
    assert res["outcome"] == "TRAIL" and res["r_gross"] == 0.5  # SL dikunci ke +0.5R setelah MFE 1.5R


def test_tracker_time_stop():
    c = cand(playbook="P1", tp2=110.0)
    bars = [bar(T0 + i * 300, 100, 100.3, 99.7, 100.1) for i in range(8 * 12)]
    res, _ = run(c, bars)
    assert res["outcome"] == "TIME" and res["exit_ts"] == T0 + 8 * 3600


def lim(**kw):
    c = cand(**kw)
    c.update({"entry_type": "LIMIT", "valid_until": c["detected_ts"] + 3600})
    return c


def test_limit_fills_only_on_penetration_then_hits_target():
    c = lim(tp2=103.0)
    touch = bar(T0, 100.5, 100.8, 100.0, 100.6)  # menyentuh 100 tanpa menembus → belum terisi
    fill = bar(T0 + 300, 100.6, 100.7, 99.9, 100.4)
    run_up = bar(T0 + 600, 100.4, 103.2, 100.3, 103.0)
    res, st = run(c, [touch, fill, run_up])
    assert st["filled_ts"] == T0 + 300
    assert res["outcome"] == "TP" and res["r_gross"] == 3.0
    assert res["r_net"] == 3.0  # entry limit & TP = maker 0%


def test_limit_no_fill_on_expiry_or_target_first():
    res, _ = run(lim(), [bar(T0 + i * 300, 100.5, 100.9, 100.2, 100.6) for i in range(13)])
    assert res["outcome"] == "NO_FILL" and res["no_fill_reason"] == "EXPIRED" and res["r_net"] is None
    res, _ = run(lim(tp2=102.0), [bar(T0, 100.5, 102.1, 100.2, 101.9)])
    assert res["outcome"] == "NO_FILL" and res["no_fill_reason"] == "TARGET_FIRST"


def test_limit_fill_bar_checks_only_stop():
    # Candle pengisian menyentuh SL dan target sekaligus → SL (urutan harga tidak diketahui).
    res, _ = run(lim(tp2=101.0), [bar(T0, 100.5, 101.5, 98.9, 100.2)])
    assert res["outcome"] == "SL" and res["r_gross"] == -1.0
    # Hanya biaya keluar taker (0.05%) karena entry limit.
    assert abs(res["r_net"] - (-1.0 - 0.0005 * 99.0)) < 0.002
    rows = [res, {"outcome": "NO_FILL", "r_net": None, "detected_ts": T0}]
    s = bp.summarize([{**res, "detected_ts": T0}] + rows[1:])
    assert s["n"] == 1 and s["no_fill"] == 1 and s["fill_rate"] == 50.0 and s["open"] == 0


def test_summary_and_b3_brakes():
    rows = [
        {"playbook": "P1", "detected_ts": T0 + i * 600, "exit_ts": T0 + i * 600 + 300, "r_net": r, "outcome": "SL" if r < 0 else "TP"}
        for i, r in enumerate([-1, -1, -1, -1, 2])
    ]
    s = bp.summarize(rows, days=1)
    assert s["n"] == 5 and s["win_rate"] == 20.0 and s["pf"] == 0.5 and s["max_losing_streak"] == 4 and s["max_dd_r"] == -4
    # Cooldown 45 menit setelah SL menahan kandidat berikutnya yang terlalu dekat.
    assert len(bp.apply_b3_brakes(rows)) < 5


# ---------------------------------------------------------------------------
# Paritas live vs replay + jurnal
# ---------------------------------------------------------------------------


def test_live_tick_matches_replay_and_tracks_to_close(db_session):
    db, _, _ = db_session
    now_ts, c5, c15, c1h, reg = p1_scenario()
    reg = {**reg, "ts": now_ts - 300}
    replay_rows = bp.run_replay(c5, c15, c1h, [reg], now_ts - 300, now_ts + 1, PARAMS, ("P1",))
    assert len(replay_rows) == 1

    now = datetime.fromtimestamp(now_ts + 20, tz=timezone.utc)
    res = bj.process_live_tick(db, {"Min5": c5, "Min15": c15, "Min60": c1h}, now=now, regime=reg, params=PARAMS, playbooks=("P1",))
    assert len(res["new"]) == 1
    row = db.query(BtcPlaybookCandidate).one()
    assert (float(row.entry), float(row.sl), float(row.tp2)) == (
        replay_rows[0]["entry"], replay_rows[0]["sl"], replay_rows[0]["tp2"]
    )
    assert row.status == "PENDING" and row.source == "LIVE"

    # Tick berikutnya: limit terisi dan SL tersentuh di candle yang sama → ditutup; tidak ada duplikat.
    c5b = c5 + [bar(now_ts, 99_960, 99_970, 99_700, 99_750)]
    res2 = bj.process_live_tick(db, {"Min5": c5b, "Min15": c15, "Min60": c1h},
                                now=datetime.fromtimestamp(now_ts + 320, tz=timezone.utc), regime=reg, params=PARAMS, playbooks=("P1",))
    db.refresh(row)
    assert row.status == "CLOSED" and row.outcome == "SL" and float(row.r_net) < -1.0
    assert len(res2["closed"]) == 1 and res2["new"] == []
    assert db.query(BtcPlaybookCandidate).count() == 1


def test_save_replay_run_and_api(db_session, api_client):
    _, TestingSessionLocal, _ = db_session
    db = TestingSessionLocal()
    rows = [
        {**cand(), "dedupe_key": "P1:x", "regime": "RANGE", "session_key": "ASIA", "level_key": "PDL",
         "outcome": "TP", "r_net": 2.9, "exit_ts": T0 + 900, "exit_price": 103.0, "mfe_r": 3.0, "mae_r": -0.2, "bars_held": 3},
    ]
    run_row = bj.save_replay_run(db, sample="IN", period_start="2026-01-01", period_end="2026-01-11",
                                 params=PARAMS, rows=rows, notes="test")
    assert run_row.summary["playbooks"]["P1"]["n"] == 1
    db.close()

    resp = api_client.get("/api/btc/playbooks/summary")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["replay_runs"][0]["sample"] == "IN" and set(body["playbooks"]) == {"P1", "P2", "P3"}
    resp = api_client.get(f"/api/btc/playbooks/candidates?source=REPLAY&run_id={run_row.id}")
    assert resp.json()["total"] == 1 and resp.json()["items"][0]["outcome"] == "TP"
    assert api_client.get("/api/btc/playbooks/candidates?source=REPLAY").status_code == 422
    assert api_client.post("/api/btc/playbooks/settings", json={"enabled": False}).json() == {"enabled": False}
    assert api_client.get("/api/btc/playbooks/summary").json()["enabled"] is False


def test_p1_trigger_15m_only_on_15m_close():
    now_ts, c5, c15, c1h, reg = p1_scenario()
    params15 = bp.merge_params({"P1": {"trigger_tf": "15m"}})
    assert now_ts % 900 != 0
    assert bp.detect_p1(ctx_of(now_ts, c5, c15, c1h, reg), params15, set()) == []


def test_default_params_version_is_stable():
    assert bp.param_version(bp.DEFAULT_PARAMS) == bp.param_version(bp.merge_params())
    assert set(bp.PLAYBOOK_STATUS) == set(bp.PLAYBOOKS)
    assert "P1" not in bp.LIVE_PLAYBOOKS  # P1 diparkir dari loop live
