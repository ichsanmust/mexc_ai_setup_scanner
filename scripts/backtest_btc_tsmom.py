"""Backtest BTC Desk TSMOM harian (app/core/btc_tsmom.py). Riset saja.

Protokol (ditetapkan sebelum melihat hasil, 2026-12-14):
  1. `grid`: 8 kombinasi di DEV = Binance 2020-05 → 2023-12 (Jan–Apr 2020 = pemanasan 120 hari):
     lookback {60, 20/60/120} x mode {long_short, long_flat} x rebalance {daily+pita 25%, weekly}.
     target_vol 40%, vol 30 hari, leverage maks 2x TIDAK disetel.
     Lolos bila: Sharpe bersih ≥ 0.5, return positif di ≥ 3 dari 4 tahun, Sharpe > pembanding buy-and-hold
     ber-vol-target dengan aturan rebalance yang sama, dan semua tetangga grid Sharpe > 0.
     Dari yang lolos dipilih Sharpe tertinggi. Tidak ada yang lolos → TSMOM gagal, validasi tidak dijalankan.
  2. kunci di LOCKED_PARAMS (app/core/btc_tsmom.py), lalu `run --sample VAL` SEKALI (Binance 2024-01 → 2025-11).
     Lolos bila Sharpe ≥ 0.4 dan tidak ada tahun dengan return negatif.
  3. `run --sample MEXC` (MEXC 2026) sebagai uji tambahan.
Selain itu dilaporkan korelasi return harian dengan T1 terkunci dan gabungan 50/50 (vol disamakan).

    .venv/bin/python -m scripts.backtest_btc_tsmom grid
    .venv/bin/python -m scripts.backtest_btc_tsmom run --sample VAL

Butuh cache candle harian Binance/MEXC (`scripts.replay_btc_playbooks fetch`) dan funding (`backtest_btc_breakout funding`).
Funding MEXC 2026 didekati dengan funding Binance (arsip sampai Nov 2026).
"""

from __future__ import annotations

import argparse
import itertools
import json
import math
from datetime import datetime, timezone
from typing import Any, Optional

from app.core import btc_breakout as bb
from app.core import btc_tsmom as ts
from scripts import backtest_btc_breakout as bt
from scripts import replay_btc_playbooks as rp

SAMPLES = {
    "DEV": ("binance", "2020-05-01", "2024-01-01"),
    "VAL": ("binance", "2024-01-01", "2025-12-01"),
    "MEXC": ("mexc", "2026-01-01", "2026-12-14"),
}
GRID: dict[str, list[Any]] = {
    "lookbacks": [(60,), (20, 60, 120)],
    "mode": ["long_short", "long_flat"],
    "rebalance": ["daily", "weekly"],
}


def _daily(source: str) -> list[dict[str, Any]]:
    rp._apply_source(source)
    return rp.load_candles("Day1")


def simulate(sample: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    source, start, end = SAMPLES[sample]
    return ts.run_tsmom(_daily(source), rp._ts(start), rp._ts(end), {**ts.DEFAULT_PARAMS, **params}, bt.load_funding())


def _year_totals(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {y: ts.summarize(r) for y, r in sorted(ts.yearly(rows).items())}


def _label(c: dict[str, Any]) -> str:
    lb = "/".join(str(x) for x in c["lookbacks"])
    return f"lb{lb} {c['mode']} {c['rebalance']}"


def _key(c: dict[str, Any]) -> str:
    return json.dumps({k: list(v) if isinstance(v, tuple) else v for k, v in c.items()}, sort_keys=True)


def _line(label: str, s: dict[str, Any], ys: dict[str, dict[str, Any]]) -> str:
    yrs = " ".join(f"{y['total']:>+7.1f}" for y in ys.values())
    return (f"{label:34}{(s['sharpe'] or 0):>7.2f}{s['cagr']:>8.1f}{s['ann_vol']:>7.1f}{s['max_dd']:>8.1f}"
            f"{s['avg_abs_exp']:>6.2f}{s['turnover_yr']:>7.1f}{s['cost_yr']:>6.2f}{s['funding_yr']:>6.2f}  {yrs}")


HDR = f"{'':34}{'Sharpe':>7}{'CAGR%':>8}{'vol%':>7}{'maxDD%':>8}{'|exp|':>6}{'turn':>7}{'biaya':>6}{'fund':>6}  return % per tahun"


def cmd_grid(args: argparse.Namespace) -> None:
    keys = list(GRID)
    combos = [dict(zip(keys, v)) for v in itertools.product(*(GRID[k] for k in keys))]
    _, start, end = SAMPLES["DEV"]
    print(f"Grid TSMOM di DEV {start} → {end}: {len(combos)} kombinasi (biaya & funding sudah dikurangkan)")
    bench = {rb: simulate("DEV", {"mode": "always_long", "rebalance": rb}) for rb in GRID["rebalance"]}
    bench_s = {rb: ts.summarize(r) for rb, r in bench.items()}
    res = []
    for c in combos:
        rows = simulate("DEV", c)
        res.append((c, ts.summarize(rows), _year_totals(rows)))
    sharpe = {_key(c): (s["sharpe"] or -9) for c, s, _ in res}
    print(HDR)
    for rb in GRID["rebalance"]:
        print(_line(f"PEMBANDING buy&hold {rb}", bench_s[rb], _year_totals(bench[rb])))
    print()
    out = []
    for c, s, ys in res:
        nbrs = [{**c, k: v} for k in keys for v in GRID[k] if v != c[k]]
        nb_min = min(sharpe[_key(n)] for n in nbrs)
        good = sum(1 for y in ys.values() if y["total"] > 0)
        beat = (s["sharpe"] or -9) > (bench_s[c["rebalance"]]["sharpe"] or -9)
        ok = (s["sharpe"] or -9) >= 0.5 and good >= 3 and beat and nb_min > 0
        out.append((c, s, ys, nb_min, good, beat, ok))
    out.sort(key=lambda r: -(r[1]["sharpe"] or -9))
    for c, s, ys, nb_min, good, beat, ok in out:
        print(_line(_label(c), s, ys) + f"   tahun+ {good}/4  >bench {'ya' if beat else 'tdk'}  tetangga {nb_min:.2f}  "
              f"{'LOLOS' if ok else '-'}")
    winners = [r for r in out if r[6]]
    if winners:
        print(f"\nTerpilih (aturan pra-registrasi): {winners[0][0]}")
    else:
        print("\nTidak ada kombinasi yang lolos → TSMOM GAGAL di DEV; validasi tidak dijalankan.")


def _t1_daily(sample: str, days: list[int]) -> list[float]:
    """R bersih T1 terkunci per hari (dicatat di hari keluar), untuk hari-hari `days`."""
    trades = bt.backtest(sample, {**bb.DEFAULT_PARAMS, **bb.LOCKED_PARAMS})
    by_day: dict[int, float] = {}
    for tr in trades:
        d = int(tr["exit_ts"]) - int(tr["exit_ts"]) % 86400
        by_day[d] = by_day.get(d, 0.0) + float(tr["r_net"])
    return [by_day.get(d, 0.0) for d in days]


def _sharpe(r: list[float]) -> Optional[float]:
    n = len(r)
    m = sum(r) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))
    return m / sd * math.sqrt(365.0) if sd > 0 else None


