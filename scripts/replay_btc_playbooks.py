"""BTC Desk B2: replay historis Detektor Playbook (P1–P3) dengan pemisahan in-sample / out-of-sample.

Alur kerja (dari root proyek):
    # 1. unduh kline BTC_USDT ke cache lokal data/btc_klines/ (lokal: contract.mexc.fm; mexc.com diblokir)
    .venv/bin/python -m scripts.replay_btc_playbooks fetch --base-url https://contract.mexc.fm

    # 2. hitung ulang snapshot regime B1 tiap close 15m (sekali; paralel)
    .venv/bin/python -m scripts.replay_btc_playbooks regime

    # 3. setel parameter HANYA di in-sample
    .venv/bin/python -m scripts.replay_btc_playbooks run --sample IN
    .venv/bin/python -m scripts.replay_btc_playbooks grid --playbook P1

    # 4. kunci parameter di DEFAULT_PARAMS (app/core/btc_playbooks.py), jalankan out-of-sample SEKALI,
    #    simpan ke DB untuk UI /btc
    .venv/bin/python -m scripts.replay_btc_playbooks run --sample IN --save
    .venv/bin/python -m scripts.replay_btc_playbooks run --sample OUT --playbooks P2 --save

    # validasi multi-tahun di arsip publik Binance (parameter terkunci, tanpa grid, tanpa simpan DB)
    .venv/bin/python -m scripts.replay_btc_playbooks --source binance fetch
    .venv/bin/python -m scripts.replay_btc_playbooks --source binance regime --workers 8
    .venv/bin/python -m scripts.replay_btc_playbooks --source binance run --sample VAL --playbooks P2,P3

Detektor dan pelacak sama persis dengan loop live (app/core/btc_playbooks.py). Data funding/OI historis
tidak dipakai (P1–P3 tidak membutuhkannya). SHOCK direkonstruksi dari detektor BTC Radar pada close 15m
(live: polling 60 detik), alert aktif 45 menit. Tidak ada order, tidak ada panggilan AI.
"""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
import gzip
import os
import itertools
import json
from pathlib import Path
import sys
from typing import Any, Optional

from app.core import btc_playbooks as bp

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "data" / "btc_klines"
SYMBOL = "BTC_USDT"
INTERVAL_STEP = {"Min5": 300, "Min15": 900, "Min30": 1800, "Min60": 3600, "Hour4": 14400, "Day1": 86400}
REGIME_LIMITS = {"Min5": 250, "Min15": 250, "Min30": 250, "Min60": 750, "Hour4": 220, "Day1": 120}

# Sumber data. "mexc" (default): data kerja B2. "binance": arsip publik BTCUSDT perpetual (data.binance.vision)
# 2020-01 → 2025-11, dipakai sebagai VALIDASI tambahan dengan parameter terkunci (docs/btc_desk_plan.md §7.4).
# Sumber dipilih dengan `--source` (diteruskan ke proses worker lewat env BTC_REPLAY_SOURCE).
SOURCES: dict[str, dict[str, Any]] = {
    "mexc": {
        "dir": CACHE_DIR,
        "data_start": "2025-12-18",  # 5m/15m MEXC tersedia mulai ±18 Des 2025
        "regime_start": "2025-12-20",
        # In-sample untuk menyetel; out-of-sample hanya diuji sekali dengan parameter terkunci.
        "splits": {"IN": ("2026-01-01", "2026-09-01"), "OUT": ("2026-09-01", "2026-12-14")},
    },
    "binance": {
        "dir": CACHE_DIR / "binance",
        "data_start": "2020-01-01",  # arsip bulanan BTCUSDT perpetual mulai 2020-01
        "regime_start": "2020-04-30",  # pemanasan Day1 120 candle
        "splits": {"VAL": ("2020-05-01", "2025-12-01")},  # tidak tumpang-tindih dengan data MEXC 2026
    },
}
SOURCE = os.environ.get("BTC_REPLAY_SOURCE", "mexc")
DATA_START = SOURCES[SOURCE]["data_start"]
SPLITS: dict[str, tuple[str, str]] = SOURCES[SOURCE]["splits"]


def _apply_source(name: str) -> None:
    global SOURCE, DATA_START, SPLITS
    os.environ["BTC_REPLAY_SOURCE"] = name
    SOURCE, DATA_START, SPLITS = name, SOURCES[name]["data_start"], SOURCES[name]["splits"]


