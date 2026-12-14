# BTC Desk — Rencana Desain (Draft)

> Status: **B1 selesai di kode (2026-12-13, belum di-deploy)**; B2–B4 belum dikerjakan. Ringkasan implementasi B1 di bagian 7.1.
> Basis: arsitektur yang ada di [HANDOVER.md](HANDOVER.md) dan [ai_automation_implementation_plan.md](ai_automation_implementation_plan.md).
> Tidak mengubah apa pun di LIVE (Phase 6 tetap terkunci) dan tidak me-reset epoch paper alt yang berjalan sejak 2026-12-13.

## 1. Tujuan

Modul khusus untuk trading futures **BTC_USDT** (MEXC USDT-M) yang:

1. Membaca kondisi BTC secara deterministik (regime, level kunci, sesi, funding/OI).
2. Mencari setup BTC lewat beberapa *playbook* yang jelas dan hanya aktif di regime yang cocok.
3. Memakai AI sebagai **hakim** (approve/adjust/skip) dan pengelola posisi berbasis event, bukan sebagai pemindai terus-menerus.
4. Menjalankan siklus **"kena SL → cari lagi, kena TP → cari lagi"** dengan rem yang jelas supaya tidak menjadi overtrading.
5. Diuji penuh di **paper shadow** dengan lane dan epoch sendiri, dievaluasi per playbook.

Bukan tujuan: menggantikan scanner alt. BTC Desk berjalan di samping scanner alt dan output regime-nya juga memperkuat filter BTC untuk alt.

## 2. Prinsip

- **Hybrid Deterministic + AI tetap berlaku.** Detektor dan Risk Engine adalah kode; LLM hanya menilai kandidat. AI tidak bisa melewati `risk_engine.py`.
- **Playbook ↔ regime.** Tiap playbook punya daftar regime tempat ia boleh aktif. Di luar itu detektor diam.
- **Hemat LLM.** Paper alt 7–11 Des memakai ±26 panggilan LLM per trade closed. Target BTC Desk: ≤ 5 panggilan per trade closed (1 Judge + Position Manager hanya saat event).
- **Ukur dalam R.** Semua metrik pakai R (PnL bersih ÷ `risk_usdt`), sama dengan `shadow_metrics.py`.
- **Tanpa auto-tuning.** AI boleh mengusulkan perubahan parameter; manusia yang menyetujui.

## 3. Arsitektur

```
WS kline/ticker BTC_USDT
      │
      ▼
[1] BTC Regime Engine  ──────────────►  filter BTC untuk scanner alt (F4/F5/F6)
      │ state: regime, bias, vol, sesi, level, funding/OI
      ▼
[2] Detektor Playbook (P1..P4)  ── kandidat ──►  [3] AI Judge (LLM)
                                                      │ APPROVE / ADJUST / SKIP
                                                      ▼
                                  [4] Re-entry State Machine + Risk Engine (hard)
                                                      │
                                                      ▼
                                  execution_router → paper_broker (lane=BTC)
                                                      │
                                                      ▼
                                  [5] Manajemen posisi per playbook + Position Manager AI (event)
                                                      │
                                                      ▼
                                  Jurnal + shadow_metrics (per playbook × regime × sesi)
```

### 3.1 BTC Regime Engine (deterministik)

Dibangun **di atas** `app/core/market_mover.py` yang sudah ada (`analyze_btc_market_mover`, `detect_btc_intraday_reversal`, profil gaya SCALP/INTRADAY/SWING), bukan menulis ulang.

Dihitung saat candle 15m ditutup (lewat REST publik tepat setelah candle tutup, bukan WS) dan segera saat alert BTC Radar berubah. Output disimpan di tabel `btc_regime_snapshots`.

