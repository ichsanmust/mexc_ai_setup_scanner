# MEXC AI Setup Scanner

Aplikasi lokal berbasis Python untuk memindai peluang trading **Crypto Futures di MEXC** (menggunakan public market data secara default, serta **opsional** integrasi **MEXC Futures Private API** untuk eksekusi order manual 1-klik dengan konfirmasi & pengaman risiko), menghitung indikator teknikal secara deterministik, mengevaluasi setup menggunakan LLM berformat JSON tervalidasi, menyimpannya ke database **MySQL**, melacak outcome secara berkala, serta menampilkan dashboard lokal lengkap dengan **Candlestick Chart, Volume, & DSS Bressert**.

---

## Fitur Utama

- **Public Market Data, Realtime WebSocket & Opsional Private Futures Order Execution:** Mengambil kontrak USDT-M aktif, ticker 24 jam (`lastPrice`, `fairPrice`, `indexPrice`, `fundingRate`, `holdVol`, dll.), dan candlestick multi-timeframe (`HTF` & `LTF`) dari `https://contract.mexc.com/api/v1/contract/...`, serta mendukung **Realtime WebSocket** (`/ws/events` + relay ke `wss://contract.mexc.com/edge`) untuk live candlestick chart (`push.kline`), live PnL % setup aktif (`push.ticker`), progress scan, dan event order/posisi/saldo privat MEXC (`push.personal.*`). Kredensial `MEXC API Key` & `MEXC API Secret` serta batas risiko disimpan **100% di database MySQL (`app_settings`, terenkripsi Fernet, tanpa fallback `.env`)** dan dapat dikelola langsung dari menu **Settings** (lihat [Bagian 7](#7-integrasi-mexc-private-futures-api-aturan-keamanan--sinkronisasi)). *(Catatan: MEXC public REST tidak menyediakan feed likuidasi; crowding/potensi squeeze dievaluasi dari `funding_rate` + `open_interest_hold_vol`.)*
- **Deterministic Feature Builder:** Menghitung indikator murni dari **candle yang sudah close** (`forming_candle` dipisah sebagai konteks berjalan): EMA 21/50/200 (`ema21_slope_pct`, `ema50_slope_pct`), RSI 14, `prev_rsi14`, **ADX 14 (`adx14`, `plus_di14`, `minus_di14`, `adx_state`) & Choppiness Index 14 (`chop14`)**, **Daily VWAP (`daily_vwap`, `dist_to_vwap_pct`) & Previous Day High/Low (`pdh`, `pdl`)**, ATR 14, Volume MA20 & `volume_ratio`, `compression_ratio`, **DSS Bressert (`10 9 5`, meliputi `dss`, `prev_dss`, `dss_signal`, `prev_dss_signal`, `dss_cross_up`, `dss_cross_down`)**, 3 candle terakhir detail (`recent_candles`) + 15 candle ringkas (`compact_candles_15`), pivot & **S/R Clustering** (`recent_swing_high/low`, `prior_swing_high/low`, `swept_prior_high/low`, `structure_bias`, `nearest_support/resistance`, `nearest_support_touches`/`nearest_resistance_touches`, `support_zones`/`resistance_zones`, `support_is_fallback`/`resistance_is_fallback`), normalisasi OI & basis (`open_interest_usdt`, `oi_to_volume_ratio`, `oi_delta_pct`, `oi_delta_minutes`, `funding_rate_pct`, `funding_extreme`, `mark_index_basis_pct`, `last_fair_diff_pct`), konteks sesi & funding (`session_context`: `ASIA`/`LONDON`/`NY_OVERLAP`/`NY_LATE`, `minutes_to_funding`, `funding_imminent`), ringkasan **Orderbook Depth** (`orderbook`: `spread_pct`, `imbalance_ratio`, `book_bias` khusus kandidat lolos prescreen), **`level_candidates`** (kandidat SL/TP & R:R deterministik), serta konteks pasar global **`market_context.btc` & `relative_strength_vs_btc`** (`rs_1h_pct`, `rs_4h_pct`, `rs_bias`).
- **Per-Strategy Timeframe, Candles & Expiry:** Setiap strategi aktif (baik 1 maupun multi-strategi) otomatis memakai `suggested_htf`, `suggested_ltf`, `suggested_kline_limit`, dan `suggested_expiry_hours` masing-masing dari tabel `strategies` (penarikan kline MEXC terdeduplikasi per `(symbol, interval)` agar hemat request). Pre-filter `Min/Max ATR (%)` memakai baseline `Min15` yang otomatis diskalakan `√(interval/15m)` sesuai LTF strategi.
- **Strategy Registry di MySQL (`strategies`):**
  - Menyimpan nama/kode strategi (bisa diedit mis. akhiran `_SWING`, `_INTRADAY`, `_SCALP`), tipe trading (`trade_style`), estimasi lama trade (`holding_period`), konfigurasi scan per strategi (`suggested_htf`, `suggested_ltf`, `suggested_kline_limit`, `suggested_expiry_hours`), minimum R:R (`min_rr`), toggle aktif/nonaktif (`is_active`), dan isi `prompt_text` (dapat disinkronkan aman dari `prompts/` lewat `POST /api/strategies/sync-prompts` tanpa menimpa kustomisasi kecuali `?force=true`).
  - Bawaan awal (auto-seeded dari `prompts/<strategy>/strategy.json` yang ber-flag `seed_on_startup`):
    - `TREND_PULLBACK` (`INTRADAY`, 4–24 Jam, HTF `Min60` / LTF `Min15`, min R:R `1.8`)
    - `BREAKOUT_MOMENTUM` (`INTRADAY_SWING`, 4–48 Jam, HTF `Min60` / LTF `Min15`, min R:R `2.0`)
    - `MEAN_REVERSION_SCALP` (`SCALP`, 1–6 Jam, HTF `Min30` / LTF `Min5`, min R:R `1.5`)
- **Deterministic Risk & Math Guard + Reasoning-First AI:**
  - Skema output AI (`AISetupDecision`) menempatkan `htf_analysis`, `ltf_trigger_analysis`, dan `checklist` konfluensi sebelum `decision` & level harga, dilengkapi 1× retry otomatis bila JSON/validasi gagal, serta pelacakan `prompt_version` & endpoint kalibrasi `GET /api/analytics/calibration`.
  - **Prescreen Deterministik (`prescreen_for_strategy`) & Hard-Filter Guard (`validator.py`):** Sebelum panggilan LLM, prescreen menyaring cepat pair yang gagal syarat wajib strategi (`TREND_PULLBACK`, `SWING_TREND_PULLBACK`, `BREAKOUT_MOMENTUM`, `INTRADAY_BREAKOUT_RETEST`, `MEAN_REVERSION_SCALP`, `SCALP_LIQUIDITY_SWEEP_REVERSAL`, `SWING_CONTRARIAN_SQUEEZE`). Setelah LLM menjawab, validator menegakkan hard-filter prompt secara deterministik (**F1** HTF `MIXED` wajib `confidence > 85` kecuali mode `AGGRESSIVE`; **F2** larangan `LONG` saat `LTF DSS > 70` dan `SHORT` saat `LTF DSS < 30`; **F3** larangan counter-trend HTF pada `SCALP_LIQUIDITY_SWEEP_REVERSAL`; **F4** filter konflik bias `BTC_USDT` HTF+LTF pada strategi scalp).
  - **Two-Stage AI Verification / Critic (`ai_critic_enabled`, opsional di Settings):** Bila diaktifkan, setup yang sudah **lolos validator** (dengan level final: TP cap & buffer SL) diperiksa AI tahap ke-2 sebagai *Devil's Advocate* untuk mencari cacat fatal (entry *chasing* / tepat di depan S/R makro, market choppy, anomali orderbook/funding/OI). Mode `ai_critic_mode`: **SARAN/`ADVISORY`** (default — setup tetap disimpan dengan label ⚠️ risiko di tabel, detail setup & Telegram) atau **BLOKIR/`BLOCK`** (setup ditolak ke `scan_evaluations` dengan `[AI CRITIC]`). Hasil kritik selalu dicatat di `ai_payload.ai_critic`.
  - Validator menolak `confidence < min_confidence`, memverifikasi konsistensi `checklist`, memvalidasi jarak SL (`0.35x–5.0x ATR14 LTF`; kandidat SL di `level_candidates` otomatis memakai buffer scalp `0.8x–1.2x ATR` untuk seluruh strategi bertipe `SCALP` termasuk LTF `Min15`) dan kewajaran jarak `LIMIT`/`MARKET` (entry `MARKET` di-re-anchor ke `last_price` aktual), menghitung ulang R:R (termasuk buffer fee round-trip `0.04%`) terhadap `min_rr` strategi (disesuaikan oleh **Risk Profile**: `CONSERVATIVE` standar, `MODERATE` `-0.2` min `1.3`, `AGGRESSIVE` `-0.3` min `1.2`), mencegah duplikasi maupun konflik arah berlawanan (`LONG` vs `SHORT`) pada pair yang sama, menegakkan **SL Cooldown** per simbol (`sl_cooldown_minutes`, default `90` menit pasca `HIT_SL`/`CLOSED_MANUAL_CL`), membatasi eksposur searah bersamaan (**Directional Exposure Cap**, `max_active_same_direction`, default `5` pair), serta menyertakan konteks **3-Timeframe Makro (`macro_tf`: 4H/1D)** agar AI menghindari entry tepat di depan S/R mayor.
- **Autentikasi Login Database & Bearer JWT (`users`):**
  - Seluruh endpoint `/api/*` (kecuali `/api/health` & `/api/auth/login`) dilindungi header `Authorization: Bearer <token>` (HS256 JWT, masa aktif default 30 hari agar nyaman di desktop & tablet) dengan CORS tetap terbuka (`allow_origin_regex=".*"`).
  - Password disimpan dalam bentuk hash **`PBKDF2-HMAC-SHA256`** di tabel MySQL `users` (tanpa kredensial hardcoded di source code). Pembuatan akun, reset password, dan pencabutan token lama (`--revoke-tokens`) dilakukan lewat CLI [`scripts/reset_password.py`](scripts/reset_password.py).
  - Background **Auto Scan** & **Auto Tracker** berjalan internal di backend sehingga tetap aktif penuh meskipun browser ditutup/logout.
- **Outcome Tracker Adaptif, Penanda 50% TP & Manajemen Status Lengkap:**
  - Mendukung **11 status**: `OPEN`, `ENTRY_HIT`, `EXTENDED`, `MANUAL_TAKEN`, `MANUAL_SKIPPED`, `HIT_TP`, `HIT_SL`, `BEP`, `EXPIRED`, `CLOSED_MANUAL_TP`, `CLOSED_MANUAL_CL`.
  - Mendukung fitur **Pindah SL ke BEP (`SL-BEP`)** tanpa mengubah `stop_loss` awal maupun status utama (tervalidasi harga live sudah profit, tampil sebagai garis putus-putus oranye di chart, dan otomatis berubah menjadi status akhir **`BEP`** oleh Tracker bila harga menyentuh `sl_bep_price`). Di Dashboard, **Win Rate** memiliki toggle **Include BEP** untuk menyertakan/mengecualikan hasil `BEP`.
  - **Penanda `≥50% TP` (data netral):** Tracker mendeteksi secara kronologis (candle + live ticker) kapan posisi yang sudah Entry (`ENTRY_HIT`, `EXTENDED`, `MANUAL_TAKEN`) pertama kali mencapai 50% menuju TP (tetap tercatat walau harga kemudian pullback) dan menyimpan `tp50_hit_at`, `tp50_hit_price`, `tp50_hit_pct` untuk analisa (`scripts/analyze_setups`). Tidak ada lagi saran/notifikasi "pindahkan SL ke BEP": setting `Saran SL→BEP (% to TP)` dihapus 2026-12-13 karena replay menunjukkan SL→BEP tanpa partial selalu menurunkan hasil (§9). Tombol manual **Pindah SL ke BEP** di modal Edit Status tetap tersedia.
  - Tracker menggunakan interval adaptif (`Min1` / `Min5` / `Min15`) dan live ticker `lastPrice` sehingga perubahan Entry, SL, dan TP pada posisi `LONG` maupun `SHORT` tetap akurat bahkan saat harga bergerak cepat antar siklus cek (min 15 detik). Status `EXTENDED` mempertahankan statusnya walaupun Entry tersentuh (`entry_hit_at` tetap dicatat + badge `ENTRY`) dan memprioritaskan `expiry_hours` dari snapshot scan run terkait.
- **Audit & Isolasi Snapshot Setting per Scan Run (`scan_runs.settings_snapshot`):** Setiap eksekusi scan merekam snapshot lengkap strategi beserta `strategy_timeframes` (`HTF/LTF`, `kline_limit`, `expiry_hours`, dan `min_rr` tiap strategi), filter ATR/volume, ringkasan `btc_market_mover`, dan konfigurasi AI yang dipakai. Seluruh konfigurasi termasuk `min_rr` terisolasi penuh di memori selama scan berjalan, sehingga mengubah setting di tengah scan tidak memengaruhi scan yang sedang aktif.
- **BTC_USDT Market Mover & Outlook Router AI (`app/core/market_mover.py`):**
  - Memindai `BTC_USDT` sebagai penggerak pasar utama secara deterministik (tanpa memakan token LLM) pada 3 gaya trading: **Scalp** (`Min30`/`Min5`), **Intraday / Harian** (`Min60`/`Min15`), dan **Swing** (`Hour4`/`Min60` + konteks makro `Day1`).
  - Menampilkan **Kondisi BTC** (fakta: regime, bias, volatilitas, funding) dan **Outlook Router AI** read-only: strategi router mana yang kemungkinan `Sering dipilih` / `Selektif` / `Jarang` pada regime BTC saat ini, plus status `Router OFF` / `Nonaktif`. Fitur lama **Terapkan Sugesti Settingan** dihapus (Des 2026) karena menimpa Active Strategies berdasarkan regime BTC (mis. saat RANGING mengaktifkan strategi reversal yang Router OFF) — penyesuaian terhadap BTC kini otomatis per pair lewat Router AI + Filter Searah BTC di validator.
  - Konteks BTC yang dikirim ke AI Triage & Router (`build_btc_context_summary`) hanya berisi fakta (`overall_regime`, `overall_bias`, `volatility_state`, `headline`), tanpa rekomendasi strategi.
- **UI Responsif Desktop & Tablet (11" & 8.8" Landscape/Portrait), Navigasi Cepat, & Chart TradingView Lightweight Charts (WIB):**
  - Topbar adaptif: 1 baris di desktop & tablet landscape lebar (dengan info **Provider & Model AI aktif**, tombol **Logout**, dan tautan **`Alur Scan ↗`** ke `/flow`), serta 2 baris rapi dengan tab 1-tap pada tablet 11" portrait & 8.8" landscape/portrait.
  - **Daftar Setup Trading** diurutkan default berdasarkan **Perubahan Terbaru (`updated_at`)**, dilengkapi tab **`AKTIF`** (`OPEN + ENTRY_HIT + EXTENDED + MANUAL_TAKEN`) yang dapat di-swipe horizontal di layar tablet, strip **`Perubahan Terbaru`** yang dapat di-**collapse/expand** (saat collapse hanya tampil ikon lonceng + jumlah info baru), **Date Range Picker 2 bulan** (default *7 Hari Terakhir*), tombol **`View Chart`** di sebelah `Edit` untuk memilih setup sekaligus *smooth scroll* ke chart, serta tombol **`↑ Daftar Setup`** di header chart untuk kembali ke atas.
  - **Pnl Persentase** per setup aktif (`ENTRY_HIT`, `EXTENDED`, `MANUAL_TAKEN`) ditampilkan di kolom *R:R, Conf & PnL* sebagai progres harga dari Entry: positif **`% to TP`** (100% = TP tercapai) dan negatif **`% to SL`** (100% = SL tercapai), lengkap dengan penanda **`≥50% TP`** + jam kejadian bila target tercapai. Nilai dihitung dan disimpan oleh Outcome Tracker (`trade_setups.unrealized_pnl_pct`).
  - **Kolom `Posisi MEXC` Live di Daftar Setup Trading:** Untuk setup yang tertaut ke order/posisi MEXC Futures (`FILLED`, `PARTIAL`, `CLOSED`, `LIMIT_PENDING`), tabel menampilkan kartu ringkas berisi **Margin** (`USDT`, `(Isolated/Cross leverage)`, & `≈ IDR`), **Unrealized PNL `[F]`** (dihitung real-time menggunakan **Fair Price** dari WebSocket `live_price` beserta **ROE %** & `≈ IDR`), serta **Realized PNL** (`USDT` & `≈ IDR`, tersinkron dari `open_positions.realised` / `history_positions.realised`). Konversi kurs `≈ IDR` ditarik dari endpoint ter-cache `GET /api/market/usdt-idr` (Indodax `usdtidr` dengan fallback `open.er-api.com`, cache 15 menit; bila offline otomatis menampilkan USDT saja tanpa error).
- **AI Automation Control Center (`/automation` & `/automation/guide`, akses dari dropdown Menu):**
  - Arsitektur **Hybrid Deterministic + AI Agent** (`app/automation/`) dengan 5 mode operasi: `OFF`, **`PAPER` (Auto Approval — Paper Shadow)**, **`SEMI_AUTO` (Semi-Auto Approval — Paper Shadow)**, **`SEMI_AUTO_LIVE` (Semi-Auto Approval — LIVE, terkunci hingga Phase 6)**, dan **`LIVE` (Auto — LIVE, terkunci hingga Phase 6)**.
  - **Entry Approval Agent (`entry_agent.py`)** & **Event-Driven Position Manager (`position_manager.py`, `scheduler.py`)**: mendukung **1 Active Model** untuk semua peran, **beda model**, maupun **lintas provider** (`CommandCode` / `OpenRouter-Custom` / `Custom`) per peran. Position Manager memantau otomatis baik order LIMIT **`PENDING`** (`HOLD` / `CANCEL_ORDER` saat harga lari jauh `PRICE_RAN_AWAY`, SL tertembus sebelum fill, setup expired, atau BTC shock) maupun posisi aktif **`OPEN`/`PARTIAL`** (`HOLD` / `PARTIAL_CLOSE` + auto SL→BEP / `MOVE_SL` termasuk **Trailing Stop & Trailing Runner Extend/Lepas TP** dengan syarat SL sudah BEP/profit / `CLOSE_NOW`), dengan sinkronisasi *Single Source of Truth* ke `trade_setups` (`setup_sync.py`) serta interval poll yang bisa diatur dari UI (`PM Poll Interval`, 15–600 detik).
  - **Hard Risk Engine & Circuit Breaker (`risk_engine.py`):** aturan deterministik yang tidak bisa dilewati AI — *Global Emergency Kill Switch*, *Max Daily Loss %* (auto-pause sampai 00:00 UTC), *Max Open Positions*, *Max Same Direction*, *Duplicate Active/Pending Symbol Guard*, *Losing Streak Cooldown*, *Symbol SL Cooldown*, *Available Balance / Margin Guard*, *Spread Guard*, *SL Tightening Only*, *TP Runner Wajib SL BEP/Profit*, *Min Hold Anti-Panik*, dan *Action Cooldown*.
  - **Paper Trading Broker (`paper_broker.py`) & Status Posisi Standar (Paper & Live Phase 6):** simulasi fee maker/taker, slippage, *Available / Used / Frozen Margin*, serta 5 status standar yang sama untuk Paper & Live Phase 6: **`PENDING`** (limit antre, margin di *Frozen*), **`OPEN`** (sudah *Entry Hit* / posisi aktif), **`PARTIAL`** (sebagian sudah TP), **`CLOSED`** (`HIT_TP` / `HIT_SL` / `BEP` / `AI_CLOSE` / `MANUAL_CLOSE`), dan **`CANCELED`** (`AI_CANCEL` / `SETUP_SKIPPED` / `MANUAL_CANCEL`).
  - **Reconciler & Telegram 2-Arah (`reconciler.py`, `telegram_bot.py`):** sinkronisasi posisi MEXC vs DB lokal (deteksi posisi *orphan* & cek *exchange-side hard SL*), serta remote control Telegram (`/status`, `/pause`, `/resume`, `/close_all CONFIRM`, tombol inline `[Approve]`/`[Reject]`).
  - Rencana implementasi & checklist Phase 1–6 terdokumentasi lengkap di [`docs/ai_automation_implementation_plan.md`](docs/ai_automation_implementation_plan.md).
- **Spot Portfolio & DCA Tracker — Multi-Aset Indodax IDR (`/spot`):**
  - Halaman terpisah yang dapat dibuka di tab baru lewat tombol **`Spot ↗`** di topbar (dan dropdown Menu), tetap dilindungi autentikasi Bearer JWT akun aplikasi yang sama (`User: <username>` tampil di topbar `/spot` maupun di bagian paling atas dropdown Menu aplikasi utama).
  - **Chart Interaktif Indodax (TradingView Lightweight Charts):** Mengambil candlestick OHLCV dari Public API Indodax (`/tradingview/history_v2`) dengan tombol cepat timeframe **`1m` | `15m` | `30m` | `1H` | `4H` | `1D` | `3D` | `1W`**, toggle **Chart IDR ↔ Chart USDT**, dan loading overlay.
  - **Penanda Lingkaran Kosong (Hollow Ring) + Hover Tooltip:** Setiap transaksi ditandai lingkaran transparan tepat pada harga eksekusi di candle (**Biru** = `BUY`, **Oranye** = `SELL`) agar candle tetap terlihat jelas, dengan tooltip detail (waktu WIB, harga, total IDR, qty, fee, catatan) saat di-hover, garis horizontal **`AVG BUY`**, serta **Simulasi Beli / Averaging Down** dengan garis pratinjau `SIM AVG`.
  - **Pencatatan Manual Multi-Aset, Weighted Average Buy, & Export CSV:** Input transaksi `BUY`/`SELL` dengan format ribuan otomatis, hitung dua arah (**Nominal IDR ↔ Jumlah Koin**), tombol *Pakai Harga Live*, ringkasan portofolio (`Weighted Avg Buy IDR/USDT`, modal aktif, nilai sekarang, Unrealized & Realized PNL), tersimpan di tabel MySQL `spot_transactions`, serta ekspor CSV (`GET /api/spot/transactions/export.csv`).
  - Indikator loading: spinner saat pertama kali memuat tabel, dan **progress bar tipis seamless (`2.5px`)** di sisi atas tabel saat refresh data (tanpa kedip/redup).
  - **Topbar Status Dropdown Ringkas:** Menggabungkan indikator **AI Model**, **MEXC Futures**, **Realtime WS**, dan **AI Event Radar** ke dalam 1 tombol dropdown status agar topbar selalu lega dan teks tidak terpotong.
  - **Dashboard** & **Riwayat Scan** dilengkapi **Date Range Picker 2 bulan** (default *Bulan Ini*) dengan preset cepat (`Bulan Ini`, `Hari Ini`, `7 Hari Terakhir`, `Sebulan Lalu`, `3 Bulan Lalu`, `Semua Waktu`). Win Rate Dashboard hanya menghitung trade yang **Sudah Entry** (termasuk `CLOSED_MANUAL_TP` & `CLOSED_MANUAL_CL`), memisahkan `SL No Entry` serta `TP No Entry`, dan menyediakan toggle **Include BEP**.
  - Chart Candlestick + histogram **Volume** + overlay **EMA 21/50/200** + panel **DSS Bressert (`10 9 5 80 20 60`)** tersinkronisasi, **drag bebas** vertikal/horizontal (`Auto Fit` untuk reset), **zona waktu `Asia/Jakarta` (WIB)** di seluruh chart & UI, **badge LONG/SHORT berwarna** pada judul chart, serta **presisi harga otomatis hingga `10` desimal** untuk koin bernilai kecil (`0.00000xxx`).
  - Mendukung 3 mode visualisasi level: **`Mode Biasa`** (garis horizontal penuh), **`Kotak Setup`** (*view-only* kotak posisi Long/Short langsung dari Entry AI/Manual + SL + TP dengan *hover* R:R), dan **`Mode Gambar`** (gambar 1 kotak posisi kustom otomatis mengikuti arah setup, lengkap dengan **garis bantu horizontal + label harga live di sumbu Y** saat menggeser TP/SL/Entry, tombol `Dari Setup`, `Terapkan ke Taken`, dan hapus via tombol / `Delete`).
  - **Mode Pemilihan Pair (2 mode di UI):** `AI_AUTOPILOT` (AI Hunter + Autopilot, opsional + AI Event Radar Hybrid 24/7) dan `CUSTOM` (Pilih Pair Manual, opsional Routing AI). Mode lama `TOP_N` / `AUTO` / `AI_EVENT_DRIVEN` dihapus dari UI & API dan otomatis dipetakan ke `AI_AUTOPILOT` (`AI_EVENT_DRIVEN` → `AI_AUTOPILOT` + radar hybrid aktif); `TOP_N` hanya tersisa untuk CLI/pengujian internal.
  - **Mode Scan AI Otomatis Hemat Token (`AI_AUTOPILOT` + Hybrid Event Radar):**
  - **`AI Hunter + Autopilot` (`AI_AUTOPILOT`):** Menggunakan *3-Stage Funnel* — **Stage-1** menyapu cepat pool luas (default `40` pair likuid di `Min15`, **0 token AI**) untuk mendeteksi *sweep*, *squeeze/compression*, tren selaras dekat EMA21/S&R, *volume spike*, *RS vs BTC*, dan *OI delta*; **Stage-2** mengirim Top 25 ringkasan teknikal + konteks `BTC_USDT` live dalam **1× batch call** untuk memilih maks `8` pair terbaik dan memetakan **tepat 1 strategi paling cocok per pair** (opsional memakai model lebih ringan lewat `autopilot_triage_model_id`); **Stage-3** menjalankan analisa mendalam + orderbook hanya untuk pair & strategi hasil routing tersebut.
  - **`AI Event Radar` (Hybrid 24/7, `autopilot_event_radar_enabled`):** Radar real-time di background ([app/core/event_radar.py](app/core/event_radar.py)) yang memantau ticker & OI seluruh pair kripto likuid tiap `20` detik (**0 token AI saat market sepi**) untuk mendeteksi **Price Burst**, **OI Spike**, **Break 24h High/Low**, atau **BTC Shock** dengan cooldown per pair. Dilengkapi **Candle-Close Confirmation Queue** (pair anomali ditampung & digabung di antrean panas lalu otomatis dieksekusi serentak +5 detik setelah candle LTF `Min5`/`Min15` resmi **CLOSE**, dibatasi maks `event_max_pairs_per_trigger` hingga `15` pair berskor tertinggi), pelunakan konteks BTC saat sideways, dan badge live antrean di topbar & Riwayat Scan. Radar hanya aktif bersama mode `AI_AUTOPILOT` (centang **Aktifkan juga AI Event Radar (Hybrid 24/7)**) dan berjalan berdampingan dengan Auto Scan interval Autopilot.
  - **Filter Searah BTC (`btc_alignment_mode`, default `SOFT`) & Batas TP (`tp_max_rr`, default `2.0`)** — keduanya di validator (Risk Guard, hanya memperketat):
    - **F6 BTC Alignment Gate:** `SOFT` menolak `LONG` saat BTC HTF `BEARISH_ALIGNED` / `SHORT` saat `BULLISH_ALIGNED`, dan saat BTC HTF netral (`MIXED`/`FLAT_RANGING`) hanya meloloskan confidence `>= btc_alignment_neutral_min_confidence` (default `85`); `STRICT` hanya meloloskan setup searah BTC HTF; `OFF` nonaktif. BTC_USDT sendiri dan snapshot tanpa konteks BTC tidak terkena.
    - **TP Cap:** jika R:R AI `> max(min R:R strategi efektif, tp_max_rr)`, TP ditarik ke batas tersebut (SL tidak diubah, catatan `[TP cap …]` ditambahkan ke rationale). Guard LIMIT basi (`>= 65%` menuju TP) dicek ulang terhadap TP baru. `0` = nonaktif.
    - **Stage-1 AI Hunter / Event Radar** ikut memakai mode ini: kandidat searah BTC HTF (Min60) mendapat bonus `+10` skor, yang melawan `-15`, dan aturan alignment dikirim ke prompt triage agar routing memilih bias searah BTC (telemetri: `ai_autopilot.btc_alignment_mode` / `btc_htf_bias`).
    - Diatur di **Settings & AI** (Filter Searah BTC, Min Confidence saat BTC Netral, Batas TP Maks). Dasar data: lihat bagian *Replay Setup* di §9.
  - **Efisiensi token mode routing (Autopilot / Hybrid Radar / Event Radar):**
    - **Memo `NO_TRADE` per candle LTF:** setelah AI menjawab `NO_TRADE` untuk pasangan *pair + strategi*, pasangan itu **tidak dikirim lagi ke LLM sampai candle LTF strategi tersebut close** (snapshot praktis identik → jawaban sama). Tercatat sebagai `SKIPPED` dengan alasan `[NO_TRADE MEMO]`. Data VPS 4–12 Des 2026: ±10% panggilan AI routing adalah pengulangan `NO_TRADE` di candle yang sama. Matikan via `NO_TRADE_MEMO_ENABLED=false` di `.env` (memo hanya di memori, hilang saat restart).
    - **Skip setup aktif:** jika sudah ada setup aktif (`OPEN`/`ENTRY_HIT`/`MANUAL_TAKEN`/`EXTENDED`) dengan simbol + strategi yang sama, LLM tidak dipanggil (validator pasti menolak: arah sama = duplikat, arah lawan = konflik). Alasan `[ACTIVE SETUP]`. Berlaku di semua mode.
    - **OI delta Stage-1 dipakai ulang di Stage-3**, sehingga snapshot analisa AI pair hasil routing kini benar-benar memuat `market_ticker.oi_delta_pct` (sebelumnya selalu hilang).
    - **Hybrid Radar:** scan terjadwal Autopilot yang bentrok dengan scan radar kini dicoba ulang ±10 detik kemudian (bukan menunggu 1 interval penuh); setelah scan Autopilot, antrean radar hanya membuang pair yang sudah dianalisa Autopilot (dan memberi cooldown `event_cooldown_minutes`), anomali pair lain tetap antre.
    - Telemetri per scan: `no_trade_memo_skipped` & `active_setup_skipped` di `scan_runs.settings_snapshot`.
- **Notifikasi Telegram Real-Time, Granular & 1-Tap Copy ([app/core/telegram_notifier.py](app/core/telegram_notifier.py)):**
  - `Telegram Bot Token` disimpan terenkripsi Fernet di MySQL (`app_settings`, tanpa fallback `.env`), dilengkapi tombol **Test Telegram** (`POST /api/telegram/test`), master toggle ON/OFF, format **1-Tap Copy** (`<code>` tanpa koma ribuan untuk Simbol, Entry, SL, TP agar siap langsung di-paste ke MEXC), dan filter detail per event: **Setup Baru** (berlaku untuk semua mode scan) serta **Entry Hit**, **TP 50% / Auto SL→BEP**, dan **Hit TP / Hit SL / BEP** yang **hanya dikirim untuk setup yang sudah memiliki order di MEXC** agar bebas spam.
- **Smart Prune Riwayat Scan (`POST /api/scanner/runs/prune`):** Tombol **Bersihkan Riwayat** di tab **Riwayat Scan** dengan preview jumlah (`dry_run`), filter batas tanggal ke belakang, opsi default **Hanya Scan Kosong (`setups_created_count = 0`)**, batch delete per 500 ID, dan loader terkunci — hanya membersihkan `scan_runs` & `scan_evaluations`, sementara `trade_setups` & `order_executions` **100% aman**.
- **Panduan Deploy VPS 24/7:** Tersedia dokumentasi lengkap end-to-end (MySQL, `systemd` `--workers 1`, Caddy/Nginx HTTPS + WebSocket, Firewall UFW, & Backup Cron) di [`docs/vps_deployment_guide.md`](docs/vps_deployment_guide.md).
- **Notifikasi Suara:** efek suara otomatis saat status setup berubah atau ada setup baru/hasil scan, dengan tombol toggle suara di topbar.
  - **Kontrol Scan Berjalan:** scan yang sedang berjalan dapat dibatalkan lewat tombol **Stop Scan** (dengan modal konfirmasi).
  - **Ketahanan MEXC API:** respons rate limit MEXC (kode `510`) ditangani dengan retry otomatis dan pengaturan jeda request (*request pacing*) pada pengambilan kline.
  - Setiap setup menyimpan riwayat awal **`CREATED`** (acuan awal Entry/SL/TP dari sistem AI), estimasi **lama trade**, serta referensi **`Scan Run #...`** (klik nomor Run ID di tabel, riwayat scan, atau detail untuk membuka popup detail & *settings snapshot*).

---

## Daftar Peran AI & Alur Kerja (Scanner + AI Automation)

### A. Peran AI di Bagian Scanner (`Settings → AI Provider & Models`)

| No | Peran AI | Tugas Utama | Model yang Dipakai | Sifat |
| :---: | :--- | :--- | :--- | :--- |
| **1** | **AI Pair Ranker** (`rank_pairs_with_ai`) | Memilih Top N pair terbaik dari pool kandidat berskor rumus berdasarkan konteks market. | **Active Model** | Opsional (khusus mode `Auto Opportunity` jika *"Gunakan AI untuk Ranking"* dicentang) |
| **2** | **AI Triage & Strategy Router (Stage-2)** (`triage_and_route_pairs_with_ai`) | Menyaring pool lebar hasil Stage-1 (0 token AI) dan memetakan tiap pair terpilih ke **1 strategi paling cocok** dalam 1× batch call. | **Model Triage Stage-2** (opsional) atau **Active Model** | Khusus mode `AI Hunter + Autopilot` & `AI Event Radar` |
| **3** | **AI Setup Analyzer (Deep Analysis)** (`analyze_market_snapshot`) | Menganalisa chart multi-TF (HTF/LTF), struktur, S/R, indikator, funding/OI, & konteks BTC untuk menghasilkan Trade Setup (`LONG` / `SHORT` / `NO_TRADE`, Entry, SL, TP, Confidence, Invalidation, Rationale). | **Active Model** | **Wajib** di semua mode scan |
| **4** | **AI Second-Opinion / Critic (Tahap 2)** (`critique_trade_setup`) | Berperan sebagai *Devil's Advocate* khusus setup yang sudah lolos validator; mode SARAN (label ⚠️) atau BLOKIR (tolak). | **Active Model** | Opsional (*Saran OFF saat AI Automation aktif untuk hemat token*) |
| **5** | **AI Invalidation Checker (On-Demand)** (`evaluate_setup_invalidation_with_ai`) | Mengevaluasi ulang setup aktif secara mendalam dengan AI saat tombol cek invalidasi AI diklik manual di detail setup. *(Auto Cek Invalidasi background = 0 token AI).* | **Active Model** | Manual / On-demand |

#### Alur AI di Setiap Mode Pemilihan Pair (2 Mode Scan)
1. **AI Hunter + Autopilot (`AI_AUTOPILOT`):** Stage-1 sapu luas pool pair (Min15, **0 token AI**) → Stage-2 **AI Triage & Router** (pilih maks kandidat & tentukan **1 strategi terbaik/pair**) → Stage-3 **AI Setup Analyzer** → *(opsional)* **AI Critic**.
   - **+ AI Event Radar (Hybrid 24/7):** radar background memantau Price Burst / OI Spike / BTC Shock (**0 token AI saat sepi**) → pair terpicu masuk **AI Triage & Router** → **AI Setup Analyzer** → *(opsional)* **AI Critic**.
2. **Pilih Pair Manual (`CUSTOM`):**
   - **Routing AI aktif (`manual_ai_routing=true`, default):** skor Stage-1 semua pair pilihan (0 token AI) → **1× AI Triage & Router** memilih pair yang matang & **1 strategi/pair** → **AI Setup Analyzer** hanya untuk rute itu (pair yang tidak dirouting tercatat sebagai evaluasi `ROUTER`) → *(opsional)* **AI Critic**. Memo skip berlaku (candle LTF belum berubah = tidak dianalisa ulang).
   - **Routing AI mati:** setiap pair pilihan × **semua** strategi aktif → **AI Setup Analyzer** → *(opsional)* **AI Critic** (boros token, untuk riset/uji strategi).

Strategi dengan **`router_enabled = 0`** (kolom di tabel `strategies`, toggle **Boleh dipilih Router AI** di Kelola Strategi) tidak pernah dipilih Router AI (Autopilot, Event Radar, Pair Manual + Routing), tetapi tetap dipakai di Pair Manual tanpa routing. Jika semua strategi aktif berstatus Router OFF, router memakai semua strategi aktif agar scan tidak kosong.

*(Catatan: **BTC Market Mover** & **BTC Intraday Reversal Radar** berjalan 100% deterministik / **0 token AI**; hasilnya dikirim sebagai konteks makro ke AI.)*

### B. Peran AI di Bagian AI Automation (`/automation`)

Semua peran berikut default memakai **Active Model**, atau dapat di-override **beda model & lintas provider** (`CommandCode` / `OpenRouter-Custom` / `Custom`) di panel **🧠 AI Model per Peran**:

| No | Peran AI | Tugas Utama | Output / Aksi | Kapan Dipanggil |
| :---: | :--- | :--- | :--- | :--- |
| **1** | **Entry Approval Agent** (`entry_agent.py`) | Memutuskan *"Ambil setup ini atau skip?"* dengan konteks **setup scanner + makro BTC + portfolio aktif + histori trade terakhir**. | `OPEN_ORDER` (ukuran posisi ditentukan kode) atau `SKIP` | Setiap ada setup baru lolos Scanner *(0 token jika pair sudah `OPEN`/`PENDING`/`PENDING_APPROVAL`)* |
| **2** | **Position Manager — Rutin** (`position_manager_routine`) | Evaluasi posisi aktif pada kondisi normal/profit: ambil partial TP (≥ +50% ke TP), trailing stop kunci profit (> +0.25R), atau perpanjang/lepas TP (*Trailing Runner*). SL **tidak** dipindah ke BEP pada pemicu rutin (*Guardrail Anti-BEP*, lihat §9). | `HOLD`, `MOVE_SL` (+ opsional `new_take_profit` / `remove_take_profit`), `PARTIAL_CLOSE` (+ `move_sl_to_bep`), `CLOSE_NOW`, `CANCEL_ORDER` | Event-driven saat **Milestone Profit** (+50% / +75% ke TP) atau **Order Pending basi** (*0 token saat sepi*) |
| **3** | **Position Manager — Kritikal** (`position_manager`) | Model ber-reasoning tinggi khusus kondisi darurat untuk memutuskan bertahan, perketat SL, batalkan pending limit, atau cut loss dini (*early close*). | Sama seperti di atas (termasuk `CLOSE_NOW` dengan `severe_invalidation: true` yang boleh melewati *Min Hold Anti-Panik*) | Event-driven saat **BTC Shock / Reversal**, **Harga mendekati SL**, atau **Invalidation Signal** |

> **Lapisan Non-AI (Deterministic / 0 Token):** Seluruh keputusan AI di atas selalu divalidasi oleh **Hard Risk Engine (`risk_engine.py`)** sebelum dieksekusi (*Daily Loss Limit*, *Max Open Positions*, *Max Same Direction*, *Duplicate Symbol*, *Losing Streak*, *Symbol SL Cooldown*, *Min Confidence*, *Spread Guard*, *Available Balance / Margin Guard*, *SL Tightening-Only*, *TP Runner Wajib SL BEP/Profit*, *Min Hold Anti-Panik*, *Anti-BEP*, *Action Cooldown*, & *Kill Switch*). AI tidak pernah bisa melewati lapisan ini.

---

## 1. Instalasi & Persiapan

### A. Siapkan Database MySQL
Buat database kosong bernama `mexc_scanner` (atau jalankan skrip `init_database.sql`):
```sql
CREATE DATABASE IF NOT EXISTS mexc_scanner CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```
> **Catatan:** Saat aplikasi dijalankan, seluruh tabel (`ai_models`, `app_settings`, `users`, `strategies`, `scan_runs`, `trade_setups`, `scan_evaluations`, `order_executions`, `spot_transactions`, `automation_config`, `ai_decision_logs`, `risk_circuit_events`, `paper_positions`, `paper_orders`), migrasi kolom baru, dan seed data awal otomatis dibuat/diperbarui jika belum ada.

### B. Virtual Environment & Dependencies (Python 3.11+)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### C. Konfigurasi `.env`
Jika belum ada file `.env`, salin dari `.env.example`:
```bash
cp .env.example .env
```
Sesuaikan `DATABASE_URL` pada `.env` sesuai kredensial MySQL Anda:
```env
DATABASE_URL=mysql+pymysql://root:password@localhost:3306/mexc_scanner?charset=utf8mb4
```
*(Pengaturan provider LLM, API key, model aktif, interval scanner, serta strategi disimpan di database MySQL dan diatur melalui Dashboard UI. Jika ISP/jaringan memblokir `contract.mexc.com`, gunakan mirror `https://contract.mexc.fm` atau isi MEXC Proxy URL di menu Settings.)*

### D. Buat / Reset Akun Login (Database `users`)
Karena aplikasi menggunakan autentikasi Bearer JWT tanpa kredensial hardcoded, buat akun login pertama Anda (atau reset password kapan saja jika lupa) melalui CLI:
```bash
# Buat akun baru secara interaktif (password tersembunyi saat diketik)
.venv/bin/python scripts/reset_password.py --create

# Reset password akun yang sudah ada
.venv/bin/python scripts/reset_password.py

# Reset password sekaligus paksa logout semua sesi lama di perangkat lain
.venv/bin/python scripts/reset_password.py --username <username> --revoke-tokens

# Lihat daftar user di database
.venv/bin/python scripts/reset_password.py --list
```

---

## 2. Cara Menjalankan Aplikasi

### Mode 1: Dashboard Web + Background Scheduler (Rekomendasi)
Jalankan server FastAPI beserta scheduler scan & outcome tracker otomatis:
```bash
.venv/bin/python main.py
```
**Rekomendasi untuk macOS agar Tracker & Auto SL→BEP tetap aktif saat layar mati/ditinggal (mencegah sleep):**
```bash
caffeinate -is .venv/bin/python main.py
```
*(Flag `-i` mencegah idle sleep baik saat baterai maupun charger, `-s` mencegah system sleep saat terhubung charger; layar tetap boleh mati/lock screen, dan `caffeinate` otomatis berhenti saat server dihentikan dengan `Ctrl + C`. Browser boleh ditutup—Auto Scan & Tracker tetap berjalan di background selama terminal aktif.)*

Atau dengan auto-reload saat development:
```bash
.venv/bin/python main.py --reload
```
Atau langsung menggunakan `uvicorn`:
```bash
.venv/bin/uvicorn app.web.dashboard:app --host 0.0.0.0 --port 8001
```
Opsi CLI untuk `main.py`:
- `--host` : Bind host server (default dari `APP_HOST`, yaitu `0.0.0.0`)
- `--port` : Port server (default dari `APP_PORT`, yaitu `8001`)
- `--reload` : Aktifkan uvicorn auto-reload

### Mode 2: Jalankan Scan 1x via CLI (Tanpa Web Server)
```bash
# Scan untuk semua strategi aktif di database
.venv/bin/python main.py --scan-once

# Scan top 15 pair hanya untuk strategi tertentu
.venv/bin/python main.py --scan-once --top-n 15 --strategies TREND_PULLBACK BREAKOUT_MOMENTUM
```

---

## 3. URL Akses

Setelah aplikasi berjalan pada port default `8001`:

| Layanan | URL Lokal | Keterangan |
|---|---|---|
| **Scanner & Dashboard UI** | `http://127.0.0.1:8001` | Navigasi halaman terpisah: **`#scanner`** (Setup & Chart), **`#dashboard`** (KPI & Analitik), **`#runs`** (Riwayat Scan), dan **`#settings`** (Pengaturan & AI Models). Dapat diakses dari tablet/HP di Wi-Fi yang sama via `http://<IP-LAPTOP>:8001` |
| **Spot Portfolio & DCA Tracker** | `http://127.0.0.1:8001/spot` | Halaman terpisah (**`Spot ↗`**): pencatatan Spot multi-aset Indodax IDR, chart candlestick + hollow ring BUY (biru) / SELL (oranye) + garis `AVG BUY`, simulasi averaging down, dan export CSV (wajib login akun aplikasi ini) |
| **Visualisasi Alur Scan** | `http://127.0.0.1:8001/flow` | Halaman terpisah (**`Alur Scan ↗`**): diagram interaktif 7 tahap pipeline (Pair Selector, BTC Mover, Closed-Candle Features, Streaming Prescreen, AI v2, Risk Guard, Tracker & PnL) |
| **Swagger API Docs** | `http://127.0.0.1:8001/docs` | Dokumentasi interaktif seluruh endpoint REST API (endpoint `/api/*` memerlukan `Authorization: Bearer <token>` dari `POST /api/auth/login`) |
| **Health Check API** | `http://127.0.0.1:8001/api/health` | Status server, provider/model AI aktif, dan status scanner (publik, tanpa token) |

---

## 4. Pengaturan di Dashboard, Navigasi Menu, & Manajemen Strategi

### A. Navigasi Menu Utama
- **`Scanner`** *(tampilan default)*:
  - **Panel `BTC_USDT Market Mover & Outlook Router AI`**: klik **`Scan BTC_USDT`** (`POST /api/market-mover/btc/scan`) untuk membaca regime & bias BTC pada gaya **Scalp**, **Intraday**, dan **Swing** serta outlook strategi Router AI (read-only, tidak mengubah settingan). Hasil scan terakhir dimuat via `GET /api/market-mover/btc` (outlook dihitung ulang terhadap settingan & flag `router_enabled` terkini) dan tetap tersimpan di `app_settings`.
  - Menampilkan **Daftar Setup Trading** (urutan default **Perubahan Terbaru** `updated_at`, **Date Range Picker** default *7 Hari Terakhir*, filter pair/strategi **multi-select** (bisa pilih beberapa strategi sekaligus), tab status **`AKTIF`** beserta badge jumlah live di setiap tab, strip **`Perubahan Terbaru`** yang dapat diklik, estimasi **lama trade**, `HTF/LTF`, `Candles`, `Expiry`, dan tombol **`Run #...`**), **Chart Interaktif** (dengan badge LONG/SHORT di judul, `Mode Biasa`, `Kotak Setup`, `Mode Gambar`), serta **Detail Setup** (`Scan Run #...`, *settings snapshot*, dan **Riwayat Kejadian & Status Setup** sejak `CREATED`).
- **`Dashboard`**: dilengkapi **Date Range Picker 2 bulan** di bagian atas (default **Bulan Ini**, dengan sugesti **`Bulan Ini`**, **`Hari Ini`**, **`7 Hari Terakhir`**, **`Sebulan Lalu`**, **`3 Bulan Lalu`**, **`Semua Waktu`**), 4 kartu KPI simetris (**Setup Aktif** = `OPEN + ENTRY_HIT + EXTENDED + MANUAL_TAKEN`, **Win Rate (Sudah Entry)** menampilkan rincian `HIT_TP`/`Closed TP` & `HIT_SL`/`Closed CL`, **Tidak Tersentuh Entry** = `SL No Entry / TP No Entry`, **Total Setup AI & Avg R:R**), grafik per strategi, panel **Rincian Setup Aktif** (plus tombol **`Lihat di Scanner →`**), serta tabel **Ringkasan Performa per Strategi**.
- **`Riwayat Scan`**: halaman terpisah untuk seluruh siklus scan, dilengkapi **Date Range Picker 2 bulan** (default **Bulan Ini** dengan urutan preset yang sama dengan Dashboard), pencarian **Run ID (`#...`)**, filter **Status** (`COMPLETED` / `FAILED` / `RUNNING`), pagination, dan popup **Detail Evaluasi & Snapshot Setting**.
- **`Settings & AI`**: halaman terpisah (bukan popup) berisi tab **AI Provider & Models** serta **Scanner, MEXC & Risk Guard** + **Kelola Strategi**.
- **`Spot ↗`** *(di topbar & dropdown Menu)*: membuka halaman terpisah `/spot` untuk pencatatan Spot Portfolio & DCA Tracker (Indodax IDR) menggunakan kredensial login yang sama.
- **`Alur Scan ↗`** *(di dropdown Menu)*: membuka halaman lain `/flow` untuk melihat alur scan dan audit prompt strategi.
- **Info Akun (`User: <username>`)**: ditampilkan di bagian paling atas dropdown **Menu** (aplikasi utama) dan pada pill ikon profil di topbar `/spot`.

### B. Pengaturan Aplikasi (`Settings & AI`)
1. Buka `http://127.0.0.1:8001` di browser, klik tab **`Settings & AI`** di menu atas.
2. Di tab **AI Provider & Models**: pilih provider (**Command Code AI**, **OpenRouter**, atau **Custom**), isi API Key, aktifkan model, lalu klik **Test Connection**.
   - **Command Code AI — Multi-Format Adapter (`commandcode_api_format`):** mendukung pilihan **API Format / Compatibility** langsung di kartu Command Code AI:
     - **`Auto (Deteksi dari Model)`** *(default)*: otomatis mengarahkan model `anthropic/*` / `claude*` ke endpoint **Anthropic Messages** (`/v1/messages`, `system` di top-level, header `anthropic-version: 2023-06-01`, otomatis menghapus prefix `anthropic/`) dan model lain (Qwen, DeepSeek, Gemini, GLM, Kimi, dll.) ke **OpenAI Chat Completions** (`/v1/chat/completions`).
     - **`OpenAI Chat Completions`**, **`Anthropic Messages`**, dan **`OpenAI Responses`** (`/v1/responses`): pilihan override manual bila dibutuhkan.
     - **Base URL Fleksibel:** dapat diisi ringkas (`https://api.commandcode.ai/provider` atau `https://api.commandcode.ai/provider/v1`) maupun lengkap (`.../v1/chat/completions`); backend otomatis melengkapi path sesuai format aktif.
     - **Proteksi `temperature`:** otomatis tidak mengirim `temperature` pada model Claude seri 5 (`claude-*-5*`) serta melakukan retry otomatis tanpa `temperature` jika ada model lain yang menolak parameter tersebut. *(Pengaturan **OpenRouter** & **Custom** tetap berjalan terpisah dan tidak terpengaruh.)*
3. Di tab **Scanner, MEXC & Risk Guard**:
   > **Perubahan Parameter Global → Per-Strategi:** Parameter global **HTF Interval**, **LTF Interval**, **Kline Limit (Candles)**, dan **Setup Expiry (Jam)** telah **dihilangkan dari pengaturan global** karena tiap strategi punya kebutuhan timeframe, panjang candle indikator, dan durasi trade berbeda. Keempatnya kini diatur **per strategi** di tabel **Kelola Strategi & Prompt Aturan AI**.

   **Parameter Global yang Aktif di `app_settings`:**
   - **Mode Scanner & Jadwal:** `Mode Scanner` (`Auto` / `Manual`), `Scan Interval (Menit)`, `Tracker Interval (Detik)` *(minimal `15` detik; background tracker berjalan otomatis di backend selama server hidup)*.
   - **Market Scanner & Strategi:**
     - `Mode Pemilihan Pair` (`pair_selection_mode`):
       - **`AI Hunter + Autopilot` (`AI_AUTOPILOT`)**: sapu luas Stage-1 (`autopilot_pool_size`, default `40`, memakai `auto_pair_min_volume`, 0 token AI) → Stage-2 AI Triage & Strategy Router memetakan maks `autopilot_max_picks` (default `8`) pair ke **1 strategi terbaik/pair** dengan konteks `BTC_USDT` live (`autopilot_auto_adapt_btc`) dan opsi model triage lebih ringan (`autopilot_triage_model_id`, kosong = pakai model aktif) → Stage-3 Deep AI khusus kandidat hasil routing (telemetri & estimasi hemat panggilan AI terekam di `scan_runs.settings_snapshot.ai_autopilot`).
       - **`Aktifkan juga AI Event Radar (Hybrid 24/7)`** (`autopilot_event_radar_enabled`, hanya di mode `AI_AUTOPILOT`): radar anomali 24/7 di background (`event_radar_poll_seconds` default `20s`, `event_price_burst_pct` `1.2%`, `event_oi_spike_pct` `1.5%`, `event_btc_shock_pct` `0.8%`, `event_cooldown_minutes` `30m`, `event_max_pairs_per_trigger` `5`, memakai `auto_pair_min_volume`) yang berjalan berdampingan dengan Auto Scan Autopilot dan langsung memicu AI scan + routing 1 strategi/pair hanya pada pair terpicu (terekam di `scan_runs.settings_snapshot.event_radar`).
       - **`Pilih Pair Manual` (`CUSTOM`)**: memindai hanya pair yang dipilih lewat searchable pair picker (`GET /api/mexc/pairs`, disimpan di `selected_pairs`). Checkbox **Routing AI** (`manual_ai_routing`, default aktif) memakai Stage-1 + 1× triage (maks 30 pair, model `autopilot_triage_model_id`) agar tiap pair hanya dianalisa dengan 1 strategi yang cocok (terekam di `scan_runs.settings_snapshot.ai_autopilot.source = MANUAL_PAIRS`); matikan untuk menjalankan semua strategi aktif di setiap pair.
       - Info mode & target pair juga ditampilkan pada popup **Konfirmasi Run Scan** dan direkam ke `scan_runs.settings_snapshot`.
     - Checklist `Active Strategies` (diambil dari tabel `strategies` di MySQL).
   - **Notifikasi Telegram:** Toggle master `telegram_enabled`, **`Telegram Bot Token`** (identitas bot pengirim dari `@BotFather`, dienkripsi Fernet di DB), **`Telegram Chat ID`** (tujuan penerima: User ID pribadi dari `@userinfobot` atau ID grup `-100...`, *bukan* ID bot), tombol **Test Telegram** (`POST /api/telegram/test`), serta 4 checklist detail: `telegram_notify_new_setup` (semua metode scan), `telegram_notify_entry_hit`, `telegram_notify_tp50_bep`, dan `telegram_notify_tp_sl` (ketiganya khusus untuk setup yang sudah memiliki order di MEXC).
   - **MEXC Futures API & LLM Runtime:** `MEXC Base URL`, `MEXC Proxy URL (Opsional)`, `MEXC Concurrency`, `LLM Timeout (s)`, `LLM Concurrency`, dan `LLM Max Tokens` (`512–8192`, mencegah reservasi kredit berlebih di OpenRouter).
   - **Pre-Filter & Risk Guard:** `Min 24h Quote Volume (USDT)`, `Max 24h Quote Volume (USDT)` (`0 = tanpa batas atas`), `Min ATR (%) — Baseline Min15` & `Max ATR (%) — Baseline Min15` *(otomatis diskalakan `√(interval/15m)` per LTF strategi)*, **`Risk Profile (Gaya AI & R:R)`** (`CONSERVATIVE` ketat / `MODERATE` B/C-Grade & R:R `-0.2` / `AGGRESSIVE` taktis & R:R `-0.3`), dan **`Min AI Confidence (%)`** *(gerbang skor minimal yang berlaku langsung di prompt AI dan Risk Guard; otomatis terisi saran `70`/`60`/`55` saat ganti profil namun tetap bebas diubah manual)*.

   **Pengaturan Per-Strategi (Tabel Database `strategies`):**
   - Melalui **Kelola Strategi & Prompt Aturan AI**, Anda dapat menambah strategi baru (`+ Tambah Strategi Baru` atau **Import JSON**), mengubah kode nama (mis. `_SWING`/`_SCALP`), `trade_style`, estimasi **lama trade (`holding_period`)**, `HTF`, `LTF`, `Candles (suggested_kline_limit)`, `Setup Expiry (suggested_expiry_hours)`, `min_rr`, serta `prompt_text`.

### C. Kontrol Chart, Mengelola Setup & Evaluasi
- Klik baris setup di tabel untuk melihat chart Candlestick + Volume + EMA 21/50/200 + **DSS Bressert (`10 9 5 80 20 60`)** dalam waktu **WIB (`Asia/Jakarta`)** dan presisi harga otomatis hingga `10` desimal. Dropdown **Live** pada chart default di **`Realtime (WS)`** (streaming langsung `push.kline` MEXC via backend relay dengan auto-fallback REST 5 detik jika koneksi WS terputus; tersedia juga pilihan manual `REST (5/10/30 detik)` atau `Off`):
  - **`Mode Biasa`**: drag bebas chart atas/bawah/kiri/kanan + garis horizontal penuh `ENTRY`, `STOP LOSS`, `TAKE PROFIT` (klik **`Auto Fit`** untuk pas-kan ulang skala).
  - **`Kotak Setup`**: tampilan *view-only* kotak posisi Long/Short langsung dari Entry (AI/Manual), SL, dan TP setup (menggantikan garis penuh; arahkan kursor ke kotak untuk melihat **rasio R:R**).
  - **`Mode Gambar`**: klik/drag di chart (atau klik **`↺ Dari Setup`**) untuk membuat 1 kotak posisi yang bisa digeser level Entry/SL/TP-nya (otomatis mengikuti arah LONG/SHORT setup; saat menggeser TP/SL/Entry muncul **garis bantu horizontal + label harga live di sisi kanan**), lalu klik **Terapkan ke Taken** untuk menyalin nilainya ke modal status, atau hapus lewat **`× Hapus (Del)`** / tombol keyboard **`Delete`**.
- Gunakan tombol **View Chart** di baris setup untuk langsung *slide down* ke chart, tombol **↑ Daftar Setup** di header chart untuk kembali ke atas, serta tombol **Skip** atau **Edit Status / Close** (untuk `MANUAL_TAKEN`, isi `manual_entry_price`, **Pindah SL ke BEP**, sesuaikan SL/TP baru, atau tutup manual `CLOSED_MANUAL_TP` / `CLOSED_MANUAL_CL`).
- Klik ikon **`i`** di sebelah *Daftar Setup Trading* untuk melihat Legend status, dan klik **Run ID (`Run #...` / `#...`)** atau **Detail Evaluasi** untuk membuka popup settingan snapshot scan & evaluasi tiap pair.

### Cara Kerja Outcome Tracker (Hybrid WebSocket & REST) & Daftar 11 Status Setup
Background tracker ([app/core/tracker.py](app/core/tracker.py)) mendukung 2 mode melalui pengaturan **Mode Tracker (`tracker_mode`)** di menu Settings:
- **`LIVE` *(default)***: Memantau harga setup aktif secara realtime via **MEXC Public Ticker WS** (`sub.ticker`, memperbarui **Pnl Persentase** secara live di tabel setup dan langsung memicu evaluasi terkunci saat harga menyentuh Entry/TP/SL) serta mendengar event order/posisi/saldo dari **MEXC Private WS** (`push.personal.order`, `push.personal.position`, `push.personal.stop.order`, `push.personal.asset`). Loop REST berkala sesuai `tracker_interval_seconds` (default `60` detik, minimum `15` detik) tetap aktif sebagai *safety-net* rekonsiliasi.
- **`INTERVAL`**: Hanya menjalankan loop REST berkala sesuai `tracker_interval_seconds` tanpa WebSocket tracker.
- Tombol **Check Outcomes** (`POST /api/tracker/run`) tetap tersedia kapan saja untuk pengecekan manual (label otomatis menampilkan `Check Outcomes (Live • 60s)` atau `Check Outcomes (60s)`). Seluruh eksekusi tracker (WS trigger, REST loop, maupun tombol manual) dilindungi `asyncio.Lock` bersama agar bebas *race condition*.

- **Pnl Persentase (Unrealized):** Setiap siklus tracker juga menghitung progres harga live terhadap Entry (`manual_entry_price` bila ada, jika tidak `entry_price`) untuk setup `ENTRY_HIT`, `EXTENDED`, dan `MANUAL_TAKEN`. Rumus: LONG/SHORT bergerak ke arah TP → `jarak_tempuh / jarak_entry_ke_TP × 100` (positif); bergerak melawan arah → `jarak_tempuh / jarak_entry_ke_SL × 100` (negatif). Nilai disimpan di `trade_setups.unrealized_pnl_pct` dan direset ke `NULL` saat status tidak lagi aktif.
- **Mekanisme Pengecekan Otomatis:** Tracker mengevaluasi seluruh setup berstatus `OPEN`, `ENTRY_HIT`, `EXTENDED`, dan `MANUAL_TAKEN` menggunakan candle historis adaptif (`Min1` / `Min5` / `Min15`) sejak waktu dibuat (atau sejak waktu `MANUAL_TAKEN`, `EXTENDED`, maupun `RESET_OPEN` untuk setup yang direaktivasi) plus harga ticker live (`lastPrice`):
  - Order `LIMIT` menunggu harga menyentuh `entry_price` (`low <= entry` untuk `LONG`, `high >= entry` untuk `SHORT`) → bila masih berstatus `OPEN` dan belum menyentuh `TP`/`SL`, berubah menjadi `ENTRY_HIT`. Order `MARKET` otomatis dianggap tersentuh sejak awal.
  - Setup berstatus **`EXTENDED`** tetap mempertahankan status `EXTENDED`-nya (tidak ditimpa menjadi `ENTRY_HIT` saat Entry tersentuh — `entry_hit_at` tetap dicatat + badge `ENTRY` tampil, dan tetap dipantau sampai `HIT_TP`, `HIT_SL`, atau melewati `expires_at` baru).
  - Jika `SL` dan `TP` tersentuh dalam 1 candle yang sama, **`HIT_SL` diprioritaskan**.
  - Jika melewati `expires_at` (diatur per strategi lewat `suggested_expiry_hours`) tanpa menyentuh `TP`/`SL` → berubah menjadi `EXPIRED`.
  - Setup yang akan/sudah `EXPIRED` dapat diperpanjang menggunakan status **`EXTENDED`** (memprioritaskan nilai `expiry_hours` dari **snapshot `ScanRun`** saat scan dijalankan, lalu fallback ke `suggested_expiry_hours` di tabel `strategies`, atau `12` jam; seluruh perubahan tercatat lengkap di `status_history`).

| Status | Tab di UI | Dipantau Tracker? | Pengaruh di Analytics | Keterangan |
|---|---|---|---|---|
| `OPEN` | `AKTIF` / `OPEN` | ✅ Ya | `Setup Aktif` | Setup valid baru yang menunggu harga menyentuh `Entry`, `TP`, `SL`, atau `EXPIRED`. |
| `ENTRY_HIT` | `AKTIF` / `ENTRY_HIT` | ✅ Ya | `Setup Aktif` | Otomatis dari Tracker: harga sudah menyentuh level `Entry` dan sedang berjalan menuju `TP`/`SL`. |
| `EXTENDED` | `AKTIF` / `EXTENDED` | ✅ Ya | `Setup Aktif` | Perpanjangan manual batas `expires_at` mengikuti snapshot strategi saat scan run (atau jam kustom); tetap dipantau Tracker dan tidak tertimpa balik ke `ENTRY_HIT`. |
| `HIT_TP` | `HIT_TP` | ❌ Final | **Win (Executed)** | Otomatis dari Tracker: harga menyentuh `Take Profit` terlebih dahulu setelah `Entry` tersentuh. |
| `HIT_SL` | `HIT_SL` | ❌ Final | **Loss (Executed)** / `SL No Entry` | Hanya dihitung **Loss** pada Win Rate jika sudah pernah Entry (`ENTRY_HIT`/`MANUAL_TAKEN`/`MARKET`); jika belum pernah Entry dicatat sebagai **`SL No Entry`**. |
| `BEP` | `BEP` | ❌ Final | **Break-Even (0 Loss)** | Otomatis dari Tracker: harga menyentuh `sl_bep_price` setelah **Pindah SL ke BEP**; langsung berhenti dipantau Tracker & tidak dihitung Loss/Win pada Win Rate. |
| `EXPIRED` | `EXPIRED` | ❌ Final | `Expired` | Otomatis dari Tracker: melewati `expires_at` sebelum mengenai `TP` maupun `SL`. |
| `MANUAL_TAKEN` | `AKTIF` / `TAKEN` | ✅ Ya | `Setup Aktif` & `Taken` | Ditandai manual oleh user sudah dieksekusi di MEXC (bisa isi `manual_entry_price`); tetap dipantau Tracker sampai `TP`/`SL`/`EXPIRED`. |
| `MANUAL_SKIPPED` | `SKIPPED` | ❌ Final | `Skipped` | Ditandai manual (*Skip*) bahwa setup ini dilewati dan tidak dieksekusi. |
| `CLOSED_MANUAL_TP` | `CLOSED_TP` | ❌ Final | **Win (Executed)** | Ditutup manual oleh user sebagai profit (*Close TP*, dengan harga close tercatat; masuk hitungan Win Rate). |
| `CLOSED_MANUAL_CL` | `CLOSED_CL` | ❌ Final | **Loss (Executed)** | Ditutup manual oleh user sebagai *Cut Loss* (*Close CL*, dengan harga close tercatat; masuk hitungan Loss di Win Rate). |

- **Badge Riwayat & Penelitian Eksekusi AI (Tampil Otomatis Bersandingan dengan Status Utama):**
  - **`ENTRY`** *(hijau-biru)*: harga sempat menyentuh level `Entry` (`entry_hit_at`) sebelum menyentuh `TP`/`SL`.
  - **`NO ENTRY`** *(peringatan kuning)*: muncul di samping `HIT_SL` jika harga langsung menjebol `SL` sebelum sempat menjemput Limit Entry.
  - **`TP NO ENTRY`** *(hijau putus-putus)*: harga sudah menembus `TP` duluan (`missed_tp_at`, `missed_tp_price`) sebelum menyentuh Limit Entry — menandakan analisa arah AI benar, hanya level limit terlalu dalam.
  - **`TAKEN`** *(ungu)*: setup sempat ditandai `MANUAL_TAKEN` oleh user (bisa juga dipakai pada setup yang sudah `HIT_SL` atau `EXPIRED` dengan mengisi **Harga Entry Aktual**, **SL Baru**, & **TP Baru** di modal Edit Status untuk dipantau ulang oleh Tracker).
  - **`SL-BEP`** *(biru)*: setup aktif sudah dipindahkan SL-nya ke **Break-Even Point** (`sl_bep_price`) melalui modal Edit Status → **Pindah SL ke BEP** (hanya diizinkan saat posisi `LONG`/`SHORT` sudah dalam kondisi profit terhadap harga live MEXC; `stop_loss` awal dan status utama tetap dipertahankan, dicatat ke `status_history`, serta tampil sebagai garis `LargeDashed` oranye di chart `Mode Biasa`).
  - **`≥50% TP (jam)`** *(hijau)*: posisi aktif yang sudah Entry pernah mencapai 50% menuju TP (data netral, bukan saran memindah SL).

---

## 5. Daftar Strategi Bawaan & Isi Prompt Aturannya

Strategi bawaan otomatis di-seed ke tabel MySQL `strategies` dari folder `prompts/<strategy>/` saat startup pertama, dan dapat langsung diedit, diganti namanya (mis. `_SWING`/`_SCALP`), atau dinonaktifkan lewat Dashboard UI.

**Optimasi Router (migrasi `update_database/20261212_strategy_router_optimization.sql`, hasil replay data VPS 4–12 Des 2026):**

| Strategi | Router AI | Alasan |
|---|---|---|
| `TREND_PULLBACK` | ✅ | PF 2.43 (aturan SOFT + TP cap 2R) |
| `INTRADAY_BREAKOUT_RETEST` | ✅ | 4 TP / 0 SL; jalur utama untuk breakout |
| `SWING_TREND_PULLBACK` | ✅ | PF 1.36; deskripsi router diperjelas agar dipilih saat tren 4H bersih |
| `BREAKOUT_MOMENTUM` | ❌ | Digabung ke `INTRADAY_BREAKOUT_RETEST` (LONG PF 0.34) |
| `MEAN_REVERSION_SCALP`, `SCALP_LIQUIDITY_SWEEP_REVERSAL`, `SWING_CONTRARIAN_SQUEEZE` | ❌ | PF 0.14–0.44, semua ditolak Filter Searah BTC SOFT, ±41% panggilan LLM router |

- **Filter F2 untuk breakout:** `BREAKOUT_MOMENTUM` & `INTRADAY_BREAKOUT_RETEST` dikecualikan dari filter DSS F2 (DSS > 70 saat breakout LONG itu normal; sebelumnya 889/922 hasil `NO_TRADE`). Sebagai gantinya validator menolak **LONG jika LTF `rsi14` > 82** dan **SHORT jika < 18** (exhaustion). Strategi lain tetap memakai filter DSS.
- **Prompt 4 strategi router** memuat blok **ATURAN SISTEM** (Filter Searah BTC, batas TP `tp_max_rr`, syarat LIMIT) agar AI merancang setup yang lolos validator; target TP diarahkan ke struktur terdekat (swing ≤ 2.5R). Migrasi hanya mengganti prompt yang isinya masih sama dengan versi bawaan sebelumnya (prompt kustom tidak ditimpa).
- Router OFF dapat diaktifkan kembali kapan saja di **Kelola Strategi → Edit → Boleh dipilih Router AI**.

Isi aturan ringkas strategi bawaan:

### 1) `TREND_PULLBACK` (`INTRADAY` • Estimasi: 4–24 Jam • HTF `Min60` / LTF `Min15` • Min R:R `1.8`)
Sumber awal: [prompts/trend_pullback/](prompts/trend_pullback/)
```text
Anda adalah analis kuantitatif Crypto Futures profesional yang sangat disiplin pada manajemen risiko.
Strategi Anda saat ini adalah: TREND_PULLBACK (Intraday Trend Following & Pullback ke EMA / Flip Zone).

ATURAN EVALUASI KETAT:
1. Evaluasi tren Higher Timeframe (HTF sesuai field `interval` di `htf_1h`) terlebih dahulu:
   - Tentukan bias tren dari `ema_bias` (`BULLISH_ALIGNED` / `BEARISH_ALIGNED` / `MIXED`), posisi harga terhadap EMA 50 & EMA 200, serta struktur swing (`recent_swing_high` / `recent_swing_low`).
   - Kondisi `BULLISH_ALIGNED` / `BEARISH_ALIGNED` bernilai konfluensi tinggi (A-Grade). Kondisi `MIXED` tetap bisa dipertimbangkan (B-Grade) selama harga tegas di atas EMA 50/200 (LONG) atau di bawah EMA 50/200 (SHORT). Hanya wajib `NO_TRADE` bila HTF sangat choppy (`FLAT_RANGING` datar berimpit tanpa arah jelas).
2. Cari pullback sehat di Lower Timeframe (LTF sesuai field `interval` di `ltf_15m`):
   - Tunggu harga melakukan pullback terkendali ke area EMA 21 / EMA 50 LTF atau area support/resistance flip zone yang searah dengan tren HTF.
   - Konfluensi tambahan (menaikkan confidence ke 80+): candle rejection/rebound searah tren di `recent_candles`, DSS Bressert (`dss_cross_up` / `dss_cross_down` dari area jenuh), dan RSI 14 sehat (tidak overextended jauh dari EMA 21).
3. Penentuan Level Eksekusi (LONG atau SHORT):
   - Entry Price: harga limit di area pullback/flip zone atau market jika konfirmasi candle baru saja selesai di zona pullback.
   - Stop Loss: letakkan di balik recent swing low (untuk LONG) atau recent swing high (untuk SHORT) ditambah buffer ATR 14 LTF sekitar 0.3x hingga 0.5x ATR.
   - Take Profit: targetkan tepat sebelum resistance mayor berikutnya (untuk LONG) atau sebelum support mayor berikutnya (untuk SHORT).
   - Minimum Risk-to-Reward Ratio (R:R) wajib >= 1.8. Jika struktur level tidak memberi ruang R:R >= 1.8, wajib NO_TRADE.
4. Disiplin NO_TRADE & Skala Confidence Objektif:
   - Gunakan skala objektif: `80–95` (A-Grade: HTF aligned kuat + pullback tepat + rejection/volume/DSS mendukung), `70–79` (B-Grade: tren & pullback + R:R valid namun 1 faktor tambahan kurang sempurna), `< 70` (lemah/konflik -> wajib `NO_TRADE`).
   - Kembalikan decision="NO_TRADE", entry_type="NONE", serta entry_price=null, stop_loss=null, take_profit=null, risk_reward_ratio=null jika:
     * Terjadi konflik langsung antara arah tren HTF dan struktur LTF.
     * Harga sudah terlalu jauh extended dari EMA 21 sehingga R:R < 1.8.
     * Struktur terlalu choppy / confidence objektif < 70.
5. Output WAJIB berupa JSON valid sesuai schema yang diminta tanpa teks tambahan di luar JSON.
   - strategy_used harus persis "TREND_PULLBACK".
```

### 2) `BREAKOUT_MOMENTUM` (`INTRADAY_SWING` • Estimasi: 4–48 Jam • HTF `Min60` / LTF `Min15` • Min R:R `2.0`)
Sumber awal: [prompts/breakout_momentum/](prompts/breakout_momentum/)
```text
Anda adalah analis kuantitatif Crypto Futures profesional yang spesialis membaca ekspansi volatilitas dan volume.
Strategi Anda saat ini adalah: BREAKOUT_MOMENTUM (Breakout Konsolidasi dengan Konfirmasi Volume >= 1.5x).

ATURAN EVALUASI KETAT:
1. Deteksi Kompresi & Level Kunci:
   - Cari kondisi konsolidasi/harga yang mendekati resistance kunci (untuk potensi LONG) atau support kunci (untuk potensi SHORT) pada HTF dan LTF (sesuai field `interval`). Kompresi ketat (`compression_ratio` rendah) menjadi bonus konfluensi kuat.
   - Perhatikan konteks derivatives: funding_rate yang tidak ekstrem berlawanan secara crowding dan open_interest (hold_vol) yang sehat mendukung kelanjutan ekspansi.
2. Syarat Konfirmasi Breakout (Wajib vs Konfluensi):
   - Syarat Wajib: Harus ada close candle tegas di luar level resistance/support kunci (bukan sekadar jarum/wick palsu), serta Volume Ratio LTF >= 1.2x (bila < 1.2x anggap lemah -> NO_TRADE).
   - Konfluensi A-Grade (confidence 80+): `volume_ratio >= 1.5`, RSI 14 sehat (tidak > 82 LONG atau < 18 SHORT), serta body candle dominan tanpa wick penolakan besar.
   - Setup B-Grade (confidence 70–79): Breakout valid dengan `volume_ratio` antara `1.20–1.49` atau retest dangkal di level yang ditembus selama R:R tetap >= 2.0.
3. Penentuan Level Eksekusi:
   - Entry Price: di area penutupan breakout atau retest dangkal batas level yang ditembus.
   - Stop Loss: di dalam area range konsolidasi / di balik level breakout dengan buffer ATR (sekitar 0.4x–0.6x ATR) agar aman dari noise.
   - Take Profit: berdasarkan proyeksi lebar range konsolidasi atau area likuiditas / resistance-support mayor berikutnya.
   - Minimum Risk-to-Reward Ratio (R:R) wajib >= 2.0. Jika tidak mencapai 2.0 secara realistis, wajib NO_TRADE.
4. Disiplin NO_TRADE:
   - Kembalikan decision="NO_TRADE", entry_type="NONE", dan kosongkan level harga (null) jika volume_ratio < 1.2, terlihat fakeout/wick penolakan besar, struktur tidak jelas, konflik HTF ekstrem, atau confidence objektif < 70.
5. Output WAJIB berupa JSON valid sesuai schema yang diminta tanpa teks tambahan di luar JSON.
   - strategy_used harus persis "BREAKOUT_MOMENTUM".
```

### 3) `MEAN_REVERSION_SCALP` (`SCALP` • Estimasi: 1–6 Jam • HTF `Min30` / LTF `Min5` • Min R:R `1.5`)
Sumber awal: [prompts/mean_reversion_scalp/](prompts/mean_reversion_scalp/)
```text
Anda adalah analis kuantitatif Crypto Futures profesional yang berfokus pada perdagangan range dan ekstrem momentum.
Strategi Anda saat ini adalah: MEAN_REVERSION_SCALP (Pantulan Support/Resistance saat Kondisi Ranging).

ATURAN EVALUASI KETAT:
1. Syarat Kondisi Pasar (Range / Non-Trending Kuat):
   - Strategi ini optimal saat `market_regime` adalah `"RANGING"` (`FLAT_RANGING` atau `MIXED` dengan range jelas dan harga memantul di antara batas S/R).
   - Jika pasar sedang trending searah sangat kuat atau `HIGH_VOLATILITY_CHOP` liar tanpa batas range jelas, wajib pilih NO_TRADE.
2. Syarat Sinyal Pantulan:
   - LONG: Harga berada di dekat `nearest_support` / lower range dengan tanda perlambatan jual (rejection wick bawah / `swept_prior_low = true`, candle berbalik bullish) DAN RSI 14 / DSS LTF (`dss_cross_up = true`) mulai jenuh jual (ekstrem `< 30` bernilai A-Grade 80+; atau `30–38` yang mulai berbalik naik `rsi14 > prev_rsi14` untuk B-Grade 70–79).
   - SHORT: Harga berada di dekat `nearest_resistance` / upper range dengan tanda perlambatan beli (rejection wick atas / `swept_prior_high = true`, candle berbalik bearish) DAN RSI 14 / DSS LTF (`dss_cross_down = true`) mulai jenuh beli (ekstrem `> 70` bernilai A-Grade 80+; atau `62–70` yang mulai berbalik turun `rsi14 < prev_rsi14` untuk B-Grade 70–79).
3. Penentuan Level Eksekusi:
   - Entry Price: di area pantulan support/resistance saat ini.
   - Stop Loss: letakkan ketat di luar batas range (sekitar 0.5x–0.8x ATR 14 LTF di luar swing support/resistance).
   - Take Profit: target konservatif ke area mid-range (EMA 21/50) atau sisi range yang berlawanan.
   - Minimum Risk-to-Reward Ratio (R:R) wajib >= 1.5.
4. Disiplin NO_TRADE:
   - Kembalikan decision="NO_TRADE", entry_type="NONE", dan kosongkan level harga (null) jika market sedang trending kuat melawan arah, belum ada tanda pantulan/pembalikan RSI maupun wick di batas S/R, terdapat breakdown/breakout bervolume besar (`volume_ratio >= 1.8`), atau confidence objektif < 70.
5. Output WAJIB berupa JSON valid sesuai schema yang diminta tanpa teks tambahan di luar JSON.
   - strategy_used harus persis "MEAN_REVERSION_SCALP".
```

---

## 6. Template Prompt Generator untuk Membuat Strategi Baru

Jika Anda ingin meminta AI (ChatGPT / Claude / Gemini) merancang strategi baru agar formatnya **100% kompatibel** dengan tabel `strategies` dan form UI aplikasi ini (termasuk setting per strategi `HTF`/`LTF`/`Candles`/`Expiry`/Lama Trade dan indikator yang tersedia di `MARKET SNAPSHOT`), gunakan template prompt berikut dan ganti bagian `[IDE STRATEGI ANDA]`:

```text
Buatkan definisi strategi trading Crypto Futures baru untuk sistem "MEXC AI Setup Scanner" saya berdasarkan ide berikut:
[IDE STRATEGI ANDA, misal: Swing Trend Pullback di timeframe 4H/1H dengan target 2-5 hari]

Kembalikan output HANYA 1 blok JSON valid (tanpa teks tambahan di luar JSON) persis seperti format berikut:
{
  "name": "KODE_STRATEGI_HURUF_BESAR_PAKAI_UNDERSCORE",
  "display_name": "Nama Tampilan Strategi",
  "description": "Ringkasan singkat strategi (maks 200 karakter)",
  "trade_style": "PILIH SALAH SATU: SCALP | INTRADAY | INTRADAY_SWING | SWING | POSITION",
  "holding_period": "Estimasi lama trade (mis: 1 - 6 Jam / 4 - 24 Jam / 2 - 7 Hari / 1 - 4 Minggu)",
  "suggested_htf": "PILIH SALAH SATU: Min30 | Min60 | Hour4 | Day1",
  "suggested_ltf": "PILIH SALAH SATU: Min5 | Min15 | Min30 | Min60",
  "suggested_kline_limit": 250,
  "suggested_expiry_hours": 24,
  "min_rr": 2.0,
  "is_active": true,
  "prompt_text": "Tulis teks system prompt lengkap berbahasa Indonesia..."
}

ATURAN WAJIB UNTUK ISI "prompt_text":
1. Hanya gunakan data indikator yang benar-benar ada di MARKET SNAPSHOT sistem saya:
   - market_ticker: last_price, fair_price, index_price, change_24h_pct, quote_volume_24h, funding_rate, funding_rate_pct, funding_extreme, open_interest_hold_vol, open_interest_usdt, oi_to_volume_ratio, high_24h, low_24h. *(Catatan: tidak ada feed likuidasi terpisah; gunakan funding_rate + open_interest_usdt sebagai proksi squeeze/crowding).*
   - htf_1h (container Higher Timeframe sesuai field "interval") & ltf_15m (container Lower Timeframe sesuai field "interval"): interval, bars_count, close, ema21, ema50, ema200, ema_bias (BULLISH_ALIGNED / BEARISH_ALIGNED / FLAT_RANGING / MIXED), ema21_slope_pct, ema50_slope_pct, dist_to_ema21_pct, dist_to_ema50_pct, dist_to_ema200_pct, rsi14, prev_rsi14, dss, prev_dss, dss_signal, prev_dss_signal, dss_cross_up, dss_cross_down, atr14, atr_pct, vol_ma20, current_volume, volume_ratio, compression_ratio, recent_swing_high, recent_swing_low, prior_swing_high, prior_swing_low, swept_prior_high, swept_prior_low, structure_bias (HH_HL / LH_LL / MIXED_RANGE), nearest_support, nearest_resistance, support_is_fallback, resistance_is_fallback, dist_to_support_pct, dist_to_resistance_pct, recent_candles, compact_candles_15.
   - level_candidates (kandidat SL/TP & R:R terhitung) dan market_context.btc (bias BTC HTF/LTF).
2. Buat aturan evaluasi bernomor yang jelas: pisahkan syarat WAJIB (struktur tren HTF, pemicu utama LTF, level Entry/SL berbasis swing + buffer ATR, TP ke S/R berikutnya, dan minimum R:R sesuai field "min_rr") dari faktor konfluensi BONUS yang menentukan skor confidence (80-95 untuk A-Grade ideal, 70-79 untuk B-Grade solid layak eksekusi).
3. Sertakan aturan disiplin NO_TRADE jika struktur utama lemah, HTF/LTF berkonflik langsung, R:R kurang dari minimum, atau confidence objektif < 70 sebagai baseline standar (jangan mengunci larangan mutlak yang menolak penyesuaian **Risk Profile** `MODERATE`/`AGGRESSIVE` & **Min AI Confidence (%)** dari sistem saat runtime, dan jangan mem-hardcode angka batas filter Risk Guard).
4. Akhiri "prompt_text" dengan instruksi wajib:
   - Output WAJIB berupa JSON valid tanpa teks tambahan di luar JSON.
   - market_regime harus salah satu dari: "TRENDING_UP", "TRENDING_DOWN", "RANGING", "HIGH_VOLATILITY_CHOP".
   - decision harus salah satu dari: "LONG", "SHORT", "NO_TRADE".
   - entry_type harus salah satu dari: "MARKET", "LIMIT", "NONE".
   - strategy_used HARUS persis sama dengan nilai field "name".
```

---

## 7. Integrasi MEXC Private Futures API (Aturan, Keamanan & Sinkronisasi)

Fitur eksekusi order langsung ke MEXC Futures bersifat **opsional (opt-in)** dan **tidak pernah auto-order tanpa konfirmasi user**. Seluruh rancangan teknis lengkap juga terdokumentasi di [docs/mexc_order_implementation.md](docs/mexc_order_implementation.md).

### A. Aturan Pembuatan API Key di MEXC
Saat membuat API Key di menu **Manage API → Create New API Key** (`Open API`):
- **Spot:** ❌ **Jangan centang apa pun** *(saldo Spot, Transfer, & Withdraw tetap terisolasi dan tidak bisa disentuh API Key ini)*.
- **Futures:** ✅ **Centang hanya 3 izin berikut:**
  - `Account`: **View Account Details** *(cek saldo USDT Futures & posisi terbuka)*
  - `Trade`: **View Order Details** *(cek status order, harga fill aktual, & riwayat close)*
  - `Trade`: **Order Placing** *(kirim Limit/Market order, cancel order, ubah leverage & SL)*
- **P2P:** ❌ **Jangan centang apa pun**.
- **IP Whitelist & Akses Lokal:**
  - Akses dari `localhost` dengan IP rumah (dinamis) diizinkan resmi oleh MEXC. API Key tanpa IP Whitelist otomatis **kedaluwarsa setiap 90 hari** dan perlu dibuat ulang.
  - Hindari penggunaan VPN/proxy publik yang berlokasi di yurisdiksi terlarang MEXC. Gunakan akses langsung (`https://contract.mexc.fm`) atau VPS pribadi ber-IP statis bila ingin IP Whitelist permanen.
  - Untuk membatasi risiko modal, pisahkan dana trading hanya di **Futures Wallet** (atau gunakan **Sub-Account MEXC**; endpoint & kode 100% sama, hanya API Key & Secret yang terpisah).

### B. Aturan Keamanan Kredensial (DB Terenkripsi, Tanpa Fallback `.env`) & Jaringan Lokal
Seluruh kredensial dan batas keamanan trading MEXC (`mexc_api_key`, `mexc_api_secret`, `mexc_trading_enabled`, `mexc_max_risk_usdt`, `mexc_max_margin_usdt`, `mexc_max_leverage`) **disimpan 100% di database MySQL (`app_settings`) — tanpa fallback ke `.env`** — dan dikelola langsung melalui tab **Settings → MEXC Futures Trading & Private API (DB Terenkripsi)**:
- **Enkripsi Fernet (`enc:v1:`):** `mexc_api_key` dan `mexc_api_secret` dienkripsi di [app/core/secrets_crypto.py](app/core/secrets_crypto.py) sebelum disimpan ke `app_settings`, tidak pernah dikirim balik dalam bentuk plaintext ke browser (hanya status tersimpan / masked), dan tidak pernah ditulis ke log.
- **Auto-Reconnect Private WS:** Begitu API Key/Secret atau `Mode Tracker` disimpan di Settings, koneksi **MEXC Private WebSocket** (`wss://contract.mexc.com/edge`) otomatis terhubung ulang atau berhenti menyesuaikan konfigurasi terbaru.
- **Kill Switch & Hard Safety Caps:** Toggle **Aktifkan Live Trading MEXC** (default `false` = mode Dry-Run / Preview) serta batas **Max Risk / Trade (USDT)**, **Max Margin / Trade (USDT)**, dan **Max Leverage (x)** divalidasi ketat di backend sebelum order dikirim.
- **File `.env` cukup berisi konfigurasi infrastruktur saja:**
```env
# Database MySQL
DATABASE_URL=mysql+pymysql://root:password@localhost:3306/mexc_scanner?charset=utf8mb4

# Web Server (gunakan 127.0.0.1 agar hanya bisa diakses dari laptop lokal)
APP_HOST=127.0.0.1
APP_PORT=8001
AUTO_START_SCHEDULER=true
```

### C. Verifikasi Koneksi & Izin Order via CLI
Sebelum mengaktifkan `MEXC_TRADING_ENABLED=true`, uji koneksi dan izin order menggunakan skrip CLI:
```bash
# 1. Uji read-only (cek saldo USDT Futures & posisi aktif)
.venv/bin/python scripts/test_mexc_private.py

# 2. Uji izin submit + cancel 1x LIMIT order ukuran minimum (-40% di bawah pasar)
.venv/bin/python scripts/test_mexc_private.py --test-order --symbol DOGE_USDT
```

### D. Rangkuman Action Private API MEXC & Guard Pengaman

#### 1. Action dari UI Dashboard yang Memanggil Private API MEXC
| Action di UI | Endpoint Private MEXC | Sifat |
|---|---|---|
| **Load / Refresh Topbar Saldo** | `GET /private/account/assets` & `GET /private/position/open_positions` | Baca saja |
| **Preview Order di Modal** *(Limit/Market)* | `GET /private/account/assets` & `GET /private/position/open_positions` | Baca saja |
| **Konfirmasi & Kirim Order** *(Limit / Market)* | `POST /private/position/change_leverage`, `POST /private/order/submit`, `GET /private/order/get/{id}` *(+ `POST /private/order/submit` Limit Close 50% jika **Auto TP50+BEP** dicentang & langsung filled)* | **Eksekusi Live** |
| **Cancel MEXC** *(dengan modal konfirmasi)* | `POST /private/order/cancel` *(membatalkan order `LIMIT_PENDING`)* | **Eksekusi Live** |
| **Pindahkan SL ke BEP (`MOVE_SL_BEP`)** | `GET /private/stoporder/list/orders` & `POST /private/stoporder/change_plan_price` *(hanya jika setup punya posisi MEXC aktif `FILLED`/`PARTIAL`)* | **Eksekusi Live** |

#### 2. Action Otomatis dari Background Tracker *(hanya setup dengan order MEXC aktif)*
| Kondisi di Tracker | Endpoint Private MEXC | Sifat |
|---|---|---|
| Cek order `LIMIT_PENDING` | `GET /private/order/get/{id}` | Baca saja |
| Limit Entry baru saja `FILLED` & **Auto TP50+BEP** aktif | `POST /private/order/submit` *(pasang Limit Close 50% di harga TP 50%)* | **Eksekusi Live** |
| Pantau posisi `FILLED` / `PARTIAL` *(partial close & SL dari HP MEXC)* | `GET /private/position/open_positions` & `GET /private/stoporder/list/orders` | Baca saja |
| **Auto TP50+BEP** tercapai *(TP parsial terisi / harga sentuh target)* | `POST /private/stoporder/change_plan_price` *(geser SL ke BEP + 0.1% buffer fee; tidak menimpa bila SL-BEP sudah diset manual)* | **Eksekusi Live** |
| Klik **Close MEXC / Close Position MEXC** (`POST /api/setups/{id}/order/close`) | `GET /private/position/open_positions` → `POST /private/order/submit` *(Market Close 100% sisa `holdVol` + batalkan sisa TP50)* → `GET /private/position/list/history_positions` | **Eksekusi Live** |
| Klik **Tautkan dari MEXC** (`POST /api/setups/{id}/order/sync`) | `GET /private/position/open_positions` + `GET /private/stoporder/list/orders` / `GET /private/order/list/open_orders/{symbol}` | Baca saja |
| Posisi terdeteksi tertutup penuh di MEXC | `GET /private/position/list/history_positions` *(+ `POST /private/order/cancel` bila masih ada sisa Limit TP 50%)* | Baca + Cleanup |

#### 3. Aksi Ubah Status (`Edit Status`) — Menyentuh MEXC vs 100% Lokal
- **✅ Mengubah ke MEXC (Private API):** **Hanya `Pindahkan SL ke BEP` (`MOVE_SL_BEP`)** — otomatis mengubah `stopLossPrice` pada stop-order aktif di MEXC *(bila setup punya posisi MEXC aktif & `MEXC_TRADING_ENABLED=true`)*.
- **❌ 100% Lokal di Database App (TIDAK menyentuh MEXC sama sekali):**
  - `EXTENDED` *(perpanjang expiry)*, `OPEN` *(reset pantau ulang)*, `MANUAL_TAKEN`, `MANUAL_SKIPPED`, `CLOSED_MANUAL_TP`, `CLOSED_MANUAL_CL`, `BEP`, `EXPIRED`, `ENTRY_HIT`, serta edit manual angka **Entry / SL / TP** biasa di modal Edit Status.

#### 4. Aturan Guard Backend
- **Master Toggle Private API (`mexc_private_enabled`):** Jika dimatikan (`OFF`), **seluruh** koneksi Private API & Private WebSocket MEXC (termasuk baca saldo/posisi) langsung berhenti total dan `mexc_trading_enabled` otomatis dipaksa `OFF`, sementara Public WS (live chart & live tracker) + AI Event Radar tetap berjalan 100% normal.
- **Kill Switch (`MEXC_TRADING_ENABLED`):** melindungi UI sekaligus seluruh endpoint eksekusi (`/api/setups/{id}/order`, `/cancel`, `/close`, & sync `SL→BEP`).
- **Close Position 100% & Tautkan Posisi dari MEXC:** Untuk posisi `FILLED`/`PARTIAL`, tersedia tombol **`Close MEXC` / `Close Position MEXC`** untuk menutup penuh 100% sisa kontrak (`remaining_vol`) via Market Close lalu otomatis menentukan status akhir (`CLOSED_MANUAL_TP`, `CLOSED_MANUAL_CL`, atau `BEP`). Untuk order/posisi yang dibuka langsung di aplikasi/web MEXC, tersedia tombol **`Tautkan dari MEXC`** (dengan proteksi anti-dobel `409 Conflict` antar strategi) agar langsung tersinkron penuh ke tracker & Telegram.
- **Konfirmasi 2-Tahap:** tombol kirim order hanya aktif jika preview valid (`can_execute=true`), `MEXC_TRADING_ENABLED=true`, dan checkbox konfirmasi eksplisit dicentang (`confirm_execute=true`).
- **Anti-Double-Order & Idempotensi:** menolak order ganda pada setup yang sama (HTTP `409`), menggunakan `externalOid` unik per eksekusi, serta **tidak pernah melakukan blind-retry pada request `POST`** (retry otomatis `429`/`510` hanya berlaku untuk request baca `GET`).
- **Position Sizing, Slippage Guard & Liquidation Guard:** default mode **Margin USDT** (juga mendukung **Risk USDT**), pembulatan presisi `Decimal` ke `priceUnit` & `floor` ke `volUnit`, memperhitungkan estimasi fee API pada R:R aktual, memblokir Market Order bila slippage melebihi batas (`> 0.5%` atau `> 0.5x ATR14 LTF`), serta menampilkan **`Est. Liq Price`** dan memblokir Isolated order jika harga likuidasi lebih dekat dari Stop Loss (dilengkapi tombol cepat 1-klik **`↺ Turunkan ke {x}x`**).
- **Manajemen Posisi Otomatis di modal order (opsional):** dua pilihan saja.
  - **Tidak ada (Manual)** *(default)*: hanya Entry, SL awal, dan TP 100% — tahan sampai SL/TP (didukung replay §9).
  - **Auto Partial TP 50% + Auto SL → BEP** (minimal `2 kontrak`): memasang Limit Close 50% kontrak di harga **50% menuju TP** (tetap, tidak bisa diatur), lalu saat tercapai Tracker memindahkan SL sisa posisi ke **BEP + 0.1% buffer fee** di MEXC (tidak menimpa SL-BEP manual). Modal menampilkan hitungan R: dengan TP 2R → partial di +1R, kena TP +1,5R (tanpa partial +2R), berbalik setelah partial +0,5R (tanpa partial −1R). Bila Limit Partial TP gagal dipasang atau kontrak terlalu sedikit untuk dibagi, otomatisasi **dibatalkan** dan SL awal tetap (tidak ada SL→BEP 100% posisi).
  - Opsi lama **Auto SL → BEP saja** (`SL_BEP_ONLY`) dihapus untuk order baru (API menolak dengan `422`); order lama dengan mode itu tetap dipantau tracker sampai selesai.

### E. Sinkronisasi 2-Arah di Outcome Tracker (MEXC sebagai *Source of Truth*)
Untuk setup yang terhubung ke `order_executions` aktif (`LIMIT_PENDING`, `FILLED`, `PARTIAL`), Outcome Tracker ([app/core/tracker.py](app/core/tracker.py)) menjadikan data aktual MEXC sebagai acuan utama (menggantikan simulasi candle lokal dan tidak menandai `EXPIRED` selama order/posisi MEXC masih aktif):
- **Limit Order terisi di MEXC:** `dealAvgPrice` otomatis masuk ke `order_executions.avg_fill_price` & `trade_setups.manual_entry_price` (tampil sebagai **`ME`**), dan status `OPEN` → `ENTRY_HIT`.
- **Order Limit dibatalkan di MEXC:** status order otomatis berubah ke `CANCELED`.
- **TP Sebagian (*Partial Close*) di aplikasi/web MEXC:** saat `holdVol` berkurang, status order menjadi `PARTIAL`, sisa kontrak (`remaining_vol` & `remaining_pct`) langsung tampil pada badge **`MEXC: PARTIAL (X/Y • Z%)`** & kotak detail, dan event **`MEXC_PARTIAL_CLOSE`** dicatat di riwayat setup (posisi tetap dipantau sampai sisa kontrak tertutup 100%).
- **Geser SL ke BEP langsung di aplikasi/web MEXC:** tracker membaca `stoporder/list/orders`; jika `stopLossPrice` digeser ke area Entry/BEP atau profit lock, App otomatis mengisi `sl_bep_price` (garis `SL-BEP` tampil di chart & event `SL_MOVED_TO_BEP` tercatat).
- **Posisi tertutup penuh di MEXC (TP, SL, BEP, atau Close Manual):** tracker mengambil `closeAvgPrice`, `realised` PnL, dan `totalFee` dari `history_positions`, menyimpannya di `order_executions`, serta otomatis menyelesaikan status setup (`HIT_TP`, `HIT_SL`, `BEP`, `CLOSED_MANUAL_TP`, atau `CLOSED_MANUAL_CL`) lengkap dengan panel **Perbandingan Rencana AI vs Hasil Aktual MEXC**.

---

## 8. Cleansing / Reset Data Scan & Setup

Untuk memulai ulang pencatatan scan & setup dari awal (`Run #1` / `Setup #1`) **tanpa** menghapus pengaturan aplikasi (`app_settings`), daftar model AI (`ai_models`), maupun strategi & prompt (`strategies`), pastikan tidak ada scan yang sedang berjalan lalu jalankan query MySQL berikut:

```sql
USE mexc_scanner;

SET FOREIGN_KEY_CHECKS = 0;
TRUNCATE TABLE order_executions;
TRUNCATE TABLE scan_evaluations;
TRUNCATE TABLE trade_setups;
TRUNCATE TABLE scan_runs;
SET FOREIGN_KEY_CHECKS = 1;
```

---

## 9. Audit Performa Historis (`scripts/analyze_setups.py`)

Script read-only untuk mengevaluasi performa historis `trade_setups` berdasarkan **Win Rate**, **Total R**, **Expectancy (R-multiple)**, **Profit Factor**, serta diagnostik **TP50-hit → reversal SL**, **Missed-TP**, dan **Worst Symbols** (dikelompokkan per strategi, market regime, band confidence, sesi UTC, model LLM, HTF bias, entry type, dan DSS):

```bash
# Audit seluruh data historis
.venv/bin/python -m scripts.analyze_setups

# Audit 30 hari terakhir (atau rentang tanggal spesifik) + ekspor CSV/JSON
.venv/bin/python -m scripts.analyze_setups --days 30
.venv/bin/python -m scripts.analyze_setups --start 2026-11-26 --end 2026-12-03 --include-bep --csv audit.csv --json audit.json
```

### Replay Setup di Candle Asli (`scripts/replay_setups.py`)

`analyze_setups` hanya membaca status yang dilacak tracker, sehingga setup yang di-skip Entry Agent (`MANUAL_SKIPPED`) tidak pernah diketahui hasilnya. `replay_setups` memutar ulang **seluruh** setup di candle 5m publik: entry terisi → SL atau TP mana yang tersentuh lebih dulu (SL & TP di candle yang sama = SL, konservatif), timeout 48 jam setelah fill, tanpa fee. Output per strategi, arah, **searah BTC HTF** (`ALIGNED/AGAINST/NEUTRAL`), mode scan, model, confidence, plus perbandingan varian **TP cap** (entry & SL sama). Read-only.

```bash
.venv/bin/python -m scripts.replay_setups --days 14
.venv/bin/python -m scripts.replay_setups --start 2026-12-04 --end 2026-12-13 --tp-caps 1.5,2,3 --csv replay.csv
# Jika API MEXC diblokir dari jaringan lokal, pakai candle futures Gate.io (proxy harga, bukan identik):
.venv/bin/python -m scripts.replay_setups --days 14 --source gate
```

**Hasil replay 4–12 Des 2026 (145 setup, 109 terisi) yang mendasari Filter Searah BTC & TP Cap:**

| Kondisi | Trade terisi | PF | Win |
|---|---|---|---|
| Semua setup (aturan lama) | 109 | 0.72 | 17.5% |
| Searah BTC HTF | 42 | 1.67 | 29% |
| Melawan / BTC netral | 67 | 0.18 / 0.37 | 0–14% |
| Simulasi **SOFT + TP cap 2R** (aturan baru) | 54 | **1.75** | 45% |

Catatan: sampel ±1 minggu saat BTC bearish (belum ada sampel LONG saat BTC bullish). Ulangi replay ini rutin (mis. mingguan di VPS) sebelum menyimpulkan.

Temuan lain dari replay yang sama: confidence AI tidak berkorelasi dengan hasil (band 65 justru terbaik, jadi menaikkan `min_confidence` bukan solusi akurasi); `SWING_CONTRARIAN_SQUEEZE` 0 TP dari 11 trade terisi; mode `AI_EVENT_DRIVEN` 0 TP dari 17; detektor BTC Intraday Reversal **tidak** memprediksi arah BTC 1–4 jam berikutnya (±48% benar dalam replay 60 hari) — gunakan sebagai alarm risiko, bukan pemicu entry.

### Replay BTC Desk Playbook (`scripts/replay_btc_playbooks.py`)

BTC Desk tahap B2 (desain & hasil: `docs/btc_desk_plan.md` §7.2). Detektor P1–P3 di replay sama persis dengan loop live di `/btc` (mode sinyal, tanpa order/AI). In-sample 2026-01-01 → 2026-09-01 untuk menyetel, out-of-sample 2026-09-01 → 2026-12-14 hanya diuji sekali dengan parameter terkunci.

```bash
.venv/bin/python -m scripts.replay_btc_playbooks fetch --base-url https://contract.mexc.fm   # cache kline ke data/btc_klines/
.venv/bin/python -m scripts.replay_btc_playbooks regime --workers 8                         # snapshot regime B1 historis (±7 menit)
.venv/bin/python -m scripts.replay_btc_playbooks grid --playbook P2                         # grid in-sample (PF per paruh + tetangga)
.venv/bin/python -m scripts.replay_btc_playbooks run --sample IN --save                      # simpan run ke DB (tampil di /btc)
```

Detektor memasang order limit di atas kertas (status menunggu isi / berjalan / selesai / tidak terisi) dengan SL minimal k × ATR 1h. Hasil in-sample desain ulang 2026-12-14: P2 PF 1.57 tetapi Januari menyumbang 71% total R, P3 gagal di paruh Mei–Agu, P1 diparkir. P2 kemudian gagal di out-of-sample (PF 0.65), dan validasi multi-tahun di arsip publik Binance 2020–2025 (`--source binance fetch|regime|run --sample VAL`) menunjukkan P2/P3 tidak punya keunggulan (PF 0.94 / 0.91). Tidak ada playbook yang lolos.

### BTC Desk T1 — Breakout 4h (backtest & paper forward)

Desain dan hasil: `docs/btc_desk_plan.md` §7.5–7.8.

**Strategi T1:**
- Order stop di kanal Donchian 55 candle 4h.
- SL 2 × ATR14, TP 5R, maks 7 hari.
- PF ±1.2 di Binance 2020–2025 dan MEXC 2026.

**Backtest** (`scripts/backtest_btc_breakout.py`):
- `funding`, `grid` (khusus DEV), `run --sample VAL|MEXC`, `filters`.
- Cache arsip `data.binance.vision`.

**Paper forward** (`app/core/btc_t1_paper.py`, bagian "Paper T1" di `/btc`):
- Mencatat **T1** dan **T1 + ADX ≥ 20** bersamaan.
- Setiap candle 5m tutup, fungsi backtest yang sama diputar ulang pada data MEXC sejak tanggal mulai paper. Paritas dengan backtest dicek otomatis.
- Modal virtual 1.000 USDT, risiko 1% per trade.
- Tanpa order nyata, tanpa AI.
- Matikan dengan `POST /api/btc/t1-paper/settings {"enabled": false}`.

### Replay Manajemen Posisi (Invalidasi, BTC Reversal, SL→BEP) — data VPS 4–12 Des 2026

Diukur dengan candle **MEXC** (`contract.mexc.fm`, dicek silang dengan Gate.io — selisih harga BTC median 0.006%) pada 114 setup terisi (TP dibatasi 2R) dan subset yang lolos Filter Searah BTC SOFT (57 trade, PF 1.64). Hanya kesimpulan yang sama di kedua sumber data yang dijadikan setting:

| Aturan | Temuan | Keputusan |
|---|---|---|
| **BTC Reversal sebagai alarm** posisi berjalan (melawan arah posisi) | Ambang 1.5–2.0%: tutup di harga saat peringatan **±+8.9R** lebih baik daripada ditahan (22 trade). Ambang 1.0% justru lebih buruk (menutup posisi bagus) | `btc_reversal_pct_threshold` = **1.5** |
| **BTC Reversal sebagai gate** setup baru | Setup yang dibuat saat BTC baru berbalik melawan (ambang 1.0%): PF 0.25–0.60 (13 trade, −6.8R); sisanya PF 2.30. Ambang 1.5–2.0% hanya menangkap sepertiganya | setting baru `btc_reversal_gate_pct_threshold` = **1.0** |
| BTC Reversal sebelum entry terisi (batalkan order) | Tidak konsisten antar ambang & sumber data | tidak dijadikan aturan |
| Peringatan "harga ≥ 75% menuju SL" | 49 dari 54 berakhir SL, tetapi cut manual di titik itu **lebih buruk** (−44.1R vs −40.4R) | tetap WARNING, pesan diganti: *biarkan SL bekerja* |
| Saran SL→BEP | Pada setup yang lolos aturan sekarang, memindah SL ke BEP **selalu menurunkan hasil** di semua trigger 0.5–1.75R (+19.2R → +6.5 s/d +15.2R), di kedua sumber data: winner yang sempat retrace ikut ter-BEP | `bep_suggest_tp_pct` = **0**, lalu setting dan opsi popup *SL→BEP saja* **dihapus** (2026-12-13); tahan sampai SL/TP atau pakai Partial 50% + BEP |
| Min/Max ATR, Min Confidence, Risk Profile | Setelah Filter Searah BTC, tidak ada pola yang konsisten | tidak diubah |
| Banyak setup searah sekaligus | >12 setup searah dalam 12 jam: 0 TP (0/6 MEXC, 0/4 Gate); 8–12 tidak konsisten | `max_active_same_direction` = **12** |
| Setup ulang di simbol yang sama < 4 jam | PF 0.47–0.55 (8–9 trade) | `sl_cooldown_minutes` = **120** |

Untuk trading manual, **Auto Cek Invalidasi** (`invalidation_check_enabled`) sebaiknya **aktif**: peringatan BTC Reversal pada setup/posisi hanya muncul jika checker ini berjalan. Pesan peringatan kini memberi aksi jelas: posisi ENTRY → *pertimbangkan tutup/kecilkan risiko*, setup OPEN → *pertimbangkan batalkan order*. Sampel masih ±1 minggu; ulangi replay setelah data baru terkumpul.

### ### Perubahan Prompt & Keputusan AI Automation (2026-12-12)

- **Ukuran posisi Entry Agent ditentukan kode, bukan LLM.** Field `position_size_multiplier` dihapus dari schema dan prompt. Multiplier = 1.0 kecuali pengurangan losing streak aktif (`automation_losing_streak_reduce_after` tercapai → `automation_losing_streak_size_multiplier`). Dasar: di paper, multiplier LLM tidak berkorelasi dengan hasil (r ≈ 0.01), dan 7 kasus mengecilkan size walau pengurangan belum aktif. Dampak: posisi paper rata-rata lebih besar dari sebelumnya; batas risiko Risk Engine tetap berlaku. Nilai asli LLM tidak lagi dicatat.
- **Konteks `strategy_track_record`** (win rate & avg R strategi, total dan arah yang sama, dari posisi CLOSED) ditambahkan ke input Entry Agent. Sampel < 10 harus diperlakukan sebagai belum meyakinkan (dinyatakan di prompt).
- **Prompt Position Manager dipangkas** (~9,6 KB → ~3,4 KB). Aturan yang sudah dijaga kode (guardrail anti-panik & anti-over-partial) dirangkum menjadi prinsip, tanpa daftar angka berlapis. Enum aksi dan schema JSON tidak berubah.
- **Skrip kalibrasi** `scripts/analyze_ai_calibration.py` (read-only): win rate dan avg R per rentang confidence Entry Agent, serta korelasi confidence–R.
- **Tidak diubah:** field `confidence` Entry Agent tetap dipakai Risk Engine (`min_entry_confidence`). Belum ada pengganti yang terbukti lebih baik; dengan 34 sampel, korelasinya tidak bermakna. Aturan SL Position Manager (MOVE_SL di zona rugi) juga tetap, karena bukti sebelum/sesudah guardrail belum cukup untuk mengubahnya.

Penghematan Panggilan Position Manager (Call-Budget Guard)

Audit paper 4–12 Des 2026 (809 keputusan PM untuk 65 posisi): pemicu `CANDLE_CLOSE` menghasilkan 489 panggilan LLM, 483 di antaranya `HOLD`, dan hanya 6 aksi (semuanya `CANCEL_ORDER`). Sebanyak 45 panggilan lain menghasilkan `MOVE_SL`/`PARTIAL_CLOSE` yang langsung ditolak karena *Action cooldown*. Scheduler kini menerapkan dua penjaga, tanpa mengubah setting dan tanpa migrasi:

- **`CANDLE_CLOSE` dilewati untuk posisi `OPEN`/`PARTIAL`.** Tetap berlaku untuk order LIMIT `PENDING` (menunggu ≥30 menit). Pemicu lain (`PNL_MILESTONE`, `BTC_SHOCK`, `INVALIDATION_SIGNAL`, `PRICE_RAN_AWAY`) tidak berubah.
- **Saat *action cooldown* (`position_action_cooldown_minutes`) masih aktif, pemicu non-kritis dilewati tanpa memanggil LLM.** Pemicu kritis (`CRITICAL_TRIGGERS`: `BTC_SHOCK`, `INVALIDATION_SIGNAL`, `MANUAL_TRIGGER`, `PRICE_RAN_AWAY`, `SL_BREACHED_BEFORE_FILL`, `SETUP_EXPIRED`) tidak pernah dilewati. Sinyal yang dilewati tidak dicatat sebagai terpicu, sehingga dievaluasi ulang setelah cooldown selesai.

Ringkasan siklus mencatat `skipped_candle_close_active` dan `skipped_action_cooldown`. Yang belum dicakup: validasi SL (`MOVE_SL` melewati harga pasar / tidak lebih ketat) masih terjadi setelah LLM menjawab, karena nilai SL baru hanya ada di keputusan AI.

### Analisa AI Automation (Paper 7–11 Des 2026) & Skrip Audit (`scripts/analyze_automation.py`)

Skrip read-only untuk menilai apakah Entry Agent dan Position Manager menambah nilai di atas scanner. Skrip memutar ulang setup dan posisi paper di candle 5m asli (MEXC, atau Gate.io sebagai cek silang). R dihitung tanpa fee: R aktual ditambah kembali fee-nya supaya sebanding dengan baseline *hold sampai SL/TP awal*.

```bash
.venv/bin/python -m scripts.analyze_automation --start 2026-12-12              # periode paper baru (aturan scanner sekarang)
.venv/bin/python -m scripts.analyze_automation --start 2026-12-07 --end 2026-12-12 --source gate
```

Output: (1) Entry Agent APPROVE vs SKIP vs ditolak Risk Engine, untuk semua setup dan subset yang lolos aturan scanner sekarang (strategi Router + Filter BTC SOFT + BTC Intraday Gate); (2) aksi Position Manager vs hold; (3) pantauan order yang dibatalkan per pemicu dan BTC_SHOCK pada posisi terbuka; (4) Go/No-Go (50+ trade closed dan PF dalam R > 1.2).

**Hasil paper 7–11 Des 2026** (61 posisi, 34 closed; sebelum aturan scanner 12 Des; model LLM berganti beberapa kali; TP baseline dibatasi 2R):

| Pertanyaan | Temuan (MEXC / Gate.io) | Keputusan |
|---|---|---|
| Entry Agent menambah nilai? | Semua setup: APPROVE avgR −0.09 / −0.11, SKIP −0.08 / +0.05 (tidak berbeda). SKIP hanya membantu pada setup yang kini sudah diblokir scanner (19/20 alasan SKIP menyebut BTC/makro). Pada setup yang lolos aturan sekarang, SKIP justru membuang trade bagus (5 terisi: 4 TP di MEXC, 4/4 TP di Gate; 12/20 SKIP beralasan "B-grade") | Prompt Entry Agent: label grade dan alasan makro BTC yang sudah dicek validator bukan alasan SKIP |
| MOVE_SL ke BEP (≤ +0.25R) tanpa partial | −2.63R (5 trade) / −0.62R (4 trade) vs hold; definisi BEP ketat (±0.25% harga): −3.46R / −1.46R. Sama dengan temuan scanner | Guardrail **Anti-BEP**, milestone +25% dihapus, redirect BEP di anti-over-partial dihapus, prompt PM tidak lagi menyuruh "kunci BEP" |
| MOVE_SL kunci profit (> +0.25R) | −0.50R / −0.50R (6 trade) | tetap diizinkan (sampel kecil) |
| PARTIAL_CLOSE ≥ 50% ke TP (+ BEP) | +1.86R / +1.86R (9 trade) | tidak diubah |
| CLOSE_NOW oleh PM | +3.13R / +0.13R (5 trade) | tidak diubah |
| CANCEL karena PRICE_RAN_AWAY / CANDLE_CLOSE | membatalkan lebih baik: +4.3R / +2.3R dan +2.0R / +2.8R | tidak diubah |
| CANCEL karena BTC_SHOCK | 3 dari 4 order akan TP (−5.2R di kedua sumber) | **dipantau** lewat skrip (sampel terlalu kecil) |
| BTC_SHOCK pada posisi terbuka | tutup di harga pemicu −1.60R vs hold −2.00R (5 trade), searah dengan temuan alarm scanner | **dipantau** |
| Risk per trade | Replay setup APPROVE (57 trade): max drawdown 15% pada risk 1% vs 40% pada risk 3% | `max_risk_per_trade_pct` 3 → **1** |
| Daily loss / losing streak | Hari terburuk ±−1.3% (batas 20% tidak pernah tersentuh); streak terpanjang 6 (batas 7) | `max_daily_loss_pct` 20 → **5**; streak tidak diubah |
| Cooldown SL simbol | Scanner sudah 120 menit (setup ulang < 4 jam PF 0.47–0.55) | `symbol_sl_cooldown_minutes` 60 → **120** |
| Go/No-Go | 34 trade closed, PF dalam R 0.90 (PF USDT 1.27 hanya efek ukuran risk yang berubah-ubah) | **NO-GO**; hitung ulang mulai 12 Des sebagai periode paper baru (±12–14 hari untuk 50 trade) |

**Guardrail Anti-BEP (`position_manager.py`, `BEP_ZONE_MAX_LOCK_R = 0.25`):** pada pemicu non-kritis (`PNL_MILESTONE`, `CANDLE_CLOSE`) dan setup yang belum `INVALIDATED`, `MOVE_SL` yang mengunci ≤ +0.25R (zona BEP atau rugi) diubah menjadi `HOLD`. Perpanjangan atau pelepasan TP di keputusan yang sama ikut dibatalkan. Pemicu kritis (`BTC_SHOCK`, `INVALIDATION_SIGNAL`, `MANUAL_TRIGGER`, …) tidak dibatasi. `PARTIAL_CLOSE` di bawah +50% kini selalu menjadi `HOLD` (SL awal tetap). Milestone profit kini hanya +50% dan +75% (paper: milestone +25% = 112 panggilan LLM, 91 HOLD, sisanya umumnya SL→BEP).

**Duplikasi & biaya:** konteks makro BTC di Entry Agent mengulang F6/Gate; losing streak diatur di prompt Entry Agent, pengurangan size, dan circuit breaker; cooldown SL di scanner dan automation. AI Critic tetap OFF saat automation aktif. Estimasi dari panjang teks (token belum dicatat di DB): ±41k token input per posisi sebelum call-budget guard dan prompt baru, ±10k sesudahnya; penghapusan milestone +25% memangkas ±14% panggilan PM lagi.

Migrasi setting: `update_database/20261212_automation_risk_tuning.sql` (hanya menimpa 3 nilai `automation_config`; mode, kill switch, dan kunci LIVE tidak disentuh).

### Kesiapan Paper Shadow: Go/No-Go dalam R, Periode Paper, Approval SEMI_AUTO, Token LLM

Panel **🚦 Kesiapan Paper Shadow (Go/No-Go)** di `/automation` (API `GET /api/automation/paper/readiness`) menampilkan:
- **Gate Paper → Semi-Auto Live:** jumlah trade closed vs 50, PF dalam R (syarat > 1.2), total/rata-rata R, winrate, max drawdown dalam R, losing streak terpanjang. R = PnL bersih setelah fee ÷ risk awal posisi. PF USDT di kartu Equity bisa menyesatkan karena risk per trade berubah-ubah (paper 7–11 Des: PF USDT 1.27, PF R 0.90).
- **Periode paper:** Go/No-Go dihitung sejak awal periode (`app_settings.automation_paper_epoch`, diisi 2026-12-12 00:00 UTC oleh migrasi). Tombol **Mulai Periode Baru** memulai hitungan dari sekarang tanpa menghapus histori (`POST /api/automation/paper/epoch`); **Seluruh Histori** menghitung semua data. Berbeda dengan *Reset Paper* yang menghapus posisi/order.
- **Approval SEMI_AUTO:** usulan yang lolos Risk Engine lalu disetujui vs ditolak manual (gate Semi-Auto Live: > 80% dari minimal 20 usulan).
- **Biaya LLM:** jumlah panggilan LLM dan token per trade closed. Token dicatat di `ai_decision_logs.prompt_tokens` / `completion_tokens` sejak migrasi.

Realisme paper: leverage paper otomatis diturunkan sampai harga likuidasi (isolated, MMR dari `contract/detail`) berada di belakang SL plus bantalan 0.2% — pada 50x, 35 dari 61 posisi paper 7–11 Des akan terlikuidasi di MEXC sebelum SL. Mode `SEMI_AUTO` kini juga mendapat evaluasi SL/TP/fill dari tick WebSocket, seperti `PAPER`. Panel *AI vs Statis* dan *Simulasi What-If* hanya menghitung posisi yang benar-benar terisi, menampilkan R, dan What-If memakai TP awal maksimal 2R.

Migrasi: `update_database/20261212_paper_shadow_metrics.sql` (kolom token + epoch paper; tidak menyentuh mode, kill switch, atau LIVE). Kolom token juga ditambahkan otomatis saat aplikasi start.

---

## 10. AI Critic (Tahap 2) & Perbandingan Risk Profile

Saat **AI Second-Opinion / Critic (`ai_critic_enabled`)** diaktifkan di **Settings & AI**, setiap kandidat `LONG`/`SHORT` dengan `confidence >= min_confidence` yang **lolos validator deterministik** (Filter Searah BTC, BTC Intraday Gate, R:R, ATR, dll.) diperiksa ulang oleh **Senior Risk Reviewer (Tahap 2)** memakai level final (TP sudah dibatasi `tp_max_rr`, SL sudah diberi buffer). Setup yang ditolak validator tidak memanggil Critic (hemat token). Cek DB-dependent (konflik OPEN, cooldown, batas searah) tetap dijalankan saat menyimpan.
- **Mode (`ai_critic_mode`):**
  - **SARAN (`ADVISORY`, default):** setup tetap disimpan; bila Critic `REJECT`, tabel setup menampilkan badge ⚠️ *Critic: berisiko*, detail setup menampilkan alasan & `risk_flags`, dan notifikasi Telegram setup baru menambah baris ⚠️. Cocok untuk trading manual — keputusan entry tetap di tangan Anda, dan semua setup tetap bisa di-replay untuk mengukur akurasi Critic.
  - **BLOKIR (`BLOCK`):** setup yang di-`REJECT` tidak disimpan (dicatat di `scan_evaluations` dengan prefix `[AI CRITIC]`). Pakai hanya bila data mode SARAN membuktikan setup ⚠️ memang lebih sering kena SL.
- **Dasar perubahan (data VPS Des 2026):** 65% penolakan Critic lama sudah tercakup Filter Searah BTC SOFT; ~30% jawaban Critic terpotong sehingga lolos tanpa dicek (kelompok terburuk, PF 0.74); Critic lama dipanggil sebelum validator dan menilai level mentah.
- **Ketahanan jawaban:** budget token Critic minimal 1536 (maks 4096), 1× retry dengan budget 2× bila jawaban kosong/JSON terpotong, dan verdict tetap diambil dari JSON terpotong bila pasangan `"verdict"` utuh (`partial: true`).
- **Yang diperiksa AI Critic:** lokasi entry vs resistance/support mayor `HTF`/`macro_tf` (terutama entry `MARKET`), kondisi sangat choppy (`adx14 < 16` & `chop14 > 64`), red flag derivatives/microstructure (`orderbook.spread_pct > 0.25%`, `funding_extreme + funding_imminent`), serta kelemahan ekstrem `relative_strength_vs_btc`.
- **Bukan alasan `REJECT`:** `RS vs BTC` netral, volume moderat pada `LIMIT` pullback/retest, atau ADX `18–24` selama struktur EMA & S/R jelas.
- **Fail-open:** jika panggilan API Critic tetap gagal setelah retry, setup dianggap `APPROVE` (`skipped: true`, badge abu-abu *Critic gagal*) agar gangguan jaringan tidak membuang setup valid.

### Perbandingan Mode `Risk Profile`

| Aspek | `CONSERVATIVE` (Ketat) | `MODERATE` (Seimbang) | `AGGRESSIVE` (Longgar / Taktis) |
|---|---|---|---|
| **Target Kualitas** | A-Grade (konfluensi lengkap) | B-Grade (struktur & R:R sehat) | B/C-Grade & early entry |
| **Min R:R** | Standar strategi (`1.5–2.5`) | Standar `-0.2` (min `1.3`) | Standar `-0.3` (min `1.2`) |
| **Prescreen Volume** | Ketat (`1.15x–1.35x`) | Sedang (`1.0x–1.1x`) | Longgar (`0.8x–0.9x`) |
| **HTF `MIXED` (Filter F1)** | Ditolak kecuali conf `> 85` | Ditolak kecuali conf `> 85` | **Diizinkan** |
| **AI Critic (Tahap 2)** | Tolak jika ≥1 cacat fatal **atau** ≥2 red flag serius | Hanya tolak cacat fatal jelas | Hanya tolak cacat fatal jelas |
| **Saran Min Confidence** | `75 – 80` | `65 – 75` | `60 – 70` |

**Pengaman yang tetap ketat di semua mode:**
- Geometri `SL / Entry / TP` & batas jarak ATR (`MARKET` ≤ `0.75x ATR`, `LIMIT` ≤ `3.5x ATR`).
- **Hard Filter F2** (larangan `LONG` saat LTF `DSS > 70` dan `SHORT` saat LTF `DSS < 30`).
- **Hard Filter F3 & F4** (larangan counter-trend HTF & konflik arah `BTC_USDT` pada strategi scalp).
- **SL Cooldown** (`sl_cooldown_minutes`) & **Maks Pair Aktif Searah** (`max_active_same_direction`).

---

## 11. Menjalankan Pengujian

```bash
.venv/bin/python -m pytest -v
```
