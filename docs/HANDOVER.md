# HANDOVER — MEXC AI Setup Scanner & AI Automation

> Dokumen onboarding untuk AI agent / developer baru. Baca file ini **pertama**, lalu rujuk dokumen lain sesuai kebutuhan.
> Terakhir diperbarui: 2026-12-13 • Basis commit: `9d0729e` (dokumen desain BTC Desk `docs/btc_desk_plan.md`, draft, belum dikerjakan; sebelumnya `fe3ce00` layar penuh Kantor 3D; sebelumnya `aca24c7` /live tab **Kantor 3D** Three.js: kantor realistis, agen jalan/ngopi/sofa, kualitas Tinggi/Hemat, label anti-tabrakan; sebelumnya `816628d` suara notifikasi Scanner terbuka di tablet/HP + tombol "Ketuk untuk suara"; sebelumnya `4d6dc1c` UI Scanner/Spot//flow/panduan dirapikan, tema bersama bawaan gelap, tamu diarahkan ke login di semua halaman; sebelumnya `695f610` UI /automation; sebelumnya `3895319` UI /live dirapikan + `frontend/ui_tokens.css` sebagai acuan gaya; sebelumnya `a06c480` /live dua tampilan: Flow Pipeline + Kantor isometrik, Tahap 0–5; sebelumnya `59d64dd` Mode Sepi tanpa Contrarian Squeeze; sebelumnya `91ebbb2` /live: info Mode Market Sepi, perbaikan bug status/log/WS, UI modern ringan; sebelumnya `e57d66e` info per field Mode Sepi, hapus Saran SL→BEP, interval BTC Radar, dan `be2770e` checkbox Mode Market Sepi). Deploy VPS terakhir yang tercatat: `69b0f5b` (2026-12-13, termasuk migrasi `update_database/20261213_*.sql`). **Epoch paper dimulai ulang 2026-12-13** dengan **Mode Market Sepi aktif di VPS** (epoch 2026-12-12 tidak mendapat trade). Ringkasan perubahan terbaru ada di §7. Cek `git log --oneline -10` untuk commit terkini.
> Fokus berikutnya: kumpulkan periode paper baru mulai 2026-12-13 (aturan scanner + Guardrail Anti-BEP + setting risk baru + Mode Market Sepi aktif) sampai 50+ trade, pantau di panel **🚦 Kesiapan Paper Shadow** di `/automation` (PF dalam R, Go/No-Go, approval SEMI_AUTO, token LLM) dan `scripts/analyze_automation.py` (README §9). Setelah 50 trade PAPER, jalankan satu periode `SEMI_AUTO` untuk mengumpulkan approval rate (syarat > 80% dari 20+ usulan). Go/No-Go per 2026-12-12: **NO-GO** (34 trade, PF dalam R 0.90). Phase 6 (live) tetap terkunci.

---

## 1. Apa Aplikasi Ini?

Aplikasi lokal Python (FastAPI + MySQL + frontend vanilla JS) yang:

1. **Scanner**: memindai pair **MEXC Futures USDT-M**, menghitung indikator deterministik, meminta LLM menilai setup (LONG/SHORT/NO_TRADE + Entry/SL/TP), memvalidasi dengan Risk Guard, menyimpan ke `trade_setups`, dan melacak outcome (`tracker.py`).
2. **AI Automation** (`app/automation/`): Entry Approval Agent + Position Manager Agent di atas **Hard Risk Engine** deterministik. Saat ini berjalan penuh di **Paper (shadow)**; **Live belum diaktifkan (terkunci)**.
3. Fitur pendamping: Spot/DCA tracker Indodax (`/spot`), notifikasi & kontrol Telegram, Live AI Office 2D (`/live`), eksekusi order manual MEXC (opsional).

**Prinsip inti:** *Hybrid Deterministic + AI*. LLM memutuskan; kode deterministik (`risk_engine.py`, `order_sizing.py`, executor) membatasi. **AI tidak boleh bisa melewati Risk Engine.** Jangan pernah melanggar ini.

Dokumen lengkap lain:
| File | Isi |
|---|---|
| [README.md](../README.md) | Fitur, instalasi, setting, API — sangat detail |
| [docs/ai_automation_implementation_plan.md](ai_automation_implementation_plan.md) | Arsitektur & roadmap Phase 1–6 (**sumber kebenaran milestone**) |
| [docs/mexc_order_implementation.md](mexc_order_implementation.md) | Integrasi MEXC private API/order |
| [docs/vps_deployment_guide.md](vps_deployment_guide.md) | Deploy VPS 24/7 |
| [docs/btc_desk_plan.md](btc_desk_plan.md) | Draft desain modul BTC Desk (trading khusus BTC_USDT + Regime Engine pengganti filter BTC alt) — belum dikerjakan |
| [docs/deploy-updates-routine-prompt.md](deploy-updates-routine-prompt.md) | Rutinitas deploy update |

---

## 2. Status Milestone Saat Ini

| Phase | Status |
|---|---|
| 1 Foundation, Risk Engine, Audit Log | ✅ Selesai |
| 2 Paper Broker + Execution Router | ✅ Selesai |
| 3 Entry Approval Agent | ✅ Selesai |
| 4 Position Manager Agent + Scheduler event-driven | ✅ Selesai |
| 5 WebSocket, Reconciler, Telegram 2 arah, UI `/automation`, `setup_sync`, notifier lifecycle | ✅ Selesai |
| **6 Live Execution (MEXC real)** | ⏳ **BELUM — ini pekerjaan berikutnya** |

Fase 6 sengaja **terkunci**: `execution_router.py` mengembalikan `reject_code="LIVE_EXECUTION_LOCKED"` untuk mode `LIVE` & `SEMI_AUTO_LIVE` (sekitar baris ~319–345 untuk entry, ~488–514 untuk aksi posisi). Mode yang sudah berfungsi: `OFF`, `PAPER`, `SEMI_AUTO` (paper shadow).

### Checklist Phase 6 (salinan dari plan; centang di plan saat selesai)
- [ ] Buka `LIVE_EXECUTION_LOCKED` → sambungkan `OPEN_ORDER` ke `MexcPrivateClient.submit_order()` + `order_sizing.py` (Entry + hard SL + hard TP, `auto_tp50_mode="NONE"`; proteksi ganda: mode LIVE/SEMI_AUTO_LIVE **dan** `mexc_trading_enabled == True`; risiko = `min(equity*max_risk_per_trade_pct, mexc_max_risk_usdt)`).
- [ ] Dynamic leverage auto-clamp + cek `liq_before_sl` (`eff_leverage = min(configured, contract_max, mexc_max_leverage)`, turunkan bertahap sampai likuidasi di belakang SL & margin ≤ available).
- [ ] Anti-bentrok "1 posisi = 1 pengelola": Position Manager skip order manual ber-rule statis (`auto_tp50_mode` ≠ `NONE`).
- [ ] `setup_sync.sync_setup_from_live_execution()` + notifier Telegram `venue_tag="LIVE"` (tanpa duplikasi dari `tracker.py`).
- [ ] Sambungkan aksi Position Manager ke MEXC: `HOLD` (no-op), `MOVE_SL` (`change_stop_order_price()`), `PARTIAL_CLOSE`/`CLOSE_NOW` (`close_position()`), `CANCEL_ORDER` (`cancel_order()`) + sinkron `order_executions`/`trade_setups`/`status_history`.
- [ ] `scheduler.py` memantau posisi live (`OrderExecution` `LIMIT_PENDING`/`FILLED`/`PARTIAL`, `auto_tp50_mode=="NONE"`) + toggle **Auto Entry Live** vs **Auto Position Manager Live saja**.
- [ ] Panel `/automation`: Live Wallet MEXC (Equity, Available, Position Margin, Frozen, uPnL) + tabel posisi live.
- [ ] Loop periodik `reconcile_mexc_positions()` (2–5 menit) + approval Telegram/Web untuk `SEMI_AUTO_LIVE`.
- [ ] Live AI Office (`/live`): `phase6_live_locked=False` di `GET /api/agents/live-state`, emit event `risk_broker` dengan `meta={"venue":"MEXC_LIVE"}`.
- [ ] Unit test lengkap dengan mock `MexcPrivateClient` **sebelum** dinyalakan.

### Checklist Peningkatan Tampilan (UI/CSS)

Target tiap modul: gaya modern yang konsisten, tema gelap & terang, dan pas di **laptop** (≥1280px), **tablet Lenovo Legion Tab Gen 3** (8,8", viewport CSS ±800×1280 potret / 1280×800 lanskap) dan **iPhone 15 Pro** (viewport CSS 393×852, ada notch/Dynamic Island & home indicator). Modul **Live Interaktif** dijadikan acuan gaya (token warna, tipografi, radius, komponen) untuk modul lain.

- [x] **Live Interaktif** (`/live`: `frontend/live_office.html`, `live_office.js`, `live_office_iso.js`) — selesai 2026-12-13, dicek di 1280×800, 800×1280 dan 393×852, tema gelap & terang
- [x] **Scanner** (`/`: `frontend/index.html`, `app.js`, `scanner_ui.css`) + halaman **`/flow`** (`frontend/flow.html`) — selesai 2026-12-13, dicek di 1280×800, 800×1280 dan 393×852, tema gelap & terang (backend lokal dengan SQLite sementara + data contoh)
- [x] **AI Automation** (`/automation`: `frontend/automation.html`, `automation.js`) — selesai 2026-12-13, dicek di 1280×800, 800×1280 dan 393×852, tema gelap & terang (data mock); halaman Panduan `/automation/guide` (`frontend/automation-guide.html`) ikut dirapikan: hanya memuat `ui_tokens.css`, header + navigasi modul sama, daftar isi, tabel jadi kartu bertumpuk di HP (≤760px, label kolom dari `thead` lewat `data-label`)
- [x] **Spot** (`/spot`: `frontend/spot.html`, `spot.js`) — selesai 2026-12-13, dicek di 1280×800, 800×1280 dan 393×852, tema gelap & terang (data mock)

**Acuan gaya (dari /live)** — `frontend/ui_tokens.css` (muat dengan `<body class="ui">`):
- Token `--ui-*`: warna gelap/terang (`html[data-theme="light"]`), status (`--ui-info/ok/warn/err/lock/quiet` + varian `-fg` untuk teks), radius `--ui-r-sm/md/lg`, jarak `--ui-gap/--ui-pad`, `--ui-tap` 40px untuk layar sentuh.
- Tipografi: font sistem (`--ui-font`, `--ui-mono`), tanpa unduhan font; skala tetap 10,5 / 11 / 12 / 13 / 15 / 18px; judul berbobot 650 dengan letter-spacing -0.01em; label kecil memakai `.ui-eyebrow` (uppercase 11px); angka memakai `.ui-num` (tabular).
- Komponen: `.ui-card`, `.ui-btn` (+ `-primary`, `-ghost`, `-icon`, `-sm`), `.ui-seg` (tab/segmented, juga untuk navigasi modul dengan `aria-current="page"`), `.ui-chip` (+ `is-info/ok/warn/err/lock/quiet`), `.ui-select`, `.ui-spinner`, ikon SVG garis (`<symbol>` inline, kelas `.ui-icon`).
- Aturan: tanpa emoji dekoratif di tombol/judul (🌙 hanya untuk Mode Market Sepi), tanpa latar gradien/blur kecuali header sticky, hover hanya `@media (hover:hover)`, kontrol ≥40px dan select 16px di `@media (pointer:coarse)` (iOS tidak auto-zoom), `viewport-fit=cover` + `env(safe-area-inset-*)` untuk iPhone, jam memakai titik dua (`11:21:11`).
- Breakpoint: ≤1180px (laptop kecil/tablet lanskap), ≤1024px (tablet potret: KPI 2 kolom), ≤760px (HP: header tidak sticky, navigasi modul 4 kolom penuh, kartu 1 kolom ringkas).

### Kesiapan Paper Shadow (per 2026-12-12)
Yang sudah berjalan: Scanner, AI Automation mode `PAPER` (auto) dan `SEMI_AUTO` (approval Telegram/web, eksekusi tetap paper). Status Go/No-Go: **NO-GO** — 34 trade closed (syarat 50+), PF dalam R 0.90 (syarat > 1.2). Data lama SEMI_AUTO: 15 usulan diputuskan, approval 66.7% (Entry 5/5 disetujui, aksi posisi 5/10).

Celah paper vs live yang sudah ditutup (2026-12-12, `tests/test_paper_shadow_readiness.py`, migrasi `update_database/20261212_paper_shadow_metrics.sql`):
1. **Leverage paper di-clamp agar likuidasi di belakang SL** (`order_sizing.effective_paper_leverage` = min(setting, maxLeverage kontrak, leverage aman)), dipakai `PaperBroker.open_position` dan cek margin Risk Engine. MMR/maxLeverage diambil dari `contract/detail` publik saat scan (`remember_contract_risk`, cache memori); kontrak yang belum ada di cache memakai MMR cadangan 2% (paling konservatif). Dasar: pada 50x, 35/61 posisi paper 7–11 Des akan terlikuidasi sebelum SL; dengan clamp leverage efektif median 40x, min 6x, 0 terlikuidasi. Fungsi ini juga bahan item checklist Phase 6 no. 2.
2. **SEMI_AUTO ikut mendapat tick realtime** (`config.is_paper_shadow_tick_mode`), dan WS ticker juga berlangganan simbol posisi paper aktif (bukan hanya setup aktif).
3. **Panel 🚦 Kesiapan Paper Shadow** di `/automation` + `GET /api/automation/paper/readiness` (`app/automation/shadow_metrics.py`): PF/avg R/max DD dalam R (R = PnL bersih ÷ `risk_usdt`), progres Go/No-Go, order batal sebelum terisi dipisah. **Periode paper (epoch)** di `app_settings.automation_paper_epoch` (`GET/POST /api/automation/paper/epoch`, tombol *Mulai Periode Baru*): migrasi mengisi 2026-12-12 00:00 UTC; histori lama tidak dihapus. `POST /paper/reset` tetap menghapus seluruh posisi/order paper — jangan dipakai untuk memulai periode baru.
4. **Approval rate SEMI_AUTO** (`semi_auto_approval_stats`): usulan lolos Risk Engine yang disetujui (EXECUTED/FAILED) vs ditolak manual (`risk_reject_reason` "Ditolak manual…"), per jenis keputusan.
5. **Token LLM dicatat**: kolom `ai_decision_logs.prompt_tokens` / `completion_tokens` (format OpenAI dan Anthropic, `risk_engine.extract_llm_usage`); panel menampilkan panggilan LLM dan token per trade closed. Data sebelum migrasi tidak punya token (26.4 panggilan LLM per trade closed pada 7–11 Des).
6. **Panel AI vs Statis & What-If**: hanya posisi yang benar-benar terisi, mengikuti epoch, ada kolom R; baseline What-If memakai TP awal maksimal 2R (`COUNTERFACTUAL_TP_CAP_R`).
   - **Dihapus (2026-12-12):** bagian UI *Evaluasi Performa Paper: AI-Managed vs Static TP/SL* beserta tombol sembunyikan/tampilkan dan tombol *Hitung Simulasi What-If* di `automation.html`/`automation.js`. Endpoint `/api/automation/paper/comparison` dan `/paper/counterfactual` masih ada di backend (tidak dipanggil UI).

Sudah dicek dan **bukan** masalah: ukuran kontrak minimum MEXC (0/61 ditolak pada risk $0.6–$5), fee paper (maker 0%, taker 0.02%) sama dengan `contract/detail`.

Masih berbeda dari live (diterima, belum dikerjakan): paper tidak mensimulasikan funding fee, pembulatan qty ke `volUnit`, dan tick WS hanya harga terakhir (wick di antara tick 2 detik bisa terlewat).

**Cek setelah deploy migrasi 2026-12-12** (baca saja, dipakai langkah 6 `docs/deploy-updates-routine-prompt.md`):
- `automation_config` id=1: `max_risk_per_trade_pct` = 1.00, `max_daily_loss_pct` = 5.00, `symbol_sl_cooldown_minutes` = 120 (mode/enabled tidak diubah migrasi).
- `app_settings.automation_paper_epoch` berisi `"start": "2026-12-12T00:00:00"` (atau periode yang sudah diatur dari UI).
- `ai_decision_logs` punya kolom `prompt_tokens` dan `completion_tokens`.

Go/No-Go rollout (jangan dilompati): Paper 2–4 minggu/50+ trade (PF > 1.2) → Semi-Auto Live (20–30 trade, approval > 80%) → Micro-Live (\$1–5 risk/trade) → Scale-up bertahap.

> ⚠️ Catatan: `MexcPrivateClient` di `app/scanner/mexc_private.py` — verifikasi dulu method yang benar-benar ada (`submit_order`, `change_stop_order_price`, `close_position`, `cancel_order`, dll.) sebelum mengandalkannya; sebagian di checklist adalah nama rencana. Lihat juga `tests/test_mexc_close_position.py` & `tests/test_mexc_private.py`.

---

## 3. Peta Kode

```
main.py                         # entry: server (uvicorn) / --scan-once CLI
app/
  config.py, database.py, models.py, schemas.py, seed.py
  ai/analyzer.py                # semua panggilan LLM scanner, resolve_llm_config_for_model (multi-provider)
  core/
    pipeline.py                 # orkestrasi scan (+ memo NO_TRADE & skip setup aktif sebelum LLM)
    validator.py                # hard filter F1–F6 (F6 = searah BTC HTF), R:R + TP cap, cooldown, exposure
    tracker.py                  # outcome tracker (WS+REST); SKIP setup yg dikelola PaperPosition/OrderExecution AI
    order_sizing.py             # sizing, leverage, liq_before_sl
    market_mover.py, event_radar.py, invalidation_checker.py
    telegram_notifier.py        # notifikasi 1-arah + notify_ai_position_*
    runtime_settings.py, secrets_crypto.py (Fernet), auth.py, agent_activity.py
  scanner/
    mexc_public.py, features.py
    mexc_private.py             # MexcPrivateClient (signed REST)
    mexc_ws_public.py / mexc_ws_private.py
  automation/
    config.py                   # AUTOMATION_MODES, loader automation_config
    portfolio_state.py          # snapshot equity/posisi/PnL
    risk_engine.py              # HARD guardrails + circuit breaker
    entry_agent.py              # AI: OPEN_ORDER / SKIP
    position_manager.py         # AI: HOLD / PARTIAL_CLOSE / MOVE_SL / CLOSE_NOW / CANCEL_ORDER
    execution_router.py         # routing mode + idempotency  ← TITIK UTAMA PHASE 6
    paper_broker.py             # simulasi fill/fee/slippage/PnL
    setup_sync.py               # single source of truth → trade_setups
    reconciler.py               # DB vs MEXC, orphan, hard-SL check
    scheduler.py                # loop event-driven (lifespan FastAPI)
    telegram_bot.py             # long-polling, Approve/Reject, /status /pause /resume /close_all CONFIRM
  web/dashboard.py, automation_routes.py, spot_routes.py, ws_manager.py
prompts/                        # strategi: <strategy>/strategy.json + prompt.txt; ai_automation/entry_approval.txt, position_manager.txt (lihat prompts/README.md)
frontend/                       # index/app.js, automation.*, live_office.*, spot.*, flow.html
update_database/                # migrasi SQL manual (tanggal_nama.sql); init_database.sql = skema awal
tests/                          # pytest (banyak: test_automation_phase1..5, scheduler, setup_sync, tracker, mexc_*)
scripts/                        # reset_password.py, backup_and_reset_db.py, analyze_setups.py, replay_setups.py, analyze_ai_calibration.py, analyze_automation.py
```

### Alur data ringkas
Scanner → `trade_setups` → (jika automation aktif) `entry_agent` → `risk_engine` → `execution_router` → `paper_broker` (kini) / MEXC (Phase 6) → `setup_sync` memperbarui `trade_setups` + `status_history` + Telegram. `scheduler` memicu `position_manager` (candle close, milestone PnL, invalidasi, BTC shock) → `risk_engine` → router. `reconciler` menyamakan DB dengan MEXC.

### Tabel DB penting
`trade_setups`, `status_history`, `scan_runs`, `scan_evaluations`, `strategies`, `ai_models`, `app_settings` (kredensial terenkripsi Fernet), `users`, `order_executions`, `automation_config`, `ai_decision_logs`, `risk_circuit_events`, `paper_positions`, `paper_orders`, `spot_transactions`.

---

## 4. Setup Lokal Cepat

```bash
python3 -m venv .venv && source .venv/bin/activate   # Python 3.11+
pip install -r requirements.txt
cp .env.example .env     # isi DATABASE_URL (MySQL), DB `mexc_scanner`
.venv/bin/python scripts/reset_password.py --create   # buat user login
.venv/bin/python main.py                              # http://127.0.0.1:8001
.venv/bin/python -m pytest                            # jalankan test
```
- Tabel & migrasi kolom dibuat otomatis saat start; file di `update_database/` dipakai untuk DB yang sudah ada (VPS).
- API key MEXC, LLM, Telegram **hanya di DB** via menu Settings (bukan `.env`).
- Halaman: `/` (scanner), `/automation`, `/automation/guide`, `/live`, `/spot`, `/flow`, `/docs`.

---

## 5. Aturan & Konvensi Wajib

1. **Keselamatan uang nyata**: jangan mengaktifkan live otomatis. Setiap jalur order real harus dilindungi: mode LIVE/SEMI_AUTO_LIVE + `mexc_trading_enabled` + kill switch + risk caps + idempotency key. Default harus tetap aman/terkunci.
2. **Risk Engine tidak boleh dilemahkan**; AI tidak boleh memperlebar SL (SL tighten-only); ukuran posisi Entry Agent ditentukan kode (`deterministic_entry_size_multiplier` ≤ 1.0).
3. **Satu posisi = satu pengelola** (tracker statis vs PaperPosition vs AI live) — jangan sampai double-tracking/double-notify.
4. **Single source of truth** perubahan status setup lewat `setup_sync.py`.
5. Setiap perubahan skema: update `app/models.py` + `init_database.sql` + file baru di `update_database/` (`YYYYMMDD_deskripsi.sql`).
6. Setiap fitur baru: tulis test di `tests/` (mock MEXC/LLM; tidak boleh memanggil jaringan/uang nyata), jalankan seluruh `pytest` sebelum selesai.
7. Setelah menyelesaikan item: centang di `docs/ai_automation_implementation_plan.md` dan perbarui README bagian terkait + dokumen ini.
8. Bahasa dokumentasi & UI: **Bahasa Indonesia**; identifier kode: Inggris. Zona waktu UI: WIB (`Asia/Jakarta`); reset harian risk: 00:00 UTC.
9. Jalankan backend dengan **`--workers 1`** (scheduler/WS in-process).
10. Jangan commit `.env`, API key, atau dump DB.

---

## 6. Prompt untuk AI Agent Baru

Salin salah satu prompt ini ke sesi AI baru.

### Prompt A — Onboarding & lanjut Phase 6
```
Kamu melanjutkan project "mexc-ai-setup-scanner" (FastAPI + MySQL + vanilla JS) di folder kerja saat ini.

LANGKAH 0 — pelajari dulu, JANGAN menulis kode sebelum selesai:
1. Baca docs/HANDOVER.md (utama), lalu docs/ai_automation_implementation_plan.md (terutama bagian 10 "Phase 6"), dan README.md seperlunya.
2. Baca app/automation/execution_router.py, risk_engine.py, position_manager.py, setup_sync.py, scheduler.py, reconciler.py, app/scanner/mexc_private.py, app/core/order_sizing.py, app/core/tracker.py, serta tests/test_automation_phase*.py dan tests/test_mexc_*.py.
3. Jalankan `git log --oneline -15`, `git status`, dan `.venv/bin/python -m pytest -q` untuk mengetahui baseline.
4. Ringkas pemahamanmu (arsitektur, titik lock LIVE_EXECUTION_LOCKED, method MexcPrivateClient yang benar-benar ada) dan usulkan urutan kerja kecil Phase 6. Tunggu persetujuan saya.

TUGAS: implementasikan Phase 6 (Live Execution) secara bertahap, satu sub-item checklist per iterasi, sesuai urutan di HANDOVER.md §2.

ATURAN KERAS:
- Ini menyangkut uang nyata. Default harus tetap terkunci/aman. Jangan pernah memanggil API MEXC sungguhan dalam test (mock MexcPrivateClient). Jangan menyalakan mode LIVE atau mexc_trading_enabled sendiri.
- AI tidak boleh melewati risk_engine; SL hanya boleh diperketat; patuhi aturan di HANDOVER.md §5.
- Setiap sub-item: tulis unit test, jalankan seluruh pytest sampai hijau, update checklist di plan + README + HANDOVER.md.
- Perubahan skema DB wajib disertai update_database/*.sql + models.py + init_database.sql.
- Jangan commit/push kecuali saya minta. Berikan ringkasan perubahan & risiko di akhir tiap iterasi.
```

### Prompt B — Sesi kerja umum (bugfix / fitur kecil)
```
Kamu membantu mengembangkan project "mexc-ai-setup-scanner". Sebelum mengubah apa pun, baca docs/HANDOVER.md (peta kode, aturan, status milestone) dan file kode yang relevan. Tugas saya: <TULIS TUGAS DI SINI>.
Patuhi aturan di HANDOVER.md §5 (keselamatan live, Risk Engine tak boleh dilemahkan, single source of truth via setup_sync, test wajib, update dokumentasi). Jelaskan rencana singkat dulu, lalu kerjakan, jalankan pytest, dan laporkan hasilnya.
```

### Prompt C — Review/audit keamanan sebelum Live
```
Lakukan code review read-only terhadap seluruh jalur eksekusi live di project mexc-ai-setup-scanner (baca docs/HANDOVER.md dulu). Periksa: bypass risk_engine, race condition/double order (idempotency), SL yang bisa melebar, posisi tanpa hard SL di exchange, konflik tracker vs AI manager, kebocoran secret di log, dan gap test. Keluarkan laporan temuan berprioritas (Critical/High/Medium) beserta file:baris dan usulan perbaikan — jangan ubah kode.
```

---

## 7. Hal yang Perlu Diverifikasi oleh Agent Baru
- Nama method aktual `MexcPrivateClient` vs rencana di checklist.
- Apakah `docs/ai_automation_implementation_plan.md` §3 masih menyebut `mexc_ws.py` (lama) — file aktual: `mexc_ws_public.py` & `mexc_ws_private.py`.
- Jumlah test/baseline hijau sebelum mulai (`pytest -q`).
- Optimasi scan mode routing (Des 2026, `tests/test_autopilot_scan_efficiency.py`): memo `NO_TRADE` per candle LTF (`ScanPipeline._no_trade_memo`, setting `no_trade_memo_enabled`), skip LLM bila ada setup aktif simbol+strategi sama (`ACTIVE_SETUP_STATUSES` di `validator.py`), OI delta Stage-1 dipakai ulang di Stage-3, retry scan terjadwal saat `SKIPPED`, dan `EventRadar.mark_scanned_elsewhere()` (ganti `_pending_queue.clear()`). Jangan sampai regress.
- Optimasi akurasi scanner (Des 2026, `tests/test_btc_alignment_and_tp_cap.py`): F6 BTC Alignment Gate (`btc_alignment_mode` OFF/SOFT/STRICT + `btc_alignment_neutral_min_confidence`) & TP cap (`tp_max_rr`) di `validator.py`; re-ranking Stage-1 searah BTC (`apply_btc_alignment_to_hunter` di `features.py`, `_btc_alignment_triage_context` di `pipeline.py`); `scripts/replay_setups.py` untuk replay seluruh setup di candle asli (`--source gate` bila MEXC diblokir lokal). Semua setting di `app_settings` (tanpa migrasi skema).
- Penyederhanaan mode pair (2026-12-12, `tests/test_pair_modes_and_manual_routing.py`, migrasi `update_database/20261212_pair_mode_cleanup_and_manual_routing.sql`): UI/API hanya `AI_AUTOPILOT` (+ checkbox Hybrid Event Radar `autopilot_event_radar_enabled`) dan `CUSTOM`. `TOP_N`/`AUTO`/`AI_EVENT_DRIVEN` dipetakan ke `AI_AUTOPILOT` di `runtime_settings._parse_pair_selection_mode` (`AI_EVENT_DRIVEN` juga menyalakan radar); `TOP_N` masih ada untuk CLI & test (`conftest.py` men-set `settings.pair_selection_mode="TOP_N"`). Status radar: pakai `is_event_radar_active(rt_cfg)`. `rank_pairs_with_ai` & `load_btc_context_for_ranking` dihapus. Pair Manual + `manual_ai_routing` (default true) memakai cabang autopilot di `pipeline.py` dengan pool = `selected_pairs` (maks 30, `source=MANUAL_PAIRS`; pair tak dirouting dicatat sebagai `ScanEvaluation` strategi `ROUTER`).
- Optimasi strategi router P5–P8 (2026-12-12, `tests/test_strategy_router_optimization.py`, migrasi `update_database/20261212_strategy_router_optimization.sql`): kolom baru `strategies.router_enabled` (filter `_router_strategies` di `pipeline.py` untuk katalog triage & fallback; Pair Manual tanpa routing tetap pakai semua strategi aktif). Router OFF: `MEAN_REVERSION_SCALP`, `SCALP_LIQUIDITY_SWEEP_REVERSAL`, `SWING_CONTRARIAN_SQUEEZE`, `BREAKOUT_MOMENTUM`. Validator F2: `BREAKOUT_STRATEGIES` dikecualikan dari filter DSS, diganti guard RSI exhaustion (LONG rsi14 > 82 / SHORT < 18). Prompt 4 strategi router punya blok `ATURAN SISTEM` — jika mengubah `prompts/<strategy>/prompt.txt`, sinkronkan `init_database.sql` (ada test pembanding) dan buat migrasi yang hanya menimpa prompt bawaan lama. Jangan pakai mode radar sendirian untuk entry (replay lama: `AI_EVENT_DRIVEN` 0 TP/17).
- BTC Market Mover (2026-12-12, `tests/test_market_mover.py`): `build_btc_strategy_advisor` kini hanya outlook read-only (`headline`, `conclusion`, `strategies[].fit` COCOK/SELEKTIF/JARANG/NON_ROUTER/NONAKTIF); `suggested_settings`/`patch_payload` & tombol Terapkan Sugesti dihapus. Konteks BTC untuk AI memakai `build_btc_context_summary` (fakta saja). Jangan kembalikan sugesti yang menimpa `active_strategies` — bertabrakan dengan `router_enabled`.
- BTC Intraday Reversal (2026-12-12, `tests/test_btc_reversal_thresholds.py`, migrasi `update_database/20261212_btc_reversal_gate_threshold.sql`): ambang dipisah — `btc_reversal_pct_threshold` (default 1.5) = alarm (radar Telegram, invalidation checker), `btc_reversal_gate_pct_threshold` (default 1.0) = gate validator. Dasar: README §9 *Replay Manajemen Posisi* (candle MEXC via `contract.mexc.fm`, dicek silang Gate.io). Setting hasil replay (`invalidation_check_enabled=true`, `btc_reversal_pct_threshold=1.5`, `bep_suggest_tp_pct=0`, `max_active_same_direction=12`, `sl_cooldown_minutes=120`, plus `autopilot_event_radar_enabled=true` atas keputusan user) dibawa oleh `update_database/20261212_scanner_tuning_from_replay.sql` (menimpa nilai lama). Urutan deploy migrasi 2026-12-12: `pair_mode_cleanup_and_manual_routing` → `strategy_router_optimization` → `btc_reversal_gate_threshold` → `scanner_tuning_from_replay` → `ai_critic_advisory_mode` (urutan bebas; diverifikasi pada salinan dump VPS 2026-12-12 07:01: skema, strategi, dan setting identik dengan DB lokal kecuali `mexc_base_url` dan mode/pair pilihan lokal). Pesan WARNING invalidasi memberi aksi (tutup/batalkan saat BTC reversal; biarkan SL bekerja saat harga ≥ 75% ke SL).
- AI Critic (2026-12-12, `tests/test_ai_critic_advisory.py`, migrasi `update_database/20261212_ai_critic_advisory_mode.sql`): Critic dipanggil di `run_one_ai` hanya bila pra-validasi `validate_and_guard_setup(..., runtime_cfg=rt_cfg)` (tanpa DB) lolos, dan menerima keputusan yang sudah dinormalisasi. `ai_critic_mode` ADVISORY (default: setup tetap disimpan, `ai_payload.ai_critic.mode`, badge ⚠️ + baris Telegram) / BLOCK (tolak `[AI CRITIC]`). `parse_critic_response` + retry budget token (1536→3072, maks 4096). `ai_critic_enabled` tetap OFF di lokal & VPS sampai user menyalakan.
- Keputusan & prompt AI automation (2026-12-12, `tests/test_ai_calibration.py`, tanpa migrasi): `position_size_multiplier` Entry Agent kini ditentukan kode (`deterministic_entry_size_multiplier`; 1.0 kecuali losing streak aktif), dihapus dari schema & prompt. Input Entry Agent menambah `strategy_track_record`. Prompt Entry & Position Manager dirombak (PM dipangkas ~65%); enum & schema JSON tidak berubah. Skrip `scripts/analyze_ai_calibration.py` (read-only). Perubahan perilaku LLM belum tervalidasi terhadap keputusan live — pantau win rate/avg R paper setelah perubahan ini.
- Rapikan folder prompt (2026-12-12, `tests/test_prompt_layout.py`, tanpa migrasi): strategi kini `prompts/<strategy_lower>/strategy.json` (metadata; `seed_on_startup: true` untuk 3 bawaan) + `prompt.txt` (isi prompt, byte-identik dengan versi lama). Prompt agen AI pindah ke `prompts/ai_automation/entry_approval.txt` & `position_manager.txt`. File `.bak` lama dihapus. Helper: `app/config.py` (`strategy_prompt_dir`, `iter_strategy_prompt_dirs`, `AI_AUTOMATION_PROMPTS_DIR`). Sumber runtime tetap DB; file dipakai untuk seed awal, sync, dan fallback. Lihat `prompts/README.md`.
- Call-budget Position Manager (2026-12-12, `tests/test_automation_call_budget.py`, tanpa migrasi & tanpa setting baru): di `scheduler.run_position_manager_cycle`, pemicu `CANDLE_CLOSE` dilewati untuk posisi `OPEN`/`PARTIAL` (tetap untuk `PENDING`), dan pemicu non-kritis dilewati tanpa LLM selama `position_action_cooldown_minutes` masih berjalan (pemicu di `CRITICAL_TRIGGERS` tidak pernah dilewati). Dasar: paper 4–12 Des — 489 panggilan CANDLE_CLOSE hanya menghasilkan 6 aksi; 45 panggilan PM ditolak cooldown. Belum dikerjakan: validasi SL pra-LLM; pengurangan size losing streak oleh Entry Agent (7 kasus melanggar prompt); konteks BTC di Entry Agent (duplikat F6/Gate); logging token/biaya. Hasil analisa lengkap: `README §9` dan sesi 2026-12-12.
- Optimasi AI Automation dari paper 7–11 Des (2026-12-12, `tests/test_automation_paper_optimization.py`, migrasi `update_database/20261212_automation_risk_tuning.sql`): (P1) Position Manager tidak lagi memindah SL ke BEP pada pemicu non-kritis — `PNL_MILESTONES_TP = (50, 75)` (milestone +25% dihapus), Guardrail Anti-BEP (`BEP_ZONE_MAX_LOCK_R = 0.25`, `compute_sl_lock_r`) mengubah `MOVE_SL` ≤ +0.25R menjadi HOLD kecuali pemicu kritis/`INVALIDATED`, anti-over-partial < +50% kini HOLD tanpa redirect BEP, prompt PM dibersihkan dari "kunci BEP"; `PARTIAL_CLOSE` + `move_sl_to_bep` tetap (+1.86R di replay). (P2) Prompt Entry Agent: label "B-grade" dan makro BTC yang sudah dicek F6/Gate bukan alasan SKIP. (P3) `automation_config`: risk/trade 3→1%, daily loss 20→5%, cooldown SL simbol 60→120 menit (migrasi menimpa nilai baris id=1; mode/kill switch/LIVE tidak disentuh). (P4) Pembatalan order karena BTC_SHOCK (3/4 akan TP) dan BTC_SHOCK pada posisi terbuka hanya dipantau. (P5) `scripts/analyze_automation.py` (read-only; `--start` untuk periode paper baru, `--source gate`). Dasar angka: README §9 *Analisa AI Automation*. Jangan kembalikan redirect PARTIAL→BEP atau milestone +25% tanpa replay baru.
- Kesiapan paper shadow (2026-12-12, celah no. 1–6 di §2): clamp leverage paper anti-likuidasi, tick realtime SEMI_AUTO, `shadow_metrics.py` + panel 🚦 + epoch paper, approval rate SEMI_AUTO, kolom token LLM, panel AI vs Statis/What-If dalam R (TP baseline ≤ 2R). `tests/conftest.py` kini memblokir request MEXC publik sungguhan di semua test (fixture `_block_real_mexc_public_http`): test scheduler sebelumnya diam-diam memanggil MEXC saat harga dianggap basi, sehingga lulus/gagal tergantung jaringan.
- Mode Market Sepi / Weekend (2026-12-13, `tests/test_quiet_market_mode.py`, tanpa migrasi skema — key `app_settings.quiet_market_mode_enabled`): satu checkbox di Settings › Mode Scanner & Jadwal. Preset **tidak pernah disimpan**: `resolve_runtime_settings()` memasang `apply_quiet_market_overlay` di atas nilai user setiap resolve (scan, radar, validator), sedangkan form Settings memakai `resolve_runtime_settings(db, apply_quiet_overlay=False)` — hapus centang = semua nilai kembali. Preset hanya melonggarkan (min/max terhadap nilai user): pool volume ≤ $500K & range 24h ≥ 0.5% (`get_auto_pairs(min_range_pct, quiet)` + bobot skor likuiditas/posisi range), pool ≥ 60 / picks ≥ 12, `score_hunter_candidate(quiet=True)` tanpa penalti `low_atr`/`choppy` + bonus `range_edge`, `MEAN_REVERSION_SCALP` ikut aktif & dirouting (`SWING_CONTRARIAN_SQUEEZE` dikeluarkan 2026-12-13: replay 0 TP/11) (`_router_strategies(..., rt_cfg)`), `min_atr_pct` ≤ 0.10, `min_confidence` ≤ 70, R:R minimal −0.2 (lantai 1.3) di validator, radar ≤ 0.5% / OI ≤ 0.7% / BTC ≤ 0.5%. Tetap berlaku: spread maks, fee di R:R, SL wajib, risk caps, LIVE terkunci. Setup diberi `ai_payload.scan_profile` = `QUIET`/`NORMAL` (badge 🌙 di tabel & Telegram), `scan_runs.settings_snapshot.quiet_market_mode` + `quiet_market_overrides`. Belum ada replay — evaluasi lewat `scan_profile` setelah data terkumpul. UI Settings menampilkan keterangan ungu 🌙 di tiap field yang terpengaruh (nilai efektif vs nilai user; `renderQuietOverrideHints()` di `app.js`, preset dari `ScannerSettingsOut.quiet_market_preset` = `quiet_market_preset_info()`), dihitung live saat field diketik.
- Hapus Saran SL→BEP & opsi popup "SL→BEP saja" (2026-12-13, migrasi `update_database/20261213_remove_bep_suggest_setting.sql` = DELETE key `bep_suggest_tp_pct`; tanpa perubahan skema): setting, badge/toast/banner saran, dan notif Telegram "TP50 MILESTONE" dihapus. `tp50_hit_at` tetap dicatat di **50% tetap** (`tracker.TP50_TARGET_PCT`) sebagai data netral untuk `analyze_setups`. Order manual: `OrderExecuteRequest.auto_tp50_mode` hanya `NONE`/`TP50_AND_BEP` (SL_BEP_ONLY → 422; order lama tetap dipantau). Partial TP selalu 50% menuju TP. Celah ditutup: Limit Partial gagal (submit) atau kontrak tak bisa dibagi (tracker) → otomatisasi dibatalkan, SL awal tetap (sebelumnya diam-diam SL→BEP 100% posisi). `test_tracker_mexc_sync` ×2 diperbaiki (duplikat insert `mexc_trading_enabled` di setup test).
- Interval BTC Radar (2026-12-13, `tests/test_btc_radar_poll_setting.py`, migrasi `update_database/20261213_add_btc_radar_poll_seconds.sql`): setting `btc_radar_poll_seconds` (15–300, default 60) menggantikan hardcode 60 detik di `_btc_radar_and_mover_loop` (`btc_radar_poll_interval()`), field di Settings › BTC Intraday Reversal Radar. Alert radar = sumber utama `BTC_SHOCK` Position Manager (`scheduler._get_active_btc_reversal_direction`, TTL `btc_reversal_alert_ttl_minutes`); alert hanya dibuat bila ada setup/posisi aktif berlawanan.
- Live AI Office `/live` (2026-12-13, `tests/test_live_office_state.py`): badge 🌙 Mode Market Sepi (header, KPI, judul lantai canvas, kartu Autopilot; snapshot `system.quiet_market_mode_enabled` + `quiet_market_overrides`), baris KPI, kartu agen dengan avatar/aksen/progress countdown, canvas HiDPI. Perbaikan: kill switch tidak lagi tertutup status OFF lama di Entry Gatekeeper; Risk & Broker OFF (bukan LOCKED) bila automation nonaktif; Bersihkan log tidak dibatalkan snapshot; log Demo tidak hilang dan tidak ditimpa WS selama demo; sinkron ulang setelah WS reconnect / tab aktif lagi; berhenti reconnect saat token ditolak (4401); kartu tidak dibangun ulang tiap detik (event delegation); canvas berhenti render saat tidak terlihat. Tanpa request server tambahan.
- UI `/automation` (2026-12-13, frontend saja, tanpa migrasi): memuat `ui_tokens.css` setelah `styles.css` (styles.css masih dipakai untuk popover kalender rentang tanggal). Variabel lama (`--panel`, `--border`, `--bg`, `--muted`, …) dipetakan ke `--ui-*` di `body.ui`, dan `.btn`/`.badge-pill`/input/tabel/popover di-restyle di dalam `body.ui`, jadi markup yang dirender `automation.js` ikut tema tanpa ubah logika. Header sama dengan /live (brand, navigasi modul `ui-seg`, tombol ikon Reconcile/Panduan/Refresh/Tema, baris chip status); kontrol automation memakai switch; tombol timeframe/gaya/overlay chart audit jadi `ui-seg` (kelas `.active` tetap). Emoji dekoratif di judul/tombol dihapus (juga teks tombol Kill Switch, Chart Audit, Market di JS). Warna teks hijau/merah/biru di tabel & panel kesiapan memakai `var(--ui-ok-fg/err-fg/info-fg/warn-fg)` agar terbaca di tema terang; warna seri chart & tooltip chart tidak diubah. `withButtonLoading` hanya menampilkan spinner untuk tombol ikon (`.ui-btn-icon`). Ganti tema me-render ulang chart audit yang sedang terbuka. Semua ID elemen tetap.
- UI `/spot` (2026-12-13, frontend saja, tanpa migrasi): pola sama dengan `/automation` — `ui_tokens.css` dimuat setelah `styles.css` (masih dipakai untuk `.pagination-bar`), variabel lama termasuk `--green/--red/--amber/--purple` dipetakan ke `--ui-*`. Header sama dengan /live (navigasi modul, tombol CSV/Refresh/Tema/Catat Transaksi; label tombol disembunyikan bertahap ≤1180/≤900px). Timeframe & Candle/Line jadi segmented control, meta chart jadi kotak grid, modal transaksi jadi bottom sheet di HP. Warna chart di `getChartThemeOptions()` mengikuti `--ui-surface`. Semua ID tetap. Tombol Hapus di Riwayat transaksi memakai popup konfirmasi sendiri (`#spot-del-modal`, berisi detail transaksi; Batal/Esc/klik luar menutup) menggantikan `confirm()` bawaan browser.
- UI Scanner `/` (2026-12-13, frontend saja): `styles.css` tetap jadi dasar tata letak; lapisan baru `frontend/scanner_ui.css` (dimuat setelah `ui_tokens.css`) memetakan variabel lama ke `--ui-*` dan menyeragamkan kartu/tombol/tab status/input/tabel/modal/menu. Header diganti gaya /live: baris 1 = brand + navigasi modul + Run/Stop Scan + Tema + Menu; baris 2 = tab tampilan (Scanner/Dashboard/Riwayat Scan/Settings, `#topbar-nav`) + pil status sistem. Header kini `#app-topbar` (bukan `.topbar`); `updateTopbarOverflow()` tidak lagi memindah tab ke dropdown "Lainnya" (markupnya tetap ada, tersembunyi). Di HP header tidak sticky dan tanpa `backdrop-filter` (filter itu mengurung panel Menu `position:fixed`); panel Menu jadi bottom sheet. Kartu Bursa Dunia ditumpuk di ≤760px. Semua ID tetap. Semua popup `.modal-backdrop` diberi `z-index: 200` (header 60, menu 80) supaya bagian atas popup besar seperti Konfirmasi Run Scan & Detail Evaluasi tidak tertutup header; toast 300.
- Tema: satu pilihan untuk semua halaman (`/`, `/automation`, `/automation/guide`, `/spot`, `/live`, `/flow`) lewat localStorage `mexc_dash_theme`, **bawaan gelap**. Kunci lama Scanner `mexc_theme` tidak dibaca lagi. Layar login Scanner juga punya tombol gelap/terang (`#btn-auth-theme`) yang menyimpan ke pilihan yang sama; `renderThemeToggleButton()` memperbarui tombol header & login sekaligus. Warna chart di `getChartThemePalette()` disamakan dengan token.
- **Penjaga halaman (tamu → login):** semua halaman selain `/` (`/automation`, `/automation/guide`, `/spot`, `/live`, `/flow`, `/docs`, `/redoc`, `/openapi.json`, serta file `.html` mentah di `/static/`) diarahkan server (303) ke `/?next=<halaman>` bila belum login. Middleware `require_page_session` di `dashboard.py` membaca cookie HttpOnly `mexc_page_session` (token JWT yang sama, dipasang oleh `POST /api/auth/login`, dihapus oleh `POST /api/auth/logout` yang kini publik). API `/api/*` tetap HANYA menerima header Bearer (cookie diabaikan → tidak membuka CSRF). Login lama (token di localStorage tanpa cookie) disinkronkan lewat `POST /api/auth/session` saat Scanner dibuka, lalu kembali ke `next`. `next` hanya diterima dari daftar `LOGIN_NEXT_ALLOWED` di `app.js`. Sesi habis (401) di `/automation`, `/spot`, `/live`, `/flow`, panduan → langsung ke login lalu kembali. Test: `tests/test_auth.py`.
- **Suara notifikasi (Scanner):** dulu kunci audio browser hanya dicoba dibuka sekali di `pointerdown` pertama; di layar sentuh `pointerdown` tidak dihitung sebagai interaksi, jadi di tablet/HP suara tetap terkunci (gejala: lokal di laptop bunyi, prod di perangkat lain tidak). Sekarang `initSoundUnlock()` membuka kunci di setiap `pointerup`/`touchend`/`click`/`keydown` sampai `AudioContext` berjalan (plus suara kosong untuk iOS), memasang ulang saat browser menguncinya lagi / tab kembali aktif, dan menampilkan tombol kuning `#btn-sound-unlock` ("Ketuk untuk suara") selama suara ON tapi masih terkunci. Catatan: di iPhone tombol senyap tetap membisukan suara web.
- **/live Kantor 3D (Three.js) — rencana bertahap, Langkah 1 selesai (2026-12-13):** tab ketiga **Kantor 3D** (`data-view="office3d"`, `mexc_live_view`) di samping Pipeline & Kantor isometrik. Modul ES `frontend/live_office_3d.js` dimuat lazy (`ensure3DLoaded()` → `import()` → `mount(host, deps)`), Three.js disimpan di proyek: `frontend/vendor/three/three-0.187.0.bundle.min.js` (≈773 KB, ≈196 KB gzip; MIT; cara build di README folder itu). Isi: lantai/dinding/jendela (langit gradasi ikut jam WIB), karpet + label 5 zona, 9 meja (rapat bundar, loket, kotak surat Telegram), avatar sederhana dari kode (kapsul + kepala + rambut + lengan), papan nama HTML (CSS2D) berisi nama/status/countdown, strip & cahaya lantai berwarna status (transisi halus), pose: bernapas, mengetik (WORKING), tangan naik (SUCCESS/ALERT), OFF = kursi kosong. Kamera OrbitControls (seret putar, klik kanan geser, zoom hanya setelah kanvas diklik agar scroll halaman tidak tertahan), tombol Putar otomatis & Reset kamera, klik meja = filter log. Hemat daya: render hanya saat tab & kanvas terlihat, ~30 FPS tenang / 60 FPS saat kamera bergerak, pixel ratio ≤1,5 (≤1 di layar sentuh), ±100 draw call/frame. Tidak ada beban/request server tambahan. **Langkah 2 selesai:** `handoff(from,to,label,state,symbol)` = agen asal berdiri dari kursi, berjalan (kaki & lengan berayun, badan naik-turun) lewat lorong samping meja (`DESKS[].lane`) → lorong tengah `CORRIDOR_Z` → samping meja tujuan, membawa map berwarna status + label pair (tanpa `_USDT`), menyerahkan map ke atas meja (meja berkedip, map memudar), lalu pulang dan duduk lagi. Jika agen sedang keluar / OFF → kurir junior (baju abu-abu + ID card) muncul di meja asal dan menghilang di tujuan. BTC Radar dengan label BTC_SHOCK/REVERSAL berlari 2× cepat. Maks 8 kurir (`MAX_COURIERS`); reduced motion / tab lain → hanya kedipan. **Langkah 3 selesai:** dinding belakang = TV BTC (zona Radar; grafik hijau NORMAL / merah turun BTC SHOCK / RADAR OFF), jendela (zona Riset), jam dinding analog WIB + ikon fase, video wall 3 layar (PM Routine, jumlah posisi terbuka + pending order, PM Critical); layar canvas digambar ulang ≤1×/detik di `readConditions()`. `updateAmbience()` tiap frame (transisi halus): malam/senja = matahari meredup & kolam cahaya hangat di lantai tiap zona; Mode Market Sepi = ruangan redup keunguan + banner; ALERT agen mana pun = 2 sirine berputar (sorot merah) + lampu merah berdenyut + banner; kill switch = merah lebih kuat, banner berkedip, semua agen membeku & serah terima hanya kedipan; Risk & Broker LOCKED = gembok ungu di loket; `pending_approvals_count` > 0 = tumpukan map kuning (maks 6) + badge jumlah. **Langkah 4 selesai:** tombol **Kualitas: Tinggi/Hemat** (`localStorage mexc_live3d_quality`; bawaan Tinggi di laptop, Hemat di layar sentuh). Tinggi = bayangan lembut, pixel ratio ≤1,5, 60 FPS saat bergerak / 30 tenang; Hemat = tanpa bayangan, pixel ratio 1, 30 / 15 FPS. Turun otomatis ke Hemat (dengan catatan di bawah kanvas) bila FPS < 24 selama 4 detik saat ada gerakan; sampel diabaikan bila jeda frame > 250 ms atau jendela tidak fokus (browser yang menahan animasi, bukan GPU berat). `live3d.getStats()` di konsol → fps, waktu CPU render/frame, draw call, segitiga, ukuran kanvas. Ukuran di browser preview: CPU ±1,5–3,5 ms/frame, ±190–280 draw call, ±28–47 rb segitiga (FPS tidak bisa diukur di pane preview karena dibatasi saat tidak fokus — cek `getStats()` di laptop sendiri). **Revisi realistis (2026-12-13):** kantor 3D selalu bergaya terang (tidak ikut tema halaman; hanya jam WIB & kondisi sistem); lantai parket kayu + karpet tile per zona, ubin di pantry, karpet lounge; 4 dinding (cat bertekstur, plint, jendela kota di 4 sisi, pintu kaca + papan "MEXC AI OFFICE") — dinding di sisi kamera turun otomatis (cutaway) saat diputar; ruangan diperluas: pantry (mesin kopi, dispenser air, kulkas, meja bulat), lounge (sofa, meja kopi, lampu berdiri), resepsionis (meja tamu, kursi tamu, bangku tunggu), arsip (lemari berkas, meja berkas bertumpuk map); jam dinding dipindah ke pantry; tiap meja punya keyboard + mouse (meja monitor/dual monitor) atau laptop, mug kopi, kertas, laci; avatar punya kaki (paha/betis/sepatu, pose duduk & jalan); IDLE: sesekali menyeruput kopi di meja, dan sesekali (maks 2 agen bersamaan) jalan ke pantry ngopi/ambil minum atau — pengguna laptop — kerja di sofa dengan laptop di pangkuan; langsung kembali ke meja bila status berubah / kill switch. Label agen menampilkan aktivitasnya. Latar luar gedung gelap (#0b1220). Label agen anti-tabrakan (`layoutTags()`): urutan prioritas dipilih/hover → ALERT → WARNING → WORKING/SUCCESS → IDLE → OFF; tiap label dicoba lengkap → ringkas (nama saja) → diangkat dengan garis penunjuk → titik warna saja; hover meja menampilkan detail lengkap. Tombol **layar penuh** (ikon pojok kanan atas / tombol F, Esc keluar): Fullscreen API; bila tidak didukung atau tidak selesai dalam 800 ms (iPhone Safari, browser tertanam) kanvas dibentangkan menutupi jendela lewat CSS `.is-pseudo-fs`; otomatis keluar saat pindah tampilan. Uji konsol: `live3d.debugTrip(id,'coffee'|'water'|'sofa')`, `live3d.debugCamera([x,y,z],[tx,ty,tz])`, `live3d.debugTimeScale(k)`. Keputusan user 2026-12-13: tampilan Kantor isometrik **disimpan dulu** (cadangan untuk browser tanpa WebGL) sampai Kantor 3D dicoba beberapa hari di laptop; jangan dihapus tanpa persetujuan.
- UI `/flow`: ditulis ulang hanya dengan `ui_tokens.css` (tidak lagi memuat `styles.css`); isi teks & data runtime tidak berubah, gaya inline diganti kelas.
- Tema tersimpan dipasang lewat skrip kecil di `<head>` `spot.html`, `automation.html`, `automation-guide.html` (sebelum render) agar tema terang tidak berkedip gelap saat halaman dimuat; `/live` belum memakainya.
- Baseline test per 2026-12-13 (setelah UI /automation): 331 lulus, 2 gagal pre-existing yang sama.
- Baseline test per 2026-12-13 (setelah /live): 330 lulus, 2 gagal pre-existing yang sama.
- /live dua tampilan (2026-12-13, rencana bertahap): Tahap 0–1 selesai — tombol **Pipeline | Kantor** (`localStorage mexc_live_view`, default Pipeline), countdown format jam digital `0:40`/`12:20`. Mode **Flow Pipeline** (`renderPipeline`/`drawPipeWires`/`pipeSpawnPacket` di `live_office.js`): node DOM + cincin countdown SVG, kabel dihitung ulang hanya saat layout/status berubah, titik handoff `animateMotion` hanya saat event WS; 0 frame saat tenang; ≤760px tanpa kabel (node berkedip saat menerima handoff). Tahap 2 selesai: mode **Kantor** = `frontend/live_office_iso.js` (dimuat lazy via `ensureIsoLoaded()`, API `window.LiveIso.render/hitTest/handoff/hasMotion`; canvas pixel lama dihapus). Kantor isometrik 1100×680 logis (lantai 760×420; baris depan di y≈336 agar tidak tertutup papan nama baris belakang): 5 area (Radar, Riset, Monitoring, Rapat & Eksekusi, Pojok Pos) dengan karpet & label lantai, TV BTC (merah saat alert), papan tulis, video wall PM, 9 agen di meja (kursi kosong saat OFF), lampu status meja (berkedip WARNING/ALERT), gelembung tugas, papan nama + countdown, sorotan lantai dipilih/bekerja, titik handoff melengkung. Latar statis di-cache ke canvas offscreen (~0,8 ms/frame), ~6 FPS tenang / ~12 FPS saat handoff, berhenti saat tidak terlihat. Tahap 3 selesai (aktivitas sesuai status, di `poseFor()`): WORKING mengetik, SUCCESS sorak (tangan naik + bintang), WARNING berpikir (tangan di dagu), ALERT kaget + sirine berputar di dinding + lantai berdenyut merah, IDLE bergiliran minum kopi / meregangkan badan / santai; kill switch → ruangan merah, semua agen diam, banner di kiri atas; Risk & Broker LOCKED (LIVE) → pagar + gembok; `pending_approvals_count` > 0 → tumpukan map + badge di loket; Telegram OFF → kurir baca koran + kotak surat "TUTUP" (ON → bendera merah naik). FPS naik ke ~12 hanya saat ada WORKING/ALERT/SUCCESS/handoff. Tahap 4 selesai: handoff = orang berjalan (`handoff(from,to,label,state,symbol)`), lewat lorong `CORRIDOR_Y` dari kursi → depan meja tujuan (meja baris belakang keluar lewat celah kanan meja `SIDE_LANE`, jadi tidak menembus meja), membawa map berwarna status berlabel pair (tanpa `_USDT`), menyerahkan map (meja tujuan berkedip), lalu pulang; kursinya kosong selama ia keluar. Jika agen itu sedang keluar, kurir junior (baju abu-abu, ID card) yang mengantar lalu hilang di tujuan. BTC Radar dengan label BTC_SHOCK/REVERSAL berlari (2× cepat, tanda "!" + garis kecepatan) ke PM Critical. Maks 8 kurir sekaligus; urutan gambar kurir & meja berdasarkan kedalaman x+y. Tahap 5 selesai (rencana visualisasi /live tuntas): jendela mengikuti jam WIB lewat `skyPhase()` (fajar 05:00, siang 07:00, senja 17:00, malam 18:30; langit/matahari/bulan/lampu kota) dan malam/senja menyalakan kolam cahaya lampu di lantai tiap area (latar di-cache per tema+dpr+fase, jadi hanya digambar ulang saat fase berganti); jam dinding analog + ikon ☀️/🌅/🌙 + teks WIB di dinding belakang; Mode Market Sepi meredupkan ruangan (tint ungu, label tetap terang); header /live di HP ringkas (pill & tombol satu baris yang bisa digeser, tidak sticky ≤520px). Tema gelap/terang tetap pilihan pengguna, terpisah dari siang/malam.
- Baseline test per 2026-12-13 (setelah hapus Saran SL→BEP): 324 lulus, 2 gagal pre-existing (`test_automation_setup_sync::test_semi_auto_paper_full_approve_reject_and_semi_auto_live_locked`, `test_scan_optimizations::keeps_good_setups`).
- Baseline test per 2026-12-13 (setelah Mode Market Sepi + info per field): 321 lulus, 4 gagal pre-existing yang sama.
- Baseline test per 2026-12-12 (setelah kesiapan paper shadow): 310 lulus, 4 gagal pre-existing yang sama (lihat di bawah).
- Baseline test per 2026-12-12 (setelah call-budget PM): 274 lulus, 4 gagal pre-existing (`test_automation_setup_sync::test_semi_auto_paper_full_approve_reject_and_semi_auto_live_locked`, `test_scan_optimizations::keeps_good_setups`, `test_tracker_mexc_sync` ×2). Sebelumnya (setelah AI Critic): 268 lulus, 6 gagal pre-existing (`test_automation_setup_sync`, `test_scan_optimizations::keeps_good_setups`, `test_tracker_mexc_sync` ×2, `test_automation_scheduler` ×2 flaky) — sama persis di kode bersih; `test_pipeline::ai_critic` sudah diperbaiki (gate BTC dimatikan di test karena candle sampel memicu BTC Intraday Gate).
- Commit-commit terakhir berfokus pada: guardrail anti-panik Position Manager, losing-streak size reduction, ketahanan parsing JSON LLM (truncated/empty), dan UI Live Office — jangan sampai regress.