| Komponen | Isi | Status sekarang |
|---|---|---|
| Regime | `TREND_UP / TREND_DOWN / RANGE / SQUEEZE / SHOCK / SEPI` | Sebagian ada (`TRENDING_UP/DOWN`, `RANGING`, `HIGH_VOLATILITY`, `MIXED`); `SQUEEZE` dari `compression_ratio`, `SEPI` dari Mode Market Sepi |
| Bias HTF | 4h / 1D | Ada (gaya SWING, `macro_day1`) |
| Volatilitas | ATR% + persentil 30 hari | Ada `volatility_state`; persentil baru |
| Sesi | Asia / London / NY (UTC) | Baru |
| Level kunci | High/low hari sebelumnya (PDH/PDL), high/low sesi, open mingguan, VWAP harian | Baru |
| Funding | funding rate + ekstrem | Ada (`fundingRate` dari ticker) |
| Open interest | perubahan OI 1h/4h | Baru — data `holdVol` dari ticker publik (sudah dipakai `event_radar.py`) |

### 3.2 Detektor Playbook (deterministik, event-driven)

| Playbook | Regime aktif | Pemicu (ringkas) | SL | Target / manajemen | Karakter |
|---|---|---|---|---|---|
| **P1 Sweep & Reclaim** | RANGE, SEPI, atau harga di level HTF | Harga menembus PDH/PDL/high-low sesi lalu candle 5m/15m ditutup kembali di dalam, volume di atas rata-rata | Di luar ujung wick + buffer ATR | TP1 tengah range (partial 50%, SL ke BE), TP2 sisi seberang | WR sedang, R:R ~1:2 |
| **P2 Trend Pullback** | TREND_UP / TREND_DOWN | Pullback ke VWAP/EMA20 1h lalu candle pembalik 15m searah trend | Di bawah/atas swing pullback | TP 2–3R, trailing setelah 1.5R | WR sedang, R:R 1:2–3 |
| **P3 Squeeze Breakout & Retest** | SQUEEZE → transisi TREND | Kompresi (BB width / `compression_ratio` rendah) lalu break dengan volume, entry saat retest | Di dalam range lama | Trailing struktur/ATR, tanpa TP tetap (target ≥ 4R) | WR rendah, R:R besar |
| P4 Funding/OI ekstrem (contrarian) | opsional, setelah P1–P3 dievaluasi | Funding ekstrem + OI naik tajam + harga gagal melanjutkan | — | — | — |

Catatan: `prompts/` sudah punya strategi umum (`scalp_liquidity_sweep_reversal`, `trend_pullback`, `intraday_breakout_retest`, `swing_contrarian_squeeze`). Playbook BTC dibuat sebagai varian baru dengan parameter BTC, bukan mengubah yang ada. Replay alt lama menunjukkan pola range/sweep hasilnya buruk; P1 harus dibuktikan khusus untuk BTC sebelum dipercaya.

### 3.3 AI Judge (LLM)

Dipanggil **hanya** saat detektor mengeluarkan kandidat.

Input:
- snapshot regime + level kunci + sesi + funding/OI
- kandidat (playbook, arah, entry, SL, TP, alasan detektor)
- 5–10 trade BTC terakhir dan hasilnya, serta status loop (mis. "2× SL long di level ini hari ini")

Output: `APPROVE / ADJUST / SKIP`, `confidence`, alasan singkat.
- `ADJUST` boleh mempersempit SL atau menggeser entry, **tidak boleh** memperlebar SL atau menaikkan risiko.
- Risk Engine tetap memvalidasi ulang hasil ADJUST.

Bisa memakai ulang `entry_agent.py` dengan prompt baru `prompts/ai_automation/btc_judge.txt`.

### 3.4 Re-entry State Machine

```
SCANNING ──entry──► IN_POSITION
IN_POSITION ──SL──► COOLDOWN ──(waktu habis + struktur baru)──► SCANNING
IN_POSITION ──TP──► CONTINUATION_WATCH ──(trend masih utuh)──► SCANNING (boleh searah)
                                       └─(trend rusak)──────► SCANNING (netral)
siapa pun ──rem harian/mingguan──► HALTED (sampai reset harian/mingguan)
```

Rem (nilai awal, bisa diatur):