def _cache_dir() -> Path:
    return SOURCES[SOURCE]["dir"]

SHOCK_PCT = 1.5
SHOCK_TTL_MIN = 45


def _ts(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


def _cache_path(interval: str) -> Path:
    return _cache_dir() / f"{SYMBOL}_{interval}.json.gz"


def load_candles(interval: str) -> list[dict[str, Any]]:
    path = _cache_path(interval)
    if not path.exists():
        sys.exit(f"Cache {path} belum ada. Jalankan `fetch` dulu.")
    with gzip.open(path, "rt") as fh:
        return json.load(fh)


async def _fetch_interval(mexc: Any, interval: str, start_ts: int, end_ts: int) -> list[dict[str, Any]]:
    step = INTERVAL_STEP[interval]
    chunk = step * 1900
    out: dict[int, dict[str, Any]] = {}
    s = start_ts
    while s < end_ts:
        e = min(end_ts, s + chunk)
        rows = await mexc.get_kline(SYMBOL, interval=interval, limit=2000, start_ts=s, end_ts=e)
        for c in rows:
            out[int(c["time"])] = c
        s = e
    candles = [out[t] for t in sorted(out) if t + step <= end_ts]  # buang candle yang belum ditutup
    gaps = sum(1 for a, b in zip(candles, candles[1:]) if int(b["time"]) - int(a["time"]) != step)
    print(f"  {interval}: {len(candles)} candle {_iso(candles[0]['time']) if candles else '-'} → "
          f"{_iso(candles[-1]['time']) if candles else '-'}, celah {gaps}")
    return candles


BINANCE_ARCHIVE = "https://data.binance.vision/data/futures/um/monthly/klines/BTCUSDT"
BINANCE_IV = {"Min5": "5m", "Min15": "15m", "Min30": "30m", "Min60": "1h", "Hour4": "4h", "Day1": "1d"}


def _binance_month(iv: str, ym: str) -> list[dict[str, Any]]:
    """Unduh satu ZIP bulanan arsip Binance dan ubah ke format candle MEXC (time detik, OHLCV)."""
    import csv
    import io
    import urllib.request
    import zipfile

    url = f"{BINANCE_ARCHIVE}/{BINANCE_IV[iv]}/BTCUSDT-{BINANCE_IV[iv]}-{ym}.zip"
    try:
        import ssl

        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(url, timeout=60, context=ctx) as resp:
            raw = resp.read()
    except Exception as exc:  # noqa: BLE001 — bulan yang tidak ada di arsip dilewati
        print(f"  lewati {iv} {ym}: {exc}")
        return []
    out = []
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for name in zf.namelist():
            if not name.endswith(".csv"):
                continue
            with zf.open(name) as fh:
                for row in csv.reader(io.TextIOWrapper(fh)):
                    if not row or not row[0].strip().isdigit():
                        continue  # baris header (file baru) dilewati
                    ms = int(row[0])
                    out.append({
                        "time": ms // 1000 if ms > 10**12 else ms,
                        "open": float(row[1]), "high": float(row[2]), "low": float(row[3]),
                        "close": float(row[4]), "volume": float(row[5]),
                    })
    return out


def cmd_fetch_binance(args: argparse.Namespace) -> None:
    from concurrent.futures import ThreadPoolExecutor

    _cache_dir().mkdir(parents=True, exist_ok=True)
    start = datetime.strptime(args.start or DATA_START, "%Y-%m-%d")
    end = datetime.strptime(args.end or SPLITS["VAL"][1], "%Y-%m-%d")  # bulan `end` tidak ikut
    months = []
    y, m = start.year, start.month
    while (y, m) < (end.year, end.month):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    print(f"Unduh arsip Binance BTCUSDT perpetual {months[0]} → {months[-1]} ({len(months)} bulan)")
    for iv, step in INTERVAL_STEP.items():
        with ThreadPoolExecutor(max_workers=6) as ex:
            parts = list(ex.map(lambda ym: _binance_month(iv, ym), months))
        by_t = {c["time"]: c for part in parts for c in part}
        candles = [by_t[t] for t in sorted(by_t)]
        gaps = sum(1 for a, b in zip(candles, candles[1:]) if b["time"] - a["time"] != step)
        print(f"  {iv}: {len(candles)} candle {_iso(candles[0]['time'])} → {_iso(candles[-1]['time'])}, celah {gaps}")
        with gzip.open(_cache_path(iv), "wt") as fh:
            json.dump(candles, fh)


async def cmd_fetch(args: argparse.Namespace) -> None:
    from app.scanner.mexc_public import MexcPublicClient

    _cache_dir().mkdir(parents=True, exist_ok=True)
    end_ts = _ts(args.end) if args.end else int(datetime.now(timezone.utc).timestamp())
    starts = {
        "Min5": _ts(args.start),
        "Min15": _ts(args.start),
        "Min30": _ts(args.start) - 6 * 86400,
        "Min60": _ts(args.start) - 40 * 86400,
        "Hour4": _ts(args.start) - 60 * 86400,
        "Day1": _ts(args.start) - 150 * 86400,
    }
    print(f"Unduh {SYMBOL} dari {args.base_url} sampai {_iso(end_ts)}")
    async with MexcPublicClient(base_url=args.base_url, max_concurrency=2) as mexc:
        for iv, st in starts.items():
            candles = await _fetch_interval(mexc, iv, st, end_ts)
            with gzip.open(_cache_path(iv), "wt") as fh:
                json.dump(candles, fh)


# ---------------------------------------------------------------------------
# Seri regime historis (B1 dihitung ulang)
# ---------------------------------------------------------------------------

_W: dict[str, Any] = {}


def _init_worker() -> None:
    _W["candles"] = {iv: load_candles(iv) for iv in INTERVAL_STEP}
    _W["times"] = {iv: [int(c["time"]) for c in cs] for iv, cs in _W["candles"].items()}


def _closed_slice(iv: str, ts: int, limit: int) -> list[dict[str, Any]]:
    import bisect

    times = _W["times"][iv]
    k = bisect.bisect_right(times, ts - INTERVAL_STEP[iv])  # candle dengan time + step <= ts
    return _W["candles"][iv][max(0, k - limit) : k]


def _regime_chunk(ts_list: list[int]) -> list[dict[str, Any]]:
    from app.core.btc_regime import build_regime_snapshot
    from app.core.market_mover import detect_btc_intraday_reversal
    from app.scanner.features import summarize_timeframe

    out: list[dict[str, Any]] = []
    shock: Optional[dict[str, Any]] = None
    shock_ts = 0
    for ts in ts_list:
        c15 = _closed_slice("Min15", ts, 120)
        c60 = _closed_slice("Min60", ts, 120)
        if len(c15) >= 30 and len(c60) >= 30:
            rev = detect_btc_intraday_reversal(
                summarize_timeframe(c15, "Min15", now_ts=ts),
                summarize_timeframe(c60, "Min60", now_ts=ts),
                pct_threshold=SHOCK_PCT,
            )
            if rev.get("direction") in ("UP", "DOWN"):
                shock, shock_ts = {**rev, "detected_at": _iso(ts)}, ts
        active = shock if shock and ts - shock_ts < SHOCK_TTL_MIN * 60 else None
        cbi = {iv: _closed_slice(iv, ts, lim) for iv, lim in REGIME_LIMITS.items()}
        now = datetime.fromtimestamp(ts + 8, tz=timezone.utc)
        snap = build_regime_snapshot(cbi, None, now=now, shock=active)
        out.append(bp.compact_regime(snap, ts))
    return out


def regime_cache_path() -> Path:
    return _cache_dir() / f"{SYMBOL}_regime_series.json.gz"


def cmd_regime(args: argparse.Namespace) -> None:
    c15 = load_candles("Min15")
    first = _ts(SOURCES[SOURCE]["regime_start"])
    last = int(c15[-1]["time"]) + 900
    all_ts = list(range(first - first % 900, last + 1, 900))
    n_chunks = max(1, args.workers * 4)
    size = (len(all_ts) + n_chunks - 1) // n_chunks
    # Setiap chunk mulai 1 jam lebih awal agar status SHOCK (TTL 45 menit) tidak terputus di batas chunk.
    chunks = [all_ts[max(0, i - 4) : i + size] for i in range(0, len(all_ts), size)]
    print(f"Hitung {len(all_ts)} snapshot regime ({_iso(all_ts[0])} → {_iso(all_ts[-1])}) dengan {args.workers} proses…")
    series: dict[int, dict[str, Any]] = {}
    with ProcessPoolExecutor(max_workers=args.workers, initializer=_init_worker) as ex:
        for done, part in enumerate(ex.map(_regime_chunk, chunks), 1):
            for s in part:
                series.setdefault(s["ts"], s)  # baris overlap pemanasan chunk berikutnya tidak menimpa
            print(f"  chunk {done}/{len(chunks)}", end="\r", flush=True)
    rows = [series[t] for t in sorted(series)]
    with gzip.open(regime_cache_path(), "wt") as fh:
        json.dump(rows, fh)
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["regime"]] = counts.get(r["regime"], 0) + 1
    print(f"\nTersimpan {len(rows)} snapshot. Sebaran regime: " +
          ", ".join(f"{k} {v / len(rows) * 100:.1f}%" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])))


