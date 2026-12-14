"""Backtest BTC Desk T2 "Premium Ekstrem Contrarian" (app/core/btc_basis.py). Riset saja.

Protokol (ditetapkan sebelum melihat hasil, docs/btc_desk_plan.md §7.6):
  1. `grid` : 16 kombinasi di DEV = Binance 2020-02 → 2023-12. Lolos bila n ≥ 80, PF > 1 di ≥ 3 dari 4 tahun,
              DAN semua tetangga grid PF total > 1. Dari yang lolos dipilih avg R tertinggi. Tidak ada → T2 gagal.
  2. kunci di LOCKED_PARAMS, lalu `run --sample VAL` SEKALI (Binance 2024-01 → 2025-11). Lolos bila PF ≥ 1.2,
     n ≥ 40, kedua tahun PF > 1, dan tidak ada satu bulan > 40% total R.
  3. `run --sample MEXC` (MEXC 2026; sinyal premium Binance sebagai pendekatan) sebagai uji tambahan.

    .venv/bin/python -m scripts.backtest_btc_basis premium         # unduh premium index 1h Binance (sekali)
    .venv/bin/python -m scripts.backtest_btc_basis grid --workers 8
    .venv/bin/python -m scripts.backtest_btc_basis run --sample VAL

Butuh cache candle (`scripts.replay_btc_playbooks --source binance fetch`) dan funding
(`scripts.backtest_btc_breakout funding`).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import itertools
import json
import os
from typing import Any, Optional

from app.core import btc_basis as bt
from app.core import btc_breakout as bb
from app.core import btc_playbooks as bp
from scripts import backtest_btc_breakout as t1
from scripts import replay_btc_playbooks as rp

SAMPLES = t1.SAMPLES
GRID: dict[str, list[Any]] = {"q": [97.5, 99.0], "confirm": [False, True], "sl_atr": [1.0, 1.5], "tp_r": [1.5, 2.5]}
PREMIUM_PATH = rp.SOURCES["binance"]["dir"] / "BTCUSDT_premium_1h.json.gz"


def cmd_premium(args: argparse.Namespace) -> None:
    import csv
    import io
    import ssl
    import urllib.request
    import zipfile
    from concurrent.futures import ThreadPoolExecutor

    import certifi

    ctx = ssl.create_default_context(cafile=certifi.where())
    end = (int(args.until[:4]), int(args.until[5:7]))
    months = [f"{y}-{m:02d}" for y in range(2020, end[0] + 1) for m in range(1, 13) if (y, m) <= end]

    def get(ym: str) -> list[tuple[int, float]]:
        url = f"https://data.binance.vision/data/futures/um/monthly/premiumIndexKlines/BTCUSDT/1h/BTCUSDT-1h-{ym}.zip"
        try:
            with urllib.request.urlopen(url, timeout=60, context=ctx) as resp:
                raw = resp.read()
        except Exception as exc:  # noqa: BLE001
            print(f"  lewati {ym}: {exc}")
            return []
        out = []
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for name in zf.namelist():
                with zf.open(name) as fh:
                    for r in csv.reader(io.TextIOWrapper(fh)):
                        if r and r[0].strip().isdigit():
                            out.append((int(r[0]) // 1000, float(r[4])))
        return out

    with ThreadPoolExecutor(max_workers=6) as ex:
        parts = list(ex.map(get, months))
    rows = sorted({t: v for part in parts for t, v in part}.items())
    with gzip.open(PREMIUM_PATH, "wt") as fh:
        json.dump(rows, fh)
    print(f"Tersimpan {len(rows)} jam premium {rp._iso(rows[0][0])} → {rp._iso(rows[-1][0])}")


_R: dict[str, Any] = {}


def _ranks(window: int) -> dict[int, float]:
    if window not in _R:
        if not PREMIUM_PATH.exists():
            raise SystemExit("Premium belum ada. Jalankan `premium` dulu.")
        with gzip.open(PREMIUM_PATH, "rt") as fh:
            prem = [(int(t), float(v)) for t, v in json.load(fh)]
        _R[window] = bt.percentile_ranks(prem, window)
    return _R[window]


def backtest(sample: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    source, start, end = SAMPLES[sample]
    d = t1._load(source)
    p = {**bt.DEFAULT_PARAMS, **params}
    return bt.run_basis(d["Min5"], d["Min60"], _ranks(int(p["window_h"])), rp._ts(start), rp._ts(end), p, d["funding"])


def _job(combo: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]]]:
    trades = backtest("DEV", combo)
    return combo, bp.summarize(trades), {y: bp.summarize(t) for y, t in sorted(bb.yearly(trades).items())}


def _key(c: dict[str, Any]) -> str:
    return json.dumps(c, sort_keys=True)


def cmd_grid(args: argparse.Namespace) -> None:
    keys = list(GRID)
    combos = [dict(zip(keys, v)) for v in itertools.product(*(GRID[k] for k in keys))]
    print(f"Grid T2 di DEV {SAMPLES['DEV'][1]} → {SAMPLES['DEV'][2]}: {len(combos)} kombinasi")
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        res = list(ex.map(_job, combos))
    pf = {_key(c): (s["pf"] or 0) for c, s, _ in res}
    days = (rp._ts(SAMPLES["DEV"][2]) - rp._ts(SAMPLES["DEV"][1])) / 86400
    rows = []
    for c, s, ys in res:
        nb_min = min(pf[_key({**c, k: v})] for k in keys for v in GRID[k] if v != c[k])
        gy = sum(1 for y in ys.values() if (y["pf"] or 0) > 1.0)
        rows.append((c, s, ys, nb_min, gy, s["n"] >= 80 and gy >= 3 and nb_min > 1.0))
    rows.sort(key=lambda r: -(r[1]["avg_r"] or -9))
    print(f"{'kombinasi':34}{'n':>5}{'/hari':>6}{'WR%':>6}{'avgR':>7}{'PF':>6}{'maxDD':>7}{'streak':>7}  PF per tahun        tetangga  lolos")
    for c, s, ys, nb_min, gy, ok in rows:
        label = f"q{c['q']} {'konf' if c['confirm'] else 'tanpa'} sl{c['sl_atr']} tp{c['tp_r']}"
        yrs = " ".join(f"{(y['pf'] or 0):.2f}" for y in ys.values())
        print(f"{label:34}{s['n']:>5}{s['n'] / days:>6.2f}{(s['win_rate'] or 0):>6.1f}{(s['avg_r'] or 0):>7.3f}{(s['pf'] or 0):>6.2f}"
              f"{s['max_dd_r']:>7.1f}{s['max_losing_streak']:>7}  {yrs:20}{nb_min:>8.2f}  {'YA' if ok else '-'}")
    winners = [r for r in rows if r[5]]
    print(f"\nTerpilih (aturan pra-registrasi): {winners[0][0]}" if winners
          else "\nTidak ada kombinasi yang lolos → T2 GAGAL di DEV; validasi tidak dijalankan.")


def _monthly(trades: list[dict[str, Any]]) -> dict[str, float]:
    return bp.summarize(trades)["by_month"]


def _corr(a: dict[str, float], b: dict[str, float]) -> Optional[float]:
    months = sorted(set(a) | set(b))
    if len(months) < 3:
        return None
    x = [a.get(m, 0.0) for m in months]
    y = [b.get(m, 0.0) for m in months]
    mx, my = sum(x) / len(x), sum(y) / len(y)
    sxy = sum((i - mx) * (j - my) for i, j in zip(x, y))
    sx = sum((i - mx) ** 2 for i in x) ** 0.5
    sy = sum((j - my) ** 2 for j in y) ** 0.5
    return round(sxy / (sx * sy), 2) if sx and sy else None


def cmd_run(args: argparse.Namespace) -> None:
    if not bt.LOCKED_PARAMS:
        raise SystemExit("LOCKED_PARAMS belum dikunci di app/core/btc_basis.py (jalankan grid dulu).")
    trades = backtest(args.sample, bt.LOCKED_PARAMS)
    source, start, end = SAMPLES[args.sample]
    days = (rp._ts(end) - rp._ts(start)) / 86400
    s = bp.summarize(trades, days)
    print(f"T2 {args.sample} ({source}) {start} → {end}, parameter {bt.LOCKED_PARAMS}")
    print(f"  n {s['n']} ({s['per_day']}/hari)  WR {s['win_rate']}%  avgR {s['avg_r']}  PF {s['pf']}  total {s['total_r']}R  "
          f"maxDD {s['max_dd_r']}R  kalah beruntun {s['max_losing_streak']}  {s['outcomes']}")
    n = max(1, len(trades))
    print(f"  biaya {sum(t['fee_r'] for t in trades) / n:.3f}R + funding {sum(t['funding_r'] for t in trades) / n:.3f}R per trade; "
          f"avg R kotor {sum(t['r_gross'] for t in trades) / n:.3f}")
    for side in ("LONG", "SHORT"):
        ss = bp.summarize([t for t in trades if t["side"] == side])
        print(f"  {side:5}: n {ss['n']}  WR {ss['win_rate']}%  avgR {ss['avg_r']}  PF {ss['pf']}")
    yearly = {y: bp.summarize(t) for y, t in sorted(bb.yearly(trades).items())}
    for y, ys in yearly.items():
        print(f"  {y}: n {ys['n']:>4}  WR {(ys['win_rate'] or 0):>5.1f}%  avgR {(ys['avg_r'] or 0):+.3f}  PF {(ys['pf'] or 0):.2f}  "
              f"total {ys['total_r']:+.1f}R  maxDD {ys['max_dd_r']}R")
    print("  bulan: " + "  ".join(f"{m}:{r:+.1f}" for m, r in s["by_month"].items()))
    t1_trades = t1.backtest(args.sample, {**bb.DEFAULT_PARAMS, **(bb.LOCKED_PARAMS or {})})
    print(f"  korelasi R bulanan dengan T1: {_corr(_monthly(trades), _monthly(t1_trades))}")
    if args.sample == "VAL":
        total = s["total_r"]
        best_month = max(s["by_month"].values(), default=0.0)
        ok = ((s["pf"] or 0) >= 1.2 and s["n"] >= 40 and total > 0
              and all((ys["pf"] or 0) > 1.0 for ys in yearly.values()) and best_month / total <= 0.4)
        print(f"  bulan terbaik {best_month:+.1f}R = {best_month / total * 100 if total > 0 else 0:.0f}% total")
        print(f"  KRITERIA VALIDASI (PF ≥ 1.2, n ≥ 40, kedua tahun PF > 1, bulan terbaik ≤ 40%): {'LOLOS' if ok else 'GAGAL'}")


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("premium")
    pr.add_argument("--until", default="2026-11")
    g = sub.add_parser("grid")
    g.add_argument("--workers", type=int, default=os.cpu_count() or 4)
    r = sub.add_parser("run")
    r.add_argument("--sample", choices=["VAL", "MEXC"], required=True)
    args = ap.parse_args(argv)
    {"premium": cmd_premium, "grid": cmd_grid, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