| Aturan | Nilai awal |
|---|---|
| Posisi BTC bersamaan | maks. 1, tanpa hedge |
| Cooldown setelah SL | 45 menit **dan** minimal 1 candle 15m baru yang membentuk struktur baru |
| Kunci arah | 2× SL beruntun ke arah yang sama → arah itu dikunci sampai regime berubah |
| Rugi harian | −3R → HALTED sampai 00:00 UTC |
| Trade per hari | maks. 6 |
| Drawdown mingguan | −8R → HALTED sampai Senin 00:00 UTC |
| Risiko per trade | mengikuti `max_risk_per_trade_pct` (saat ini 1%); usulan 0.5% untuk lane BTC |
| Leverage | `order_sizing.effective_paper_leverage` (likuidasi di belakang SL) |

### 3.5 Manajemen posisi

- Aturan dasar per playbook ditulis di kode (partial, BE, trailing) — lihat tabel 3.2.
- `position_manager.py` dipanggil hanya saat event: regime berubah, BTC shock (`detect_btc_intraday_reversal`), funding melonjak, candle 1h ditutup, atau milestone PnL (+1R, +2R).
- Aksi tetap `HOLD / PARTIAL_CLOSE / MOVE_SL / CLOSE_NOW / CANCEL_ORDER`, divalidasi Risk Engine. `MOVE_SL` tidak boleh menjauhkan SL.

## 4. Paper Shadow BTC

- **Lane terpisah**: kolom `lane` (`ALT` / `BTC`) di `paper_positions`, `paper_orders`, `ai_decision_logs`; epoch sendiri `app_settings.automation_paper_epoch_btc`. Epoch alt tidak tersentuh.
- **Metrik** (perluasan `shadow_metrics.py`), dipecah per playbook × regime × sesi:
  - jumlah trade, WR, PF, expectancy (R), max DD (R), losing streak terpanjang
  - panggilan LLM dan token per trade closed
- **Nilai tambah AI**: setiap `SKIP` dari Judge dicatat sebagai *counterfactual* (hasil jika setup tetap diambil dengan aturan dasar). Bandingkan PF "dengan AI" vs "aturan saja".
- **Go/No-Go per playbook**: evaluasi setelah ≥ 30 trade closed per playbook. PF < 1.0 → playbook dimatikan sementara; PF > 1.2 → lanjut. Syarat lane BTC secara umum mengikuti aturan rollout yang ada (50+ trade, PF > 1.2).
- **Integritas jurnal**: hash SHA-256 harian atas trade closed (disimpan di DB, opsional dikirim ke Telegram) supaya data tidak bisa diubah belakangan.
- **Review mingguan AI**: LLM merangkum jurnal dan mengusulkan perubahan parameter → ditampilkan di UI → manusia yang menyetujui.

## 5. UI

- Halaman baru **`/btc`** mengikuti token `frontend/ui_tokens.css` (gaya `/live`), target laptop, Legion Tab Gen 3, iPhone 15 Pro, tema gelap & terang:
  - kartu regime (regime, bias, volatilitas, sesi, funding/OI)
  - peta level kunci
  - status state machine (cooldown timer, arah terkunci, R harian)
  - kandidat terakhir + keputusan Judge
  - jurnal + metrik per playbook
- `/live`: agen "BTC Desk" di Kantor 3D (opsional, belakangan).

## 6. Dampak ke Filter BTC Scanner Alt

Saat ini kondisi BTC dihitung di 5 tempat terpisah: validator (kline BTC per scan di `market_context.btc`), Market Mover (tiap 15 menit), Reversal Radar (polling REST tiap 60 detik), Event Radar (ticker), dan Mode Market Sepi (checkbox manual). Regime Engine menjadi **satu sumber kondisi BTC** yang dibaca semuanya.

### 6.1 Pemetaan