def load_regime_series() -> list[dict[str, Any]]:
    path = regime_cache_path()
    if not path.exists():
        sys.exit("Seri regime belum ada. Jalankan `regime` dulu.")
    with gzip.open(path, "rt") as fh:
        return json.load(fh)


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def load_params(path: Optional[str]) -> dict[str, Any]:
    if not path:
        return bp.merge_params()
    with open(path) as fh:
        raw = json.load(fh)
    return bp.merge_params(raw.get("params", raw))


def replay(sample: str, params: dict[str, Any], playbooks: tuple[str, ...] = ("P1", "P2", "P3"), data: Optional[dict] = None) -> list[dict[str, Any]]:
    data = data or {"c5": load_candles("Min5"), "c15": load_candles("Min15"), "c1h": load_candles("Min60"), "reg": load_regime_series()}
    start, end = SPLITS[sample]
    return bp.run_replay(data["c5"], data["c15"], data["c1h"], data["reg"], _ts(start), _ts(end), params, playbooks)


def _days(sample: str) -> float:
    s, e = SPLITS[sample]
    return (_ts(e) - _ts(s)) / 86400.0


def print_report(sample: str, rows: list[dict[str, Any]]) -> None:
    days = _days(sample)
    print(f"\n=== {sample}-SAMPLE {SPLITS[sample][0]} → {SPLITS[sample][1]} ({days:.0f} hari) ===")
    hdr = f"{'':6}{'n':>5}{'isi%':>6}{'/hari':>7}{'WR%':>7}{'avgR':>8}{'PF':>7}{'totR':>8}{'maxDD':>8}{'streak':>7}{'bln%':>7}"
    print(hdr)
    for pb in ("P1", "P2", "P3"):
        s = bp.summarize([r for r in rows if r["playbook"] == pb], days)
        print(
            f"{pb:6}{s['n']:>5}{(s['fill_rate'] or 0):>6.0f}{(s['per_day'] or 0):>7.2f}{(s['win_rate'] or 0):>7.1f}{(s['avg_r'] or 0):>8.3f}"
            f"{(s['pf'] or 0):>7.2f}{s['total_r']:>8.2f}{s['max_dd_r']:>8.2f}{s['max_losing_streak']:>7}"
            f"{(s['best_month_share_pct'] or 0):>7.1f}   {s['outcomes']}"
        )
    s = bp.summarize(rows, days)
    print(f"{'Semua':6}{s['n']:>5}{(s['per_day'] or 0):>7.2f}{(s['win_rate'] or 0):>7.1f}{(s['avg_r'] or 0):>8.3f}{(s['pf'] or 0):>7.2f}{s['total_r']:>8.2f}{s['max_dd_r']:>8.2f}")
    braked = bp.apply_b3_brakes(rows)
    sb = bp.summarize(braked, days)
    print(f"{'+rem B3':6}{sb['n']:>5}{(sb['per_day'] or 0):>7.2f}{(sb['win_rate'] or 0):>7.1f}{(sb['avg_r'] or 0):>8.3f}{(sb['pf'] or 0):>7.2f}{sb['total_r']:>8.2f}{sb['max_dd_r']:>8.2f}")
    for pb in ("P1", "P2", "P3"):
        sub = [r for r in rows if r["playbook"] == pb]
        if not sub:
            continue
        by_reg = bp.group_summary(sub, "regime")
        by_sess = bp.group_summary(sub, "session_key")
        by_side = bp.group_summary(sub, "side")
        fmt = lambda g: "  ".join(f"{k}:{v['n']}/{(v['avg_r'] or 0):+.2f}R" for k, v in g.items())  # noqa: E731
        print(f"  {pb} regime  {fmt(by_reg)}")
        print(f"  {pb} sesi    {fmt(by_sess)}")
        print(f"  {pb} arah    {fmt(by_side)}")
        print(f"  {pb} bulan   " + "  ".join(f"{m}:{r:+.1f}" for m, r in bp.summarize(sub)["by_month"].items()))
        if sample == "VAL":
            print_yearly(pb, sub)
        if sample == "IN":
            a, b = half_stats(sub)
            print(f"  {pb} paruh   A: n {a['n']} PF {a['pf']} avgR {a['avg_r']}  |  B: n {b['n']} PF {b['pf']} avgR {b['avg_r']}")