def cmd_run(args: argparse.Namespace) -> None:
    params = ts.LOCKED_PARAMS if args.sample != "DEV" or not args.params else json.loads(args.params)
    if args.params:
        params = json.loads(args.params)
        params["lookbacks"] = tuple(params["lookbacks"])
        if args.sample != "DEV":
            raise SystemExit("--params hanya untuk DEV; VAL/MEXC wajib memakai LOCKED_PARAMS.")
    if not params:
        raise SystemExit("LOCKED_PARAMS belum dikunci di app/core/btc_tsmom.py (jalankan grid dulu).")
    source, start, end = SAMPLES[args.sample]
    rows = simulate(args.sample, params)
    bench = simulate(args.sample, {"mode": "always_long", "rebalance": params["rebalance"]})
    s, ys = ts.summarize(rows), _year_totals(rows)
    print(f"TSMOM {args.sample} ({source}) {start} → {end}, parameter {params}")
    print(HDR)
    print(_line(_label({**ts.DEFAULT_PARAMS, **params}), s, ys))
    print(_line(f"PEMBANDING buy&hold {params['rebalance']}", ts.summarize(bench), _year_totals(bench)))
    long_days = sum(1 for r in rows if r["exp"] > 0)
    short_days = sum(1 for r in rows if r["exp"] < 0)
    print(f"  hari long {long_days}, short {short_days}, flat {len(rows) - long_days - short_days}")
    for side, f in (("long", lambda r: r["exp"] > 0), ("short", lambda r: r["exp"] < 0)):
        part = [r for r in rows if f(r)]
        if part:
            print(f"  kontribusi {side}: {sum(r['ret'] for r in part) * 100:+.1f}% (jumlah return harian)")
    # Korelasi dengan T1 terkunci dan gabungan 50/50 (vol T1 disamakan dengan TSMOM)
    days = [int(r["ts"]) for r in rows]
    a = [r["ret"] for r in rows]
    b_r = _t1_daily(args.sample, days)
    sd_a = math.sqrt(sum((x - sum(a) / len(a)) ** 2 for x in a) / (len(a) - 1))
    mb = sum(b_r) / len(b_r)
    sd_b = math.sqrt(sum((x - mb) ** 2 for x in b_r) / (len(b_r) - 1))
    b = [x * sd_a / sd_b for x in b_r] if sd_b > 0 else b_r
    corr = ts.correlation(a, b)
    blend = [(x + y) / 2 for x, y in zip(a, b)]
    print(f"  T1 terkunci: total {sum(b_r):+.1f}R, Sharpe {(_sharpe(b) or 0):.2f} | korelasi harian dengan TSMOM "
          f"{(corr if corr is not None else 0):+.2f} | Sharpe gabungan 50/50 {(_sharpe(blend) or 0):.2f} "
          f"(TSMOM sendiri {(s['sharpe'] or 0):.2f})")
    if args.sample == "VAL":
        ok = (s["sharpe"] or -9) >= 0.4 and all(y["total"] >= 0 for y in ys.values())
        print(f"  KRITERIA VALIDASI (Sharpe ≥ 0.4, tidak ada tahun negatif): {'LOLOS' if ok else 'GAGAL'}")


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("grid")
    r = sub.add_parser("run")
    r.add_argument("--sample", choices=list(SAMPLES), required=True)
    r.add_argument("--params", help="JSON parameter, hanya untuk DEV (mis. melihat kombinasi terpilih sebelum dikunci)")
    args = ap.parse_args(argv)
    {"grid": cmd_grid, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    main()