| # | UI sekarang (Scanner → Settings) | Teknis sekarang | Nasib |
|---|---|---|---|
| 1 | **Filter Searah BTC (HTF)** SOFT/STRICT/OFF + **Min Confidence saat BTC Netral** (85) | F6 `validator.py` (`btc_alignment_for`), `pipeline.py` (`_btc_alignment_triage_context`, `apply_btc_alignment_to_hunter`); input hanya EMA bias BTC HTF | **Diganti** → Gerbang Regime BTC |
| 2 | — (hardcoded) | F4 `validator.py`: strategi scalp dilarang melawan BTC jika HTF & LTF searah | **Digabung** ke Gerbang Regime BTC |
| 3 | **BTC Intraday Reversal Radar & Gate** + Ambang Balik Arah (1.5%), Ambang Gate (1.0%), Interval Cek Radar, TTL alert, cooldown | F5 `validator.py`, Rule 5 `invalidation_checker.py`, banner beranda, trigger `BTC_SHOCK` di `scheduler.py` | **Logika tetap**, sumber data pindah ke Regime Engine |
| 4 | **BTC Shock (% / 2-3m)** di Event Radar (0.8%) | `event_radar.py` → `BTC_SHOCK` | **Digabung** dengan #3 |
| 5 | Panel **BTC_USDT Market Mover & Outlook Router AI**, auto-adapt BTC Autopilot, interval auto Market Mover (15 menit) | `market_mover.py` (`analyze_btc_market_mover`, `build_btc_strategy_advisor`) | **Diperluas** menjadi Regime Engine; interval dihapus (dihitung saat candle close) |
| 6 | Checkbox **🌙 Mode Market Sepi** | preset quiet di `runtime_settings.py` | **Tambah opsi** Manual / Otomatis / Off |

### 6.2 Rincian

