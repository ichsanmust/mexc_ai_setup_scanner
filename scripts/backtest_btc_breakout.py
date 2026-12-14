"""Backtest BTC Desk T1 "Breakout R:R Tinggi" (app/core/btc_breakout.py). Riset saja.

Protokol (ditetapkan sebelum melihat hasil, docs/btc_desk_plan.md §7.5):
  1. `grid`  : 16 kombinasi di DEV = Binance 2020-02 → 2023-12. Kombinasi lolos bila PF > 1 di ≥ 3 dari 4 tahun
               DAN semua tetangga grid (satu parameter diganti) PF total > 1. Dari yang lolos dipilih avg R tertinggi.
               Tidak ada yang lolos → T1 gagal, validasi tidak dijalankan.
  2. kunci parameter di LOCKED_PARAMS (app/core/btc_breakout.py), lalu `run --sample VAL` SEKALI
     (Binance 2024-01 → 2025-11). Lolos bila PF ≥ 1.2 dan tidak ada satu tahun yang > 50% total R.
  3. `run --sample MEXC` (MEXC 2026) sebagai uji tambahan.

    .venv/bin/python -m scripts.backtest_btc_breakout funding     # unduh funding rate Binance (sekali)
    .venv/bin/python -m scripts.backtest_btc_breakout grid --workers 8
    .venv/bin/python -m scripts.backtest_btc_breakout run --sample VAL

Butuh cache candle dari `scripts.replay_btc_playbooks --source binance fetch` (dan `fetch` MEXC untuk sampel MEXC).
Funding MEXC 2026 didekati dengan funding Binance (arsip bulanan sampai bulan lalu).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import itertools
import json
import os
from typing import Any, Optional

from app.core import btc_breakout as bb
from app.core import btc_playbooks as bp
from scripts import replay_btc_playbooks as rp

SAMPLES = {
    "DEV": ("binance", "2020-02-01", "2024-01-01"),
    "VAL": ("binance", "2024-01-01", "2025-12-01"),
    "MEXC": ("mexc", "2026-01-01", "2026-12-14"),
}
GRID: dict[str, list[Any]] = {"tf": ["1h", "4h"], "channel": [20, 55], "sl_atr": [1.0, 2.0], "tp_r": [3.0, 5.0]}
TF_IV = {"1h": "Min60", "4h": "Hour4"}
FUNDING_PATH = rp.SOURCES["binance"]["dir"] / "BTCUSDT_funding.json.gz"


def cmd_funding(args: argparse.Namespace) -> None:
    import csv
    import io
    import ssl
    import urllib.request
    import zipfile

    import certifi

    ctx = ssl.create_default_context(cafile=certifi.where())
    months = []
    y, m = 2020, 1
    while (y, m) <= (int(args.until[:4]), int(args.until[5:7])):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    rows: dict[int, float] = {}
    for ym in months:
        url = f"https://data.binance.vision/data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-{ym}.zip"
        try:
            with urllib.request.urlopen(url, timeout=60, context=ctx) as resp:
                raw = resp.read()
        except Exception as exc:  # noqa: BLE001
            print(f"  lewati {ym}: {exc}")
            continue
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for name in zf.namelist():
                with zf.open(name) as fh:
                    for r in csv.reader(io.TextIOWrapper(fh)):
                        if r and r[0].strip().isdigit():
                            ts = int(r[0]) // 1000
                            rows[ts - ts % 60] = float(r[2])
    out = sorted(rows.items())
    FUNDING_PATH.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(FUNDING_PATH, "wt") as fh:
        json.dump(out, fh)
    print(f"Tersimpan {len(out)} event funding {rp._iso(out[0][0])} → {rp._iso(out[-1][0])}, "
          f"rata-rata {sum(r for _, r in out) / len(out) * 100:.4f}% per event")


def load_funding() -> list[tuple[int, float]]:
    if not FUNDING_PATH.exists():
        raise SystemExit("Funding belum ada. Jalankan `funding` dulu.")
    with gzip.open(FUNDING_PATH, "rt") as fh:
        return [(int(t), float(r)) for t, r in json.load(fh)]


_D: dict[str, Any] = {}


def _load(source: str) -> dict[str, Any]:
    if _D.get("source") != source:
        rp._apply_source(source)
        _D.clear()
        _D.update({"source": source, "Min5": rp.load_candles("Min5"), "Min60": rp.load_candles("Min60"),
                   "Hour4": rp.load_candles("Hour4"), "funding": load_funding()})
    return _D


def backtest(sample: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    source, start, end = SAMPLES[sample]
    d = _load(source)
    return bb.run_breakout(d["Min5"], d[TF_IV[params["tf"]]], rp._ts(start), rp._ts(end), params, d["funding"])


def _job(combo: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
    trades = backtest("DEV", {**bb.DEFAULT_PARAMS, **combo})
    return combo, bp.summarize(trades), {y: bp.summarize(t) for y, t in sorted(bb.yearly(trades).items())}


def _key(c: dict[str, Any]) -> str:
    return json.dumps(c, sort_keys=True)


def cmd_grid(args: argparse.Namespace) -> None:
    keys = list(GRID)
    combos = [dict(zip(keys, v)) for v in itertools.product(*(GRID[k] for k in keys))]
    print(f"Grid T1 di DEV {SAMPLES['DEV'][1]} → {SAMPLES['DEV'][2]}: {len(combos)} kombinasi")
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        res = list(ex.map(_job, combos))
    pf = {_key(c): (s["pf"] or 0) for c, s, _ in res}
    rows = []
    for c, s, ys in res:
        nbrs = [{**c, k: v} for k in keys for v in GRID[k] if v != c[k]]
        nb_min = min(pf[_key(n)] for n in nbrs)
        good_years = sum(1 for y in ys.values() if (y["pf"] or 0) > 1.0)
        ok = good_years >= 3 and nb_min > 1.0
        rows.append((c, s, ys, nb_min, good_years, ok))
    rows.sort(key=lambda r: -(r[1]["avg_r"] or -9))
    print(f"{'kombinasi':40}{'n':>5}{'/hari':>6}{'WR%':>6}{'avgR':>7}{'PF':>6}{'maxDD':>7}{'streak':>7}  PF per tahun        tetangga  lolos")
    days = (rp._ts(SAMPLES['DEV'][2]) - rp._ts(SAMPLES['DEV'][1])) / 86400
    for c, s, ys, nb_min, gy, ok in rows:
        label = f"{c['tf']} ch{c['channel']} sl{c['sl_atr']} tp{c['tp_r']}"
        yrs = " ".join(f"{(y['pf'] or 0):.2f}" for y in ys.values())
        print(f"{label:40}{s['n']:>5}{s['n'] / days:>6.2f}{(s['win_rate'] or 0):>6.1f}{(s['avg_r'] or 0):>7.3f}{(s['pf'] or 0):>6.2f}"
              f"{s['max_dd_r']:>7.1f}{s['max_losing_streak']:>7}  {yrs:20}{nb_min:>8.2f}  {'YA' if ok else '-'}")
    winners = [r for r in rows if r[5]]
    if winners:
        best = winners[0][0]
        print(f"\nTerpilih (aturan pra-registrasi): {best}")
    else:
        print("\nTidak ada kombinasi yang lolos → T1 GAGAL di DEV; validasi tidak dijalankan.")


def cmd_run(args: argparse.Namespace) -> None:
    if not bb.LOCKED_PARAMS:
        raise SystemExit("LOCKED_PARAMS belum dikunci di app/core/btc_breakout.py (jalankan grid dulu).")
    params = {**bb.DEFAULT_PARAMS, **bb.LOCKED_PARAMS}
    trades = backtest(args.sample, params)
    source, start, end = SAMPLES[args.sample]
    days = (rp._ts(end) - rp._ts(start)) / 86400
    s = bp.summarize(trades, days)
    print(f"T1 {args.sample} ({source}) {start} → {end}, parameter {bb.LOCKED_PARAMS}")
    print(f"  n {s['n']} ({s['per_day']}/hari)  WR {s['win_rate']}%  avgR {s['avg_r']}  PF {s['pf']}  total {s['total_r']}R  "
          f"maxDD {s['max_dd_r']}R  kalah beruntun {s['max_losing_streak']}  {s['outcomes']}")
    fee = sum(t["fee_r"] for t in trades) / max(1, len(trades))
    fund = sum(t["funding_r"] for t in trades) / max(1, len(trades))
    print(f"  biaya rata-rata {fee:.3f}R + funding {fund:.3f}R per trade; avg R kotor {sum(t['r_gross'] for t in trades) / max(1, len(trades)):.3f}")
    for side in ("LONG", "SHORT"):
        ss = bp.summarize([t for t in trades if t["side"] == side])
        print(f"  {side:5}: n {ss['n']}  WR {ss['win_rate']}%  avgR {ss['avg_r']}  PF {ss['pf']}")
    total = s["total_r"]
    for y, t in sorted(bb.yearly(trades).items()):
        ys = bp.summarize(t)
        share = ys["total_r"] / total * 100 if total > 0 else 0
        print(f"  {y}: n {ys['n']:>4}  WR {(ys['win_rate'] or 0):>5.1f}%  avgR {(ys['avg_r'] or 0):+.3f}  PF {(ys['pf'] or 0):.2f}  "
              f"total {ys['total_r']:+.1f}R ({share:.0f}% dari total)  maxDD {ys['max_dd_r']}R")
    print("  bulan: " + "  ".join(f"{m}:{r:+.1f}" for m, r in s["by_month"].items()))
    if args.sample == "VAL":
        best_year = max((bp.summarize(t)["total_r"] for t in bb.yearly(trades).values()), default=0)
        ok = (s["pf"] or 0) >= 1.2 and total > 0 and best_year / total <= 0.5
        print(f"  KRITERIA VALIDASI (PF ≥ 1.2, tidak ada tahun > 50% total R): {'LOLOS' if ok else 'GAGAL'}")


# Uji filter anti-sideways (§7.7): parameter T1 tetap terkunci; satu nilai standar per filter, tanpa grid.
FILTERS = ["ma200", "er", "adx"]  # urutan = urutan kesederhanaan (dipilih yang paling sederhana bila >1 lolos)
FILTER_SEGMENTS = [("binance", "2020-08-01", "2025-12-01"), ("mexc", "2026-01-01", "2026-12-14")]
TREND_YEARS = ("2020", "2024", "2026")


def _daily_merged() -> list[dict[str, Any]]:
    """Candle harian Binance (2020-01 → 2025-11) disambung MEXC (2025-12 →) untuk MA200."""
    rp._apply_source("binance")
    b = rp.load_candles("Day1")
    rp._apply_source("mexc")
    m = rp.load_candles("Day1")
    last_b = int(b[-1]["time"])
    return b + [c for c in m if int(c["time"]) > last_b]


def _filter_trades(flt: Optional[str], daily: list[dict[str, Any]]) -> list[dict[str, Any]]:
    params = {**bb.DEFAULT_PARAMS, **(bb.LOCKED_PARAMS or {}), "filter": flt}
    out: list[dict[str, Any]] = []
    for source, start, end in FILTER_SEGMENTS:
        d = _load(source)
        out += bb.run_breakout(d["Min5"], d["Hour4"], rp._ts(start), rp._ts(end), params, d["funding"], daily=daily)
    return sorted(out, key=lambda t: t["detected_ts"])


def cmd_filters(args: argparse.Namespace) -> None:
    daily = _daily_merged()
    base = _filter_trades(None, daily)
    base_s = bp.summarize(base)
    base_y = {y: bp.summarize(t) for y, t in sorted(bb.yearly(base).items())}
    print(f"T1 terkunci {bb.LOCKED_PARAMS}; Binance 2020-08 → 2025-11 + MEXC 2026")
    hdr = f"{'':10}{'n':>5}{'WR%':>6}{'avgR':>7}{'PF':>6}{'total':>8}{'maxDD':>7}{'streak':>7}  " + " ".join(f"{y:>6}" for y in base_y)
    print(hdr)

    def line(name: str, s: dict[str, Any], ys: dict[str, dict[str, Any]]) -> None:
        print(f"{name:10}{s['n']:>5}{(s['win_rate'] or 0):>6.1f}{(s['avg_r'] or 0):>7.3f}{(s['pf'] or 0):>6.2f}{s['total_r']:>8.1f}"
              f"{s['max_dd_r']:>7.1f}{s['max_losing_streak']:>7}  " + " ".join(f"{(ys.get(y, {}).get('pf') or 0):>6.2f}" for y in base_y))

    line("tanpa", base_s, base_y)
    base_trend = sum(base_y[y]["total_r"] for y in TREND_YEARS if y in base_y)
    verdicts = []
    for flt in FILTERS:
        tr = _filter_trades(flt, daily)
        s = bp.summarize(tr)
        ys = {y: bp.summarize(t) for y, t in sorted(bb.yearly(tr).items())}
        line(flt, s, ys)
        better = sum(1 for y in base_y if (ys.get(y, {}).get("pf") or 0) > (base_y[y]["pf"] or 0))
        trend = sum(ys[y]["total_r"] for y in TREND_YEARS if y in ys)
        keep = trend / base_trend * 100 if base_trend > 0 else 0
        dd_ok = s["max_dd_r"] > base_s["max_dd_r"]
        streak_ok = s["max_losing_streak"] < base_s["max_losing_streak"]
        ok = better >= 5 and dd_ok and streak_ok and keep >= 75
        verdicts.append((flt, ok))
        print(f"          → PF lebih baik di {better}/{len(base_y)} tahun (≥5) · maxDD {s['max_dd_r']} vs {base_s['max_dd_r']} "
              f"({'turun' if dd_ok else 'tidak turun'}) · streak {s['max_losing_streak']} vs {base_s['max_losing_streak']} "
              f"({'turun' if streak_ok else 'tidak turun'}) · R tahun tren {trend:+.1f} vs {base_trend:+.1f} ({keep:.0f}%, ≥75%) "
              f"→ {'LOLOS' if ok else 'GAGAL'}")
        for side in ("LONG", "SHORT"):
            ss = bp.summarize([t for t in tr if t["side"] == side])
            print(f"            {side}: n {ss['n']} avgR {ss['avg_r']} PF {ss['pf']}")
    winners = [f for f, ok in verdicts if ok]
    print(f"\nTerpilih (paling sederhana yang lolos): {winners[0]}" if winners else "\nTidak ada filter yang lolos → T1 tetap tanpa filter.")


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("funding")
    f.add_argument("--until", default="2026-11")
    g = sub.add_parser("grid")
    g.add_argument("--workers", type=int, default=os.cpu_count() or 4)
    r = sub.add_parser("run")
    r.add_argument("--sample", choices=["VAL", "MEXC"], required=True)
    sub.add_parser("filters")
    args = ap.parse_args(argv)
    {"funding": cmd_funding, "grid": cmd_grid, "run": cmd_run, "filters": cmd_filters}[args.cmd](args)


if __name__ == "__main__":
    main()
