# BTC Desk — Rencana Desain (Draft)

> Status: **B1 live di VPS sejak 2026-12-14**. **B2 selesai di kode lokal (2026-12-14, belum di-deploy)**, sudah didesain ulang sekali (entry limit + SL berbasis ATR 1h). Replay in-sample: **tidak ada yang lolos**: P1 diparkir, P3 gagal di paruh Mei–Agu, P2 lolos in-sample tetapi gagal out-of-sample (PF 0.65), dan validasi Binance 2020–2025 memastikan P2/P3 tidak punya keunggulan (PF 0.94 / 0.91) (lihat 7.2–7.4). B3–B4 belum dikerjakan. Ringkasan implementasi B1 di bagian 7.1.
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
| **B2** Detektor mode sinyal | P1–P3 mencatat kandidat ke jurnal tanpa order; replay data 5m (1m MEXC hanya tersedia ±30 hari) dengan pemisahan in-sample / out-of-sample | Tidak | Frekuensi & kualitas kandidat masuk akal; tidak ada parameter yang hanya bagus di in-sample |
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

### 7.2 Implementasi B2 (2026-12-14, lokal)

**Kode**
- `app/core/btc_playbooks.py`: detektor murni P1–P3, pelacak kandidat per candle 5m (`advance_candidate`), statistik (`summarize`, simulasi rem B3 `apply_b3_brakes`), mesin replay (`run_replay`). Fungsi yang sama dipakai live dan replay; ada test paritas.
- `app/core/btc_journal.py`: tabel `btc_playbook_candidates` (LIVE/REPLAY) dan `btc_replay_runs`, siklus live `run_playbook_cycle`.
- Loop `_btc_playbook_loop` di `dashboard.py`: tiap candle 5m ditutup +20 detik (setelah snapshot regime 15m), hanya bila scheduler aktif dan setting `btc_playbook_detector_enabled` (default true). Tanpa order, AI, atau Telegram.
- Skrip `scripts/replay_btc_playbooks.py` (`fetch` → `regime` → `run`/`grid`), cache di `data/btc_klines/` (gitignored).
- API `GET /api/btc/playbooks/summary`, `GET /api/btc/playbooks/candidates`, `POST /api/btc/playbooks/settings`, `POST /api/btc/playbooks/refresh`; bagian "Playbook BTC" di `/btc`.
- Migrasi `update_database/20261214_btc_desk_playbook_journal.sql`, test `tests/test_btc_playbooks.py`.

**Aturan versi pertama** (`pv-1a903a18`; digantikan desain ulang di 7.3)
- Umum: detektor diam saat SHOCK/UNKNOWN atau snapshot > 40 menit; SL 0.15–1.5% dari entry; satu kandidat terbuka per playbook. Biaya = paper broker (entry & keluar SL/trailing/waktu: taker 0.02% + slippage 0.03%; keluar TP: maker 0%). SL dan target di candle 5m yang sama → SL dulu.
- P1: pemicu candle 15m. Sweep PDL/PDH, high/low sesi lalu, atau open mingguan sedalam 0.05–1.0 ATR15 dalam 6 candle, reclaim di candle terakhir, volume ≥ 2× SMA20. SL = ujung wick ± 0.5 ATR. TP1 = 1R (tutup 50%, SL ke BE), TP2 = sisi seberang range (≥ 2R). Batas 8 jam. Regime RANGE/SEPI/MIXED; saat TREND hanya searah di PDH/PDL/open mingguan.
- P2: TREND_UP/DOWN, `htf_bias` tidak berlawanan, EMA20 1h vs EMA50 1h searah. Pullback dalam 4 candle 15m ke EMA20 1h ± 0.25 ATR1h atau VWAP ± 0.1%, candle pembalik 15m (tembus high/low sebelumnya). SL = swing 6 candle ± 0.2 ATR15, minimal 0.45%. Level kunci berlawanan ≥ 1.5R. TP 2R; di +1.5R SL dikunci +0.5R lalu trailing 3 candle 15m. Batas 12 jam.
- P3: box 16 candle 15m ≤ 3.5 ATR, SQUEEZE dalam 4 jam sebelum breakout, close 15m tembus box ± 0.1 ATR, volume ≥ 2×, body ≥ 50%. Retest 5m ke tepi box dalam 2 jam, batal jika close 15m kembali ke tengah box. SL = tengah box. BE di +1R, chandelier 2 ATR di +2R, batas 8R / 24 jam.