def print_yearly(pb: str, sub: list[dict[str, Any]]) -> None:
    """Rincian per tahun + kriteria konsistensi validasi (ditetapkan sebelum melihat hasil)."""
    years: dict[str, list[dict[str, Any]]] = {}
    for r in sub:
        years.setdefault(datetime.fromtimestamp(int(r["detected_ts"]), tz=timezone.utc).strftime("%Y"), []).append(r)
    good = 0
    print(f"  {pb} per tahun:")
    for y, rows_y in sorted(years.items()):
        s = bp.summarize(rows_y, 365.0)
        good += 1 if (s["pf"] or 0) > 1.0 else 0
        print(f"    {y}: n {s['n']:>4}  isi {(s['fill_rate'] or 0):>3.0f}%  WR {(s['win_rate'] or 0):>5.1f}%  "
              f"avgR {(s['avg_r'] or 0):+.3f}  PF {(s['pf'] or 0):.2f}  totR {s['total_r']:+.1f}  maxDD {s['max_dd_r']:.1f}")
    total = bp.summarize(sub)
    ok = good >= 4 and (total["pf"] or 0) >= 1.2
    print(f"  {pb} kriteria: PF > 1 di {good}/{len(years)} tahun (syarat ≥ 4), PF total {total['pf']} (syarat ≥ 1.2) → "
          f"{'KONSISTEN' if ok else 'TIDAK KONSISTEN'}")