- **Gerbang Regime BTC (#1, #2)**: fungsi `regime_gate(strategi, arah, snapshot_regime)` menggantikan `btc_alignment_for` dan blok F4. Memakai matriks jenis strategi alt × regime BTC:
  - trend/pullback alt lolos hanya saat BTC `TREND` searah
  - breakout alt dilonggarkan saat BTC `SQUEEZE` / baru pecah
  - scalp/mean-reversion alt lolos saat BTC `RANGE` / `SEPI`
  - semua entry baru ditahan saat BTC `SHOCK`
  - LONG alt diperketat saat BTC menempel PDH/level kunci (SHORT: PDL)
  - UI: dropdown SOFT/STRICT/OFF tetap (arti: ketegasan gerbang); Min Confidence saat Netral tetap.
- **BTC Shock (#3, #4)**: detektor `detect_btc_intraday_reversal` tidak diubah (replay: setup searah BTC saat BTC baru berbalik PF 0.29–0.62). Polling REST diganti WS Regime Engine; hasilnya menjadi state `SHOCK` yang dibaca F5, Rule 5, banner, dan trigger Position Manager. Tiga ambang (0.8% / 1.0% / 1.5%) dikumpulkan dalam satu grup setting "BTC Shock", nilai tidak diubah.
- **Panel Market Mover (#5)**: kartu regime ringkas tetap di beranda, versi lengkap di `/btc`.
- **Mode Market Sepi (#6)**: mode Otomatis aktif saat regime `SEPI` (volatilitas persentil rendah / akhir pekan). Preset longgar tetap sama.
- **Tidak diganti**: F1–F3 (indikator alt sendiri), Event Radar per alt (Price Burst, OI Spike), risk caps, R:R, spread, SL wajib.

### 6.3 Cara pergantian

1. **Mode bayangan dulu**: Regime Engine mencatat keputusan "akan lolos / akan ditolak" di samping filter lama, tanpa memengaruhi scan. Bandingkan lewat replay (`scripts/replay_setups.py`). F6 lama punya bukti replay (searah BTC PF 1.66 vs melawan PF 0.32), jadi gerbang baru harus minimal setara.
2. Setting baru **"Sumber filter BTC: Lama / Regime Engine"** (default Lama).
3. Pergantian dilakukan **bersamaan dengan epoch paper alt yang baru**, setelah epoch sekarang (mulai 2026-12-13) dievaluasi, supaya data epoch tidak tercemar.
4. **Auto-Adapt ikut pindah (keputusan user 2026-12-14).** Saat `btc_filter_source` diganti ke `REGIME`, konteks BTC untuk AI Router (setting `autopilot_auto_adapt_btc`, saat ini `build_btc_context_summary` dari Market Mover yang dihitung tiap scan di `pipeline.py`) juga harus diganti membaca snapshot BTC Desk (`load_latest_regime`: regime, bias, volatilitas/persentil, sesi, level terdekat), dengan fallback ke Market Mover bila snapshot basi. Tujuannya satu sumber kondisi BTC: Router dan validator tidak boleh berbeda pendapat. `_btc_alignment_triage_context` (aturan arah) juga disesuaikan dengan matriks Gerbang Regime. Kerjakan dalam perubahan yang sama dengan pergantian sumber filter, bukan terpisah.

Catatan: open interest BTC sudah tersedia dari field `holdVol` ticker publik MEXC (dipakai `event_radar.py`), jadi bisa langsung masuk B1.

## 7. Tahapan

| Tahap | Isi | Trading? | Selesai jika |
|---|---|---|---|
| **B1** Regime Engine + `/btc` read-only | Perluas `market_mover.py` (SQUEEZE, SEPI, sesi, level, persentil vol, OI); snapshot; halaman `/btc`; filter alt membaca snapshot yang sama | Tidak | Snapshot stabil 1 minggu di VPS, unit test regime & level |
| **B2** Detektor mode sinyal | P1–P3 mencatat kandidat ke jurnal tanpa order; replay data 1m dengan pemisahan in-sample / out-of-sample | Tidak | Frekuensi & kualitas kandidat masuk akal; tidak ada parameter yang hanya bagus di in-sample |
| **B3** AI Judge + paper lane BTC | Judge, state machine, rem, manajemen posisi, lane & epoch BTC, metrik | Paper | Berjalan 24/7 tanpa error; biaya LLM sesuai target |
| **B4** Evaluasi | Go/No-Go per playbook, counterfactual AI | Paper | ≥ 30 trade per playbook dievaluasi |

Live untuk BTC Desk **tidak** dibahas sebelum B4 lolos dan Phase 6 sendiri sudah selesai.

### 7.1 Implementasi B1 (2026-12-13)

- Kode: `app/core/btc_regime.py`, `app/web/btc_routes.py`, loop `_btc_regime_loop` di `app/web/dashboard.py`, halaman `frontend/btc.html` + `btc.js`, test `tests/test_btc_regime.py`, migrasi `update_database/20261213_btc_desk_regime_engine.sql`.
- Regime: SQUEEZE bila kompresi 15m ≤ 0.48; SEPI bila ATR% 1h di persentil ≤ 20 (30 hari); SHOCK bila alert BTC Radar aktif atau volatilitas EXTREME; MIXED dipertahankan untuk transisi.
- Sesi (UTC): Asia 00:00–07:00, London 07:00–13:30, New York 13:30–21:00, Akhir US 21:00–24:00.
- Gerbang Regime memakai bucket strategi TREND / BREAKOUT / SCALP / CONTRARIAN dan setting `btc_alignment_mode` + `btc_alignment_neutral_min_confidence` yang sudah ada. Snapshot basi (> 40 menit) → validator kembali ke filter lama.
- Setting `btc_filter_source` (LEGACY default / REGIME) ada di Settings Scanner → "Sumber Filter BTC".
- Belum di B1 (ditunda): Mode Market Sepi otomatis dari regime SEPI, penggabungan setting ambang BTC Shock, panel Market Mover penuh digantikan. Semuanya menunggu data bayangan.

## 8. Deploy

- Dikembangkan di lokal; VPS dan epoch alt tetap berjalan.
- Setiap tahap di-deploy sebagai tambahan (migrasi SQL baru di `update_database/`, tidak mengubah data alt). Ikuti `docs/deploy-updates-routine-prompt.md` termasuk backup DB.

## 9. Pertanyaan terbuka

1. Gaya utama: intraday (15m–1h) sebagai default, atau ada porsi scalping 5m?
2. Risiko per trade lane BTC: 0.5% atau sama dengan alt (1%)?
3. Equity paper BTC: akun virtual terpisah atau berbagi equity dengan alt?
4. Ukuran hasil tetap USDT (USDT-M), atau juga ditampilkan dalam BTC?
5. ~~Endpoint open interest publik MEXC~~ — terjawab: tersedia lewat `holdVol` di ticker (lihat bagian 6).