**Replay**
- Data MEXC (`contract.mexc.fm`): 5m/15m mulai 18 Des 2025. In-sample 2026-01-01 → 2026-09-01 (243 hari), out-of-sample 2026-09-01 → 2026-12-14.
- Snapshot regime B1 dihitung ulang tiap close 15m. SHOCK direkonstruksi dari detektor BTC Radar (ambang 1.5%, TTL 45 menit) pada close 15m. Sebaran in+out: TREND_DOWN 22%, SHOCK 19%, TREND_UP 18%, SQUEEZE 17%, RANGE 10%, SEPI 8%, MIXED 6%.
- Grid ditetapkan sebelum melihat hasil, hanya di in-sample: P1 24 kombinasi, P2 18, P3 18.

**Hasil in-sample (parameter terbaik)**

| Playbook | n | /hari | WR | avg R | PF | maks DD | Catatan |
|---|---|---|---|---|---|---|---|
| P1 | 35 | 0.14 | 54% | −0.21 | 0.66 | −7.5R | semua 24 kombinasi negatif |
| P2 | 105 | 0.43 | 47% | −0.01 | 0.99 | −9.5R | membaik seiring SL minimum dilebarkan; SHORT +0.20R vs LONG −0.24R |
| P3 | 43 | 0.18 | 30% | +0.13 | 1.21 | −8.0R | puncak terisolasi: tetangga grid PF < 1.0; Feb menyumbang 108% total R |
| Gabungan + rem B3 | 174 | 0.72 | 44% | +0.01 | 1.01 | −15.1R | |

**Status B2: belum lolos.** Tidak ada playbook yang memenuhi kriteria in-sample (PF ≥ 1.2, expectancy ≥ +0.10R, ketahanan tetangga, tidak bergantung satu bulan). Out-of-sample **belum dijalankan** supaya tetap bersih untuk desain berikutnya. Loop live tetap mencatat ketiga playbook sebagai data forward. `PLAYBOOK_STATUS` di kode memberi tahu UI/B3 statusnya.

Temuan utama: biaya round-trip ±0.10% setara ±0.4R pada SL BTC 0.25%, sehingga setup ber-SL sempit hampir pasti kalah. SL minimum yang lebih lebar konsisten membaik di P2 maupun P3.

### 7.3 Desain ulang B2 (2026-12-14, lokal)

Alasan: R kotor P2 (+0.13R, PF 1.25) dan P3 (+0.39R, PF 1.83) positif, tetapi habis dimakan biaya entry market dan SL sempit.

**Perubahan**
- Semua kandidat menjadi **order limit di atas kertas**: status `PENDING` → terisi (`OPEN`) hanya bila candle 5m **menembus** harga limit → `CLOSED`; atau `NO_FILL` bila kedaluwarsa (`EXPIRED`) atau harga lari ke target sebelum retest (`TARGET_FIRST`).
  - Di candle pengisian hanya SL yang diperiksa (konservatif).
  - Batas waktu dihitung sejak terisi.
  - Biaya: entry limit dan TP kena maker 0%; keluar lewat SL/trailing/waktu kena taker 0.02% + slippage 0.03%.
- **SL minimal k × ATR 1h.** SL struktur yang lebih sempit dilebarkan, bukan kandidatnya dibuang. Batas SL maksimal 2.0%.
- **Harga limit:**
  - P1: di level yang di-reclaim, berlaku 1 jam.
  - P2: di 50% badan candle pemicu, berlaku 1 jam.
  - P3: di tepi box + 0.1 ATR15, dipasang saat candle breakout 15m ditutup, berlaku 2 jam. Pemicu retest 5m dan pembatalan "kembali ke tengah box" dihapus karena limit di tepi box sudah mewakilinya.