def cmd_run(args: argparse.Namespace) -> None:
    if args.sample not in SPLITS:
        sys.exit(f"Sampel {args.sample} tidak ada untuk sumber {SOURCE} (pilihan: {', '.join(SPLITS)}).")
    params = load_params(args.params)
    rows = replay(args.sample, params, tuple(x.strip().upper() for x in args.playbooks.split(",") if x.strip()))
    print(f"param_version {bp.param_version(params)}")
    print_report(args.sample, rows)
    if args.csv:
        import csv

        keys = ["playbook", "side", "detected_ts", "regime", "session_key", "level_key", "entry", "sl", "tp1", "tp2",
                "sl_pct", "outcome", "exit_ts", "r_net", "mfe_r", "mae_r", "bars_held", "reason"]
        with open(args.csv, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({**r, "detected_ts": _iso(r["detected_ts"])})
        print(f"CSV: {args.csv}")
    if args.save:
        from app.core.btc_journal import save_replay_run
        from app.database import SessionLocal

        db = SessionLocal()
        try:
            run = save_replay_run(
                db,
                sample=args.sample,
                period_start=SPLITS[args.sample][0],
                period_end=SPLITS[args.sample][1],
                params=params,
                rows=rows,
                notes=args.notes or "",
            )
            print(f"Tersimpan sebagai replay run #{run.id} ({len(rows)} kandidat)")
        finally:
            db.close()


# Grid desain ulang (2026-12-14) ditetapkan SEBELUM melihat hasil; hanya dijalankan di in-sample.
GRIDS: dict[str, dict[str, list[Any]]] = {
    "P1": {"atr_floor_k": [1.0]},  # satu varian saja (kesempatan terakhir)
    "P2": {"atr_floor_k": [0.75, 1.0, 1.5], "htf_mode": ["align", "not_opposite"], "tp_r": [2.0, 2.5]},
    "P3": {"atr_floor_k": [0.75, 1.0, 1.5], "squeeze_source": ["regime", "box"], "max_box_atr": [3.5, 5.0]},
}
# In-sample dibelah dua: parameter terpilih wajib PF > 1.0 di kedua paruh.
IN_HALF_SPLIT = "2026-05-01"


def half_stats(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    cut = _ts(IN_HALF_SPLIT)
    a = [r for r in rows if r["detected_ts"] < cut]
    b = [r for r in rows if r["detected_ts"] >= cut]
    return bp.summarize(a), bp.summarize(b)


def _grid_job(job: tuple[str, dict[str, Any], dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    pb, combo, base = job
    params = bp.merge_params({**base, pb: {**base.get(pb, {}), **combo}})
    rows = replay("IN", params, (pb,), _W["data"])
    a, b = half_stats(rows)
    return combo, bp.summarize(rows, _days("IN")), a, b


def _init_grid_worker() -> None:
    _W["data"] = {"c5": load_candles("Min5"), "c15": load_candles("Min15"), "c1h": load_candles("Min60"), "reg": load_regime_series()}


def _neighbors(combo: dict[str, Any], grid: dict[str, list[Any]]) -> list[dict[str, Any]]:
    out = []
    for k, vals in grid.items():
        i = vals.index(combo[k])
        for j in (i - 1, i + 1):
            if 0 <= j < len(vals):
                out.append({**combo, k: vals[j]})
    return out


def cmd_grid(args: argparse.Namespace) -> None:
    pb = args.playbook
    base = json.load(open(args.params)).get("params", {}) if args.params else {}
    grid = GRIDS[pb]
    keys = list(grid)
    combos = [dict(zip(keys, vals)) for vals in itertools.product(*(grid[k] for k in keys))]
    print(f"Grid {pb} di IN-SAMPLE saja: {len(combos)} kombinasi (paruh A < {IN_HALF_SPLIT} ≤ paruh B)")
    with ProcessPoolExecutor(max_workers=args.workers, initializer=_init_grid_worker) as ex:
        results = list(ex.map(_grid_job, [(pb, c, base) for c in combos]))
    pf_of = {json.dumps(c, sort_keys=True): s["pf"] or 0 for c, s, _, _ in results}
    results.sort(key=lambda r: -(r[1]["avg_r"] or -9))
    print(f"{'kombinasi':52}{'n':>5}{'isi%':>6}{'WR%':>6}{'avgR':>8}{'PF':>6}{'PF_A':>6}{'PF_B':>6}{'tetangga':>9}{'maxDD':>7}{'bln%':>7}")
    for combo, s, a, b in results:
        nb = [pf_of[json.dumps(n, sort_keys=True)] for n in _neighbors(combo, grid)]
        label = ", ".join(f"{k}={v}" for k, v in combo.items())
        print(f"{label:52}{s['n']:>5}{(s['fill_rate'] or 0):>6.0f}{(s['win_rate'] or 0):>6.1f}{(s['avg_r'] or 0):>8.3f}"
              f"{(s['pf'] or 0):>6.2f}{(a['pf'] or 0):>6.2f}{(b['pf'] or 0):>6.2f}{(min(nb) if nb else 0):>9.2f}"
              f"{s['max_dd_r']:>7.2f}{(s['best_month_share_pct'] or 0):>7.0f}")


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=list(SOURCES), default=SOURCE, help="sumber data (default mexc)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--base-url", default="https://contract.mexc.fm")
    f.add_argument("--start", default=None)
    f.add_argument("--end", default=None)
    r = sub.add_parser("regime")
    r.add_argument("--workers", type=int, default=6)
    rn = sub.add_parser("run")
    rn.add_argument("--sample", choices=sorted({k for src in SOURCES.values() for k in src["splits"]}), required=True)
    rn.add_argument("--params", default=None)
    rn.add_argument("--csv", default=None)
    rn.add_argument("--save", action="store_true")
    rn.add_argument("--playbooks", default="P1,P2,P3", help="mis. P2 atau P2,P3 (OOS hanya untuk yang lolos IS)")
    rn.add_argument("--notes", default=None)
    g = sub.add_parser("grid")
    g.add_argument("--playbook", choices=["P1", "P2", "P3"], required=True)
    g.add_argument("--params", default=None)
    g.add_argument("--workers", type=int, default=6)
    args = ap.parse_args(argv)
    _apply_source(args.source)
    if args.cmd == "fetch":
        if SOURCE == "binance":
            cmd_fetch_binance(args)
        else:
            args.start = args.start or DATA_START
            asyncio.run(cmd_fetch(args))
    elif args.cmd == "regime":
        cmd_regime(args)
    elif args.cmd == "run":
        if SOURCE != "mexc" and args.save:
            sys.exit("--save hanya untuk data MEXC; validasi Binance tidak disimpan ke DB.")
        cmd_run(args)
    else:
        if SOURCE != "mexc":
            sys.exit("Grid hanya boleh di in-sample MEXC; data Binance khusus validasi parameter terkunci.")
        cmd_grid(args)


if __name__ == "__main__":
    main()