- **P1 diparkir:** `LIVE_PLAYBOOKS = ("P2", "P3")`, sehingga loop live tidak lagi mencatat P1.
- **Disiplin penyetelan:** grid ditetapkan sebelum hasil dilihat; in-sample dibelah dua (A: Jan–Apr, B: Mei–Agu) dan keduanya wajib PF > 1.0; PF tetangga grid minimal 1.0; tingkat order terisi ≥ 40%.

**Hasil in-sample** (`pv-5ed6462b`, replay run #2 di DB lokal)

| Playbook | Varian | Trade | Terisi | /hari | WR | avg R | PF | PF paruh A / B | PF tetangga min | maks DD | bulan terbesar |
|---|---|---|---|---|---|---|---|---|---|---|---|
| P1 | k 1.0 (satu varian) | 31 | 76% | 0.13 | 52% | −0.16 | 0.72 | 0.80 / 0.60 | – | −6.1R | – |
| P2 | k 1.5, htf tidak berlawanan, TP 2.5R | 43 | 72% | 0.18 | 49% | +0.28 | 1.57 | 1.92 / 1.15 | 1.18 | −2.8R | Jan 71% |
| P3 | k 1.5, squeeze dari regime, box ≤ 3.5 ATR | 43 | 70% | 0.18 | 37% | +0.23 | 1.42 | 2.04 / 0.89 | 0.90 | −5.3R | 56% |

Grid P2 dan P3 masing-masing 12 kombinasi. Pola yang konsisten: k = 0.75 rugi di semua kombinasi, k = 1.0 sekitar impas, k = 1.5 terbaik. Karena k = 1.5 berada di **ujung grid**, kemungkinan ada nilai lebih tinggi yang lebih baik, tetapi grid sengaja tidak diperluas.

**Status: belum lolos.**
- **P2** memenuhi PF, expectancy, kedua paruh, tetangga, dan tingkat terisi, tetapi **gagal** di dua kriteria: Januari menyumbang 71% total R (batas 50%) dan frekuensi 0.18/hari (batas 0.2). Tanpa Januari, P2 hanya ±+0.1R/trade.
- **P3** gagal di paruh B.
- **P1** diparkir.

**Out-of-sample P2** (atas keputusan user, dijalankan sekali; parameter tetap `pv-5ed6462b`, replay run #3): 25 trade, 83% order terisi, 0.24/hari, WR 44%, **avg −0.18R, PF 0.65**, total −4.6R, maks DD −7.0R, losing streak 7. Per bulan: Sep +1.2R, Okt −5.2R, Nov −0.6R. Kerugian datang dari SHORT di TREND_DOWN (19 trade, −0.35R); di in-sample sisi ini justru +0.44R. **P2 gagal.** Data OOS tidak dipakai untuk menyetel ulang, karena itu sama saja menjadikannya in-sample.

**Kesimpulan B2:** tidak ada playbook yang lolos. Loop live tetap mencatat P2/P3 sebagai sinyal saja (data forward, tanpa efek ke trading). B3 (eksekusi) tidak boleh dimulai di atas playbook ini.

### 7.4 Validasi multi-tahun di arsip Binance (2026-12-14)

Tujuannya memeriksa apakah P2/P3 punya keunggulan nyata, atau hasil in-sample MEXC 2026 hanya kebetulan. Pengujiannya **tanpa menyetel apa pun**: parameter tetap `pv-5ed6462b` dan biaya MEXC.

**Data dan cara kerja**
- Data: arsip publik BTCUSDT perpetual dari `data.binance.vision`. API Binance diblokir dari jaringan lokal, tetapi arsipnya bisa diakses.
- Periode: candle 2020-01 → 2025-11, tanpa celah. Periode validasi 2020-05-01 → 2025-12-01; empat bulan pertama dipakai untuk pemanasan indikator harian B1.
- Seri regime B1 dihitung ulang: 195.937 snapshot (±50 menit dengan 8 proses).
- Perintah: `scripts/replay_btc_playbooks.py --source binance {fetch,regime,run --sample VAL}`. Cache disimpan di `data/btc_klines/binance/`.
- Grid dan `--save` diblokir untuk sumber ini.
- Kriteria konsistensi ditetapkan **sebelum** melihat hasil: PF > 1 di minimal 4 dari 6 tahun, dan PF total ≥ 1.2.

**Hasil**

| | Trade | /hari | Terisi | WR | avg R | PF | total R | maks DD | Tahun dengan PF > 1 |
|---|---|---|---|---|---|---|---|---|---|
| P2 | 350 | 0.17 | 81% | 41% | −0.03 | 0.94 | −10.3 | −32.4R | 1 dari 6 (hanya 2024: PF 1.43) |
| P3 | 509 | 0.25 | 75% | 27% | −0.05 | 0.91 | −25.2 | −39.5R | 1 dari 6 (hanya 2024: PF 1.01) |

PF per tahun:
- P2: 2020 0.71 · 2021 0.79 · 2022 0.80 · 2023 0.95 · 2024 1.43 · 2025 0.86
- P3: 2020 0.96 · 2021 0.92 · 2022 0.97 · 2023 0.93 · 2024 1.01 · 2025 0.75

Tidak ada pola regime, sesi, atau arah yang konsisten.

**Kesimpulan: kedua playbook TIDAK KONSISTEN.** Hasil MEXC 2026 (P2 PF 1.57) adalah tahun yang beruntung, bukan keunggulan yang bertahan. Hasil ini menutup P1–P3 dalam bentuk sekarang. Dengan entry limit dan SL lebar, R kotornya hanya mendekati impas, sehingga yang tersisa praktis hanya biaya.

Ide playbook baru tetap boleh diuji dengan protokol ini:
- ide ditetapkan sebelum melihat hasil;
- penyetelan hanya di Binance 2020–2023;
- validasi sekali di Binance 2024–Nov 2025;
- MEXC 2026 sebagai uji tambahan.

### 7.5 T1 "Breakout R:R Tinggi" (2026-12-14, riset; branch `btc_desk_t1`)

T1 terinspirasi dari pola yang terlihat pada track record publik bot BTC Jalur Sukses: win rate ±20%, R:R tetap 1:2.6–1:7, sekitar 0.2–0.5 trade/hari, dan tidak untung saat pasar sideways. Aturan Jalur Sukses sendiri tidak dipublikasikan, jadi yang diuji adalah **jenis strateginya**, bukan tiruan.

**Aturan** (`app/core/btc_breakout.py`, backtest `scripts/backtest_btc_breakout.py`, test `tests/test_btc_breakout.py`)
- Saat flat, di setiap close candle sinyal dipasang dua order stop: di tertinggi dan terendah kanal Donchian N candle.
- SL = k × ATR14 timeframe sinyal. TP limit tetap di R × risiko. Tanpa trailing. Batas waktu 7 hari. Hanya satu posisi.
- Simulasi per candle 5m:
  - candle yang menyentuh kedua order sekaligus = tidak terisi;
  - di candle pengisian hanya SL yang diperiksa;
  - setelah itu SL diperiksa dulu baru TP.
- Biaya: entry stop, SL, dan keluar karena waktu = taker 0.02% + slippage 0.03%; TP = maker 0%. **Funding Binance historis** dihitung tiap 8 jam; untuk MEXC 2026 dipakai funding Binance sebagai pendekatan.

**Protokol** (ditetapkan sebelum hasil terlihat)
1. Grid 16 kombinasi: tf {1h, 4h} × kanal {20, 55} × SL {1, 2} ATR × TP {3R, 5R}, hanya di DEV = Binance Feb 2020–2023.
2. Kombinasi lolos bila PF > 1 di ≥ 3 dari 4 tahun dan semua tetangganya PF > 1. Dari yang lolos, dipilih avg R tertinggi.
3. Validasi sekali di Binance 2024–Nov 2025, dengan kriteria PF ≥ 1.2 dan tidak ada tahun yang menyumbang > 50% total R.
4. MEXC 2026 sebagai uji tambahan.

**Hasil grid DEV.** Hanya satu kombinasi yang lolos: **4h, kanal 55, SL 2 ATR, TP 5R** (`LOCKED_PARAMS`). Polanya konsisten dengan teori trend-following: semua varian 1h dengan SL 1 ATR rugi besar, sedangkan varian yang lebih lambat lebih baik. Catatan: kombinasi terpilih ada di ujung grid (nilai terbesar untuk setiap parameter).

| Periode | Trade | /hari | WR | avg R | PF | Total | Maks DD | Kalah beruntun |
|---|---|---|---|---|---|---|---|---|
| DEV Binance 2020–2023 | 206 | 0.14 | 31% | +0.17 | 1.24 | +35.9R | −17.1R | 9 |
| **VAL Binance 2024–Nov 2025** | 107 | 0.15 | 34% | +0.17 | 1.25 | +17.8R | −12.6R | 8 |
| MEXC 2026 | 53 | 0.15 | 32% | +0.15 | 1.21 | +8.1R | −10.6R | 9 |

Rincian:
- PF per tahun: 2020 1.55 · 2021 0.87 · 2022 1.12 · 2023 1.50 · 2024 1.23 · 2025 1.28 · 2026 (MEXC) 1.21. Enam dari tujuh tahun positif.
- Biaya ±0.04R per trade; funding +0.01R (VAL) dan −0.005R (MEXC).
- Arah: di VAL (pasar naik) LONG PF 1.56 dan SHORT 0.91. Di MEXC 2026 (BTC turun ±40%) LONG 0.90 dan SHORT 1.50. Keduanya untung saat searah tren, sesuai sifat trend-following.

**Status: kriteria validasi literal GAGAL, keputusan di tangan user.**
- Tahun 2025 menyumbang 53% total R VAL (batasnya 50%). Kriteria ini cacat untuk jendela 2 tahun: bila kedua tahun positif, salah satunya hampir pasti ≥ 50%. Pembagian 47/53 sebenarnya sudah serata mungkin. Meski begitu, kriterianya tidak diubah setelah hasil terlihat.
- **Risiko konsentrasi yang nyata:** Februari 2024 saja menyumbang +14.1R dari +17.8R VAL. Tanpa bulan itu, VAL hanya +3.7R (±+0.03R per trade). Di DEV, tanpa bulan terbaik total tetap +24.8R.
- **Signifikansi statistik masih tipis.** Gabungan 366 trade dengan rata-rata ±0.17R, perkiraan t ≈ 1.9.
- **Sifatnya swing, bukan intraday:** posisi dipegang sampai 7 hari dan ±30% keluar karena batas waktu.

### 7.6 T2 "Premium Ekstrem Contrarian" (2026-12-14, riset; branch `btc_desk_t2`) — GAGAL

**Ide:** saat perpetual terlalu mahal atau terlalu murah dibanding spot, posisi di sisi itu sedang terlalu ramai, jadi trade diambil ke arah sebaliknya.

**Kenapa memakai premium index, bukan funding:** funding Binance BTC tertahan di 0.01% hampir separuh waktu dan tidak pernah di atas 0.01% sepanjang 2025–2026. Karena itu sinyal diambil dari **premium index 1h** (arsip `premiumIndexKlines`, 60.431 jam, 2020-01 → 2026-11).

**Aturan** (`app/core/btc_basis.py`, `scripts/backtest_btc_basis.py`, `tests/test_btc_basis.py`)
- Premium diukur sebagai persentil bergulir 720 jam.
- Persentil ≥ q → SHORT; persentil ≤ 100 − q → LONG.
- Maksimal satu trade per episode. Episode selesai saat persentil kembali < 90 (sisi short) atau > 10 (sisi long).
- Konfirmasi opsional: close 1h menembus low/high candle sebelumnya.
- Entry market di close 1h. SL = k × ATR14 1h. TP limit = R × risiko. Batas waktu 48 jam. Biaya dan funding dihitung sama seperti T1.

**Grid DEV 2020–2023** (16 kombinasi; syarat lolos: n ≥ 80, PF > 1 di ≥ 3 dari 4 tahun, semua tetangga PF > 1)
- Empat kombinasi lolos, semuanya memakai konfirmasi; varian tanpa konfirmasi lemah.
- Terpilih: q 97.5, dengan konfirmasi, SL 1.5 ATR, TP 2.5R. Hasil DEV: n 411, PF 1.20, PF per tahun 1.36 / 1.07 / 1.14 / 1.33.

**Validasi**

| Periode | Trade | /hari | WR | avg R | PF | Total | Maks DD | Korelasi bulanan dengan T1 |
|---|---|---|---|---|---|---|---|---|
| VAL Binance 2024–Nov 2025 | 209 | 0.30 | 37% | +0.035 | 1.05 | +7.3R | −14.2R | −0.37 |
| MEXC 2026 | 86 | 0.25 | 33% | −0.007 | 0.99 | −0.6R | −18.7R | +0.57 |

- PF VAL per tahun: 2024 1.11, 2025 0.99.
- Bulan terbaik (Mei 2024, +10R) lebih besar dari total R VAL.
- **Gagal** di semua kriteria kecuali jumlah trade. R kotor masih positif (±+0.1R), tetapi habis oleh biaya entry market (±0.08R per trade).
- Korelasi dengan T1 tidak stabil (−0.37 lalu +0.57), jadi sifat "pelengkap T1" juga tidak terbukti.
- Catatan deskriptif saja, **bukan untuk disetel**: sisi SHORT positif di VAL (PF 1.20) dan di MEXC (PF 1.51), sedangkan sisi LONG negatif. Pola ini baru boleh diuji sebagai hipotesis baru dengan data forward, karena semua data historis sudah terpakai.

### 7.7 Filter anti-sideways untuk T1 (2026-12-14, riset; branch `btc_desk_t1_filter`) — tidak ada yang lolos

**Tujuan:** mengurangi kerugian T1 saat pasar sideways. Parameter T1 tetap terkunci. Tiga filter diuji, masing-masing dengan **satu nilai standar literatur, tanpa grid**:
- **ma200:** LONG hanya bila close harian terakhir > MA200 harian; SHORT hanya bila di bawahnya.
- **er:** Kaufman Efficiency Ratio 10 candle 4h ≥ 0.3.
- **adx:** ADX14 Wilder 4h ≥ 20.

**Periode:** Binance 2020-08 → 2025-11 ditambah MEXC 2026. Candle harian untuk MA200 = Binance, disambung MEXC mulai Desember 2025.

**Kriteria** (ditetapkan sebelum hasil terlihat):
- PF lebih baik dari T1 tanpa filter di ≥ 5 dari 7 tahun;
- maks DD turun;
- kalah beruntun turun;
- total R tahun tren (2020, 2024, 2026) tetap ≥ 75%.

Bila lebih dari satu filter lolos, dipilih yang paling sederhana. Perintah: `scripts/backtest_btc_breakout.py filters`.

| | Trade | WR | avg R | PF | Total | Maks DD | Kalah beruntun | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 | 2026 | Hasil |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tanpa filter | 338 | 32% | +0.165 | 1.24 | +55.7R | −17.1R | 9 | 1.98 | 0.87 | 1.12 | 1.50 | 1.23 | 1.28 | 1.21 | — |
| ma200 | 202 | 32% | +0.209 | 1.30 | +42.2R | −19.8R | 9 | 3.04 | 0.55 | 1.60 | 1.39 | 1.09 | 0.94 | 2.11 | gagal (3/7 tahun, DD naik) |
| er | 297 | 32% | +0.149 | 1.21 | +44.1R | −16.4R | 10 | 1.94 | 0.64 | 1.35 | 1.59 | 1.32 | 1.11 | 1.16 | gagal (3/7 tahun, streak naik) |
| adx | 283 | 35% | +0.221 | 1.34 | +62.6R | −15.3R | 8 | 2.68 | 0.88 | 1.06 | 2.07 | 1.11 | 1.65 | 1.12 | gagal tipis (4/7 tahun; syarat lain lolos) |

**Kesimpulan:** T1 tetap **tanpa filter**.
- Tidak ada filter yang memperbaiki 2021, tahun yang paling bolak-balik (0.55 / 0.64 / 0.88 vs 0.87 tanpa filter). Artinya kerugian di pasar bolak-balik tidak bisa dihindari dengan indikator sederhana; itu memang ongkos trend-following.
- ADX paling dekat lolos (PF 1.34, DD dan streak lebih baik, total R lebih tinggi), tetapi gagal di syarat utama: hanya 4 dari 7 tahun yang membaik.
- Karena semua data historis sudah terpakai, ADX tidak boleh "diloloskan" sekarang. Bila ingin dikejar, ADX hanya boleh dicatat **berdampingan dengan T1 di paper forward** sebagai pembanding.

### 7.8 Paper forward T1 dan T1 + ADX (2026-12-14, lokal; branch `btc_desk_t1_paper`)

**Tujuan:** mengumpulkan data baru yang belum pernah dilihat. Dua varian dicatat bersamaan dari data yang sama:
- **T1:** tanpa filter.
- **T1A:** dengan ADX14 4h ≥ 20.

Parameter keduanya terkunci: kanal 55 candle 4h, SL 2 × ATR14, TP 5R, maks 168 jam. Tanpa order nyata, tanpa AI, tanpa Telegram.

**Cara kerja (`app/core/btc_t1_paper.py`):**
- Loop `_btc_t1_paper_loop` berjalan setiap candle 5m tutup + 25 detik. Hanya aktif bila scheduler aktif dan setting `btc_t1_paper_enabled` bernilai true (default true).
- Tanggal mulai dikunci satu kali saat siklus pertama (`btc_t1_paper_start_ts`, dibulatkan ke close 5m). Order pertama baru dipasang di close candle 4h berikutnya.
- Data MEXC disimpan di cache memori dan diambil bertahap:
  - candle 5m sejak tanggal mulai;
  - 300 candle 4h untuk pemanasan kanal, ATR, dan ADX;
  - riwayat funding `/funding_rate/history`.
- Setiap siklus memutar ulang **`btc_breakout.run_breakout` yang sama dengan backtest**, dari tanggal mulai sampai data terakhir. Opsi `state` mengembalikan posisi terbuka dan order stop yang sedang terpasang.
- Hasil di-upsert ke `btc_playbook_candidates` dengan `source = PAPER`, `playbook = T1/T1A`, dan `dedupe_key = varian:filled_ts:sisi`. Tidak ada migrasi baru.
- Trade yang sudah CLOSED tidak pernah ditimpa. Bila hasil ulang berbeda, selisihnya dicatat sebagai masalah paritas dan muncul di UI serta log. Posisi OPEN yang hilang dari hasil ulang ditandai VOID.
- Modal virtual 1.000 USDT per varian, risiko 1% per trade, majemuk (`btc_t1_paper_capital` / `btc_t1_paper_risk_pct`).
- API: `/api/btc/t1-paper/{summary,trades,settings,refresh}`. Bagian "Paper T1 · Breakout 4h" di `/btc`.
- Detektor live B2 dimatikan (`LIVE_PLAYBOOKS = ()`). Loop B2 tidak lagi mengambil data selama tidak ada kandidat yang terbuka. Bagian B2 di `/btc` menjadi arsip riset.

**Paritas yang sudah diverifikasi:**
- Data live MEXC 2026-10-01 → 2026-12-14 dibandingkan dengan backtest di atas cache riset MEXC. Kedua varian menghasilkan 11 trade dengan waktu isi, arah, entry, hasil, dan R kotor yang identik.
- Selisih R bersih hanya dari funding (±0.003R total), karena backtest riset memakai funding Binance dan paper memakai funding MEXC.
- Simulasi lengkap butuh ±0,04 detik per siklus. Pengambilan bertahap butuh ±0,6 detik.

**Kriteria evaluasi** (ditetapkan sebelum data terkumpul):
- Tiga bulan pertama hanya untuk cek paritas dan teknis. Frekuensi ±4–5 trade per bulan terlalu sedikit untuk menilai edge.
- Penilaian dilakukan setelah tiap varian punya ≥ 30 trade (±6–7 bulan). Kandidat untuk B3 (eksekusi): PF ≥ 1.1 **dan** rata-rata R > 0. Pemenangnya ditentukan lewat perbandingan T1 vs T1A.
- Pembanding dari backtest 2020-08 → 2026:
  - T1: avg R +0.165, PF 1.24, maks DD −17.1R, ±4.6 trade/bulan.
  - T1A: avg R +0.221, PF 1.34, maks DD −15.3R, ±3.9 trade/bulan.

### 7.9 T3 "TSMOM harian + volatility targeting" (2026-12-14, riset; branch `btc_desk_tsmom`) — GAGAL validasi

`app/core/btc_tsmom.py` + `scripts/backtest_btc_tsmom.py`. Skor = rata-rata tanda return 20/60/120 hari. Eksposur = skor x 40% / vol 30 hari (maks 2x), biaya taker+slippage atas perubahan eksposur, funding Binance, eksposur ikut bergeser dengan harga antar rebalance. Protokol ada di docstring skrip (ditetapkan sebelum hasil dilihat).

- **Grid DEV (Binance 2020-05 → 2023-12):** 3 dari 8 kombinasi lolos. Terpilih ensemble 20/60/120, long-flat, rebalance harian dengan pita 25%: Sharpe 1.51 vs buy-and-hold ber-vol-target 0.98, maxDD −22.9% vs −63.1%. 2022 tetap −10.8%. Semua varian long-short dan mingguan lebih buruk.
- **VAL (Binance 2024-01 → 2025-11), dijalankan sekali:** Sharpe 0.89 (buy-and-hold 0.84), maxDD −23.1% vs −37.5%, tetapi 2025 = −6.9% → **GAGAL** menurut kriteria "tidak ada tahun negatif".
- **MEXC 2026:** −2.7% (Sharpe −0.17) vs buy-and-hold −55.2%. Strategi sebagian besar flat selama tren turun.
- Korelasi return harian dengan T1 terkunci +0.17 s.d. +0.23. Gabungan 50/50: DEV 1.37, VAL 1.01, MEXC 0.25.
- Kesimpulan: keunggulannya terutama **mengurangi drawdown** dibanding memegang BTC, bukan menghasilkan return di atasnya (Sharpe VAL hampir sama dengan pembanding). Parameter tidak disetel ulang setelah melihat VAL.

## 8. Deploy

- Dikembangkan di lokal; VPS dan epoch alt tetap berjalan.
- Setiap tahap di-deploy sebagai tambahan (migrasi SQL baru di `update_database/`, tidak mengubah data alt). Ikuti `docs/deploy-updates-routine-prompt.md` termasuk backup DB.

## 9. Pertanyaan terbuka

1. Gaya utama: intraday (15m–1h) sebagai default, atau ada porsi scalping 5m?
2. Risiko per trade lane BTC: 0.5% atau sama dengan alt (1%)?
3. Equity paper BTC: akun virtual terpisah atau berbagi equity dengan alt?
4. Ukuran hasil tetap USDT (USDT-M), atau juga ditampilkan dalam BTC?
5. ~~Endpoint open interest publik MEXC~~ — terjawab: tersedia lewat `holdVol` di ticker (lihat bagian 6).
