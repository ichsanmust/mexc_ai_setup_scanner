# Rencana Implementasi: Full-Auto AI Trading System

Dokumen ini berisi rancangan arsitektur, kebutuhan sistem, desain modul, skema database, dan tahapan implementasi (*roadmap*) untuk mengembangkan `mexc-ai-setup-scanner` dari **Scanner & AI Helper (Human-in-the-Loop)** menjadi **Autonomous AI Trading System** yang aman, terukur, dan teraudit.

---

## 1. Visi & Prinsip Inti

### Pergeseran Cara Kerja
* **Saat Ini (Semi-Auto / AI Helper):** Scanner mencari peluang → AI membuat analisa (Entry, SL, TP) → Manusia memutuskan ambil order atau skip → Sebagian eksekusi otomatis (TP 50%, SL to BE) → Manusia tetap memutuskan hold sampai TP full, partial close, atau cut loss dini.
* **Target (Full-Auto AI):** Seluruh siklus dari *market scanning*, *entry approval*, *active position management* (hold / partial / trailing SL / early TP / early CL), hingga *risk shutdown* berjalan otomatis — dengan **kontrol penuh di tangan manusia melalui Kill Switch, konfigurasi batas risiko, dan mode operasi**.

### Prinsip Emas: *Hybrid Deterministic + AI Agent*
LLM bersifat *probabilistic* (unggul dalam membaca konteks, struktur, dan konfluensi, namun berisiko tidak konsisten jika tanpa batas). Oleh karena itu, tanggung jawab harus dipisahkan secara tegas:

| Lapisan | Sifat | Tanggung Jawab |
| :--- | :--- | :--- |
| **AI Agent (LLM)** | *Probabilistic* | Menilai kualitas setup terhadap konteks market (BTC/regime) & portfolio aktif, serta memutuskan manajemen posisi (`HOLD`, `PARTIAL_CLOSE`, `MOVE_SL`, `CLOSE_NOW`). |
| **Hard Risk Engine & Executor** | *Deterministic (Hardcoded)* | Menghitung sizing & leverage, memvalidasi batas rugi harian, membatasi jumlah posisi & eksposur searah, mencegah double-order, dan mengeksekusi order ke MEXC. **AI tidak pernah bisa melewati aturan ini.** |

---

## 2. Arsitektur Sistem (5 Layer)

Sistem berjalan dalam **2 loop independen** (*Entry Loop* dan *Position Management Loop*) yang keduanya bermuara pada *Hard Risk Engine* dan *Execution Engine*:

```mermaid
flowchart TD
    subgraph L1["Layer 1: Perception & State"]
        WS["MEXC WebSocket (Harga, Posisi, Fill)"]
        REST["MEXC REST Scanner & Market Context (BTC/Funding)"]
        STATE["Portfolio State (Equity, Margin, Open Positions, Daily PnL)"]
    end

    subgraph L2["Layer 2: Pre-Filter (Deterministic)"]
        FILTER["Scanner & Feature Scoring (Top 3-5 Kandidat)"]
        INV["Invalidation & Milestone Trigger"]
    end

    subgraph L3["Layer 3: AI Decision Engine"]
        ENTRY_AI["Entry Approval Agent (OPEN_ORDER / SKIP)"]
        POS_AI["Position Manager Agent (HOLD / PARTIAL / MOVE_SL / CLOSE_NOW)"]
    end

    subgraph L4["Layer 4: Hard Risk Engine (Circuit Breaker)"]
        RISK["Daily Drawdown, Max Pos, Exposure, Cooldown, Spread Check"]
    end

    subgraph L5["Layer 5: Execution, Audit & Control"]
        EXEC["Execution Engine (Paper / Semi-Auto / Live) + Idempotency"]
        RECON["Reconciliation Sync dengan MEXC"]
        LOG["Decision Audit Log (MySQL) & Telegram Control"]
    end

    REST --> FILTER --> ENTRY_AI
    STATE --> ENTRY_AI
    WS --> INV --> POS_AI
    STATE --> POS_AI

    ENTRY_AI --> RISK
    POS_AI --> RISK
    RISK -->|"Lolos Guardrail"| EXEC
    RISK -->|"Ditolak"| LOG
    EXEC --> RECON
    EXEC --> LOG
```

---

## 3. Gap Analysis (Repo Saat Ini vs Kebutuhan Full-Auto)

| Komponen | Sudah Ada di Repo (Kondisi Terbaru) | Perlu Ditambahkan / Di-upgrade |
| :--- | :--- | :--- |
| **Market Data & WebSocket** | `app/scanner/mexc_public.py`, `app/scanner/features.py`, `app/scanner/mexc_ws_public.py` (kline & ticker), `app/scanner/mexc_ws_private.py` (order, position, stop order, asset/equity), `app/core/market_mover.py` (BTC multi-TF + 24/7 BTC Intraday Reversal Radar), `app/core/event_radar.py` (`AI_EVENT_DRIVEN`) | **`portfolio_state.py`** sebagai snapshot terpadu (equity, margin, posisi aktif + arah, **Daily Realized + Unrealized PnL**, dan streak win/loss terbaru) untuk Risk Engine & AI Agents. |
| **AI Brain & Model Routing** | `app/ai/analyzer.py` (`AI_AUTOPILOT` triage, `analyze_market_snapshot`, `critique_trade_setup`, `resolve_llm_config_for_model` lintas provider `commandcode` / `openrouter` / `custom`), `app/core/invalidation_checker.py`, folder `prompts/` | **Entry Approval Agent** (portfolio-aware) & **Position Manager Agent** (keputusan aktif selama posisi berjalan) dengan strict JSON/Enum output dan override model opsional per peran (bisa 1 AI, beda model, atau beda provider). |
| **Risk Management** | `app/core/validator.py` (`sl_cooldown_minutes`, `max_active_same_direction`, `btc_reversal_guard`, `sl_sr_buffer_atr`), `app/core/order_sizing.py`, limit `mexc_max_risk_usdt` / `mexc_max_margin_usdt` / `mexc_max_leverage` | **Global Risk Engine & Circuit Breaker** (`risk_engine.py`): daily loss limit, max concurrent positions, losing-streak cooldown, spread/slippage guard, SL tightening-only rule, dan global kill switch. |
| **Execution & Tracking** | `app/scanner/mexc_private.py`, `app/core/tracker.py` (sync live PnL/margin/vol MEXC + Auto TP50 / SL→BEP statis), `OrderExecution` dengan `external_oid` | **Execution Router** (mode `OFF`, `PAPER`, `SEMI_AUTO`, `LIVE`), **Paper Broker** (`paper_broker.py`), **Idempotency Key** per aksi AI, dan **Reconciliation Job** (deteksi posisi orphan & jaminan *exchange-side hard SL*). |
| **Database** | MySQL via `SQLAlchemy` + `pymysql` (`app/models.py`, `init_database.sql`, `update_database/`) | Tabel baru untuk `automation_config`, `ai_decision_logs`, `risk_circuit_events`, serta `paper_positions` & `paper_orders`. |
| **UI & Remote Control** | `app/web/dashboard.py`, `frontend/`, WebSocket `/ws/events`, dan **Telegram 1-arah** (`app/core/telegram_notifier.py`: setup baru, entry hit, TP50/BEP, TP/SL close, BTC reversal) | Panel Automation Control di UI (mode switch, kill switch, risk meter harian, audit feed AI, Paper vs Live) + **Telegram Bot 2-arah** (`/status`, `/pause`, `/resume`, `/close_all`, inline `[Approve]`/`[Reject]`). |

---

## 4. Struktur Modul Baru yang Diusulkan

Untuk menjaga kode tetap bersih dan terpisah dari fitur scanner eksisting, modul automasi bisa dikelompokkan dalam package baru `app/automation/`:

```text
app/
├── automation/
│   ├── __init__.py
│   ├── config.py                # Schema & loader setting automasi (mode, limits, cooldown)
│   ├── portfolio_state.py       # Snapshot real-time: equity, margin, open positions, daily PnL
│   ├── risk_engine.py           # Hard guardrails & Circuit Breaker (deterministic)
│   ├── entry_agent.py           # AI Entry Approval Agent (portfolio & BTC-aware)
│   ├── position_manager.py      # AI Position Manager Agent (hold/partial/move SL/close)
│   ├── execution_router.py      # Router eksekusi: PAPER vs APPROVAL vs LIVE + idempotency
│   ├── paper_broker.py          # Simulasi eksekusi order, fee, slippage, & PnL virtual
│   ├── setup_sync.py            # Single Source of Truth sync: Automation/Paper/Live -> trade_setups
│   ├── reconciler.py            # Sinkronisasi state lokal DB vs posisi & order aktual di MEXC
│   ├── scheduler.py             # Loop runner terpisah (Entry Loop, Position Loop, Reconcile Loop)
│   └── telegram_bot.py          # Notifikasi aksi AI, approval buttons, & kill switch commands
├── scanner/
│   ├── mexc_ws_public.py        # (Sudah Ada) WebSocket publik MEXC Futures (kline & ticker)
│   └── mexc_ws_private.py       # (Sudah Ada) WebSocket privat MEXC Futures (order, position, asset)
prompts/
├── ai_automation/
│   ├── entry_approval.txt               # System prompt untuk Entry Agent
│   └── position_manager.txt             # System prompt untuk Position Manager Agent
└── <strategy>/                          # satu folder per strategi (lihat prompts/README.md)
```

---

## 5. Desain AI Decision Engine

### A. Entry Approval Agent (`entry_agent.py`)
Berjalan setelah setup lolos scanner & `validator.py`. Menggantikan keputusan manusia saat melihat hasil scan: *"Ambil order ini atau skip?"*

* **Input Context yang Wajib Dikirim ke AI:**
  1. Detail setup kandidat (symbol, direction, entry, SL, TP1/TP2, R:R, skor teknikal, struktur timeframe).
  2. **Konteks Market Makro**: trend BTC 15m/1h/4h, volatilitas, funding rate.
  3. **Konteks Portfolio Aktif**: jumlah posisi terbuka, daftar pair & arahnya (misal: sudah ada 2 LONG altcoin), sisa slot risiko harian.
  4. **Ringkasan Performa Terkini** (opsional): hasil 5–10 trade terakhir untuk mencegah overtrading saat market choppy.
* **Strict JSON Output Schema:**
  ```json
  {
    "decision": "OPEN_ORDER | SKIP",
    "confidence": 0.0,
    "position_size_multiplier": 1.0,
    "reasoning": "Alasan ringkas dan spesifik",
    "key_risks": ["BTC dekat resistance 4h", "Funding tinggi"]
  }
  ```
  *(Catatan: `position_size_multiplier` dibatasi keras oleh kode, misal rentang `0.5` – `1.0`, tidak boleh lebih dari 1.0).*

### B. Position Manager Agent (`position_manager.py`)
Menggantikan keputusan manusia saat posisi sedang berjalan: *"Tahan sampai TP full, ambil partial, geser SL, atau cut loss dini?"*

* **Kapan Dipicu (Event-Driven, Bukan Setiap Detik):**
  1. Setiap penutupan candle timeframe eksekusi (misal 15m atau 1h).
  2. Saat PnL menyentuh milestone tertentu (+50% / +75% ke TP, atau -75% dari jarak SL). Milestone +25% dihapus 2026-12-12 (paper: hampir semua HOLD atau SL→BEP; BEP menurunkan hasil — lihat README §9).
  3. Saat `invalidation_checker.py` mendeteksi potensi patah struktur / sinyal bahaya.
  4. Saat terjadi pergerakan drastis BTC dalam waktu singkat (misal ±1.5% dalam 15 menit).
* **Aksi yang Diizinkan (Strict Enum / Tool Calling):**
  * `HOLD` — biarkan posisi berjalan sesuai plan awal.
  * `PARTIAL_CLOSE` — tutup sebagian posisi (misal `25%` atau `50%`) + opsi geser SL ke BE.
  * `MOVE_SL` — pindahkan SL ke harga baru (kode wajib memvalidasi bahwa SL **hanya boleh diperketat / trailing**, tidak boleh diperlebar menjauhi entry).
  * `CLOSE_NOW` — tutup penuh posisi sekarang (TP dini atau Cut Loss dini).
* **Proteksi Anti-Panik (*Anti-Overmanagement*):**
  * **Minimum Hold Time**: AI tidak boleh melakukan `CLOSE_NOW` dalam X menit pertama (misal 15 menit) kecuali ada invalidasi struktural berat.
  * **Action Cooldown**: Setelah AI memodifikasi posisi (misal `MOVE_SL`), ada jeda minimal sebelum boleh mengubah posisi yang sama lagi.

### C. Strategi Model Tiering & Fleksibilitas Multi-Provider
Semua agen automasi memakai infrastruktur LLM yang sudah ada (`ai_models` + `app_settings` melalui `resolve_llm_config_for_model(db, model_id)`), sehingga mendukung penuh **CommandCode**, **OpenRouter**, dan **Custom**:
* **1 AI untuk Semua (Default):** Jika override model per agen dikosongkan (`null` / `""`), seluruh peran otomatis memakai **Active Model** yang sedang aktif.
* **Beda Model / Beda Provider per Peran (Opsional):** User dapat memilih `model_id` tertentu dari tabel `ai_models` (termasuk lintas provider selama API key provider terkait sudah tersimpan):
  * `entry_agent_model_id` — model untuk **Entry Approval Agent** (disarankan model penalaran kuat).
  * `position_manager_model_id` — model untuk **Position Manager Agent** saat keputusan kritikal (early TP / cut loss).
  * `position_manager_routine_model_id` — model cepat & ekonomis untuk pengecekan rutin candle close / milestone.
  * *(Triage scanner sudah memiliki override terpisah: `autopilot_triage_model_id`.)*

---

## 6. Desain Hard Risk Engine & Circuit Breaker (`risk_engine.py`)

Semua aturan di bawah ini bersifat **deterministic (hardcoded)** dan berjalan **sebelum** order apa pun dikirim ke MEXC:

1. **Global Kill Switch**: flag boolean di DB & memory. Jika `OFF`, seluruh aksi *open order* langsung diblokir (aksi *close/reduce-only* tetap diizinkan).
2. **Max Daily Loss Limit**: misal `-3%` dari equity awal hari (realized + unrealized). Jika tersentuh → otomatis trigger circuit breaker, pause auto-entry sampai reset harian (00:00 UTC).
3. **Max Concurrent Open Positions**: misal maksimal `3` posisi aktif bersamaan.
4. **Directional Exposure Cap**: misal maksimal `2` posisi dengan arah yang sama (mencegah semua altcoin kena SL bersamaan saat BTC dump).
5. **Max Risk per Trade**: validasi ulang dari `order_sizing.py` agar nominal risiko tidak melebihi batas (misal `1%` equity).
6. **Losing Streak Cooldown**: jika terkena `3x SL berturut-turut` → auto-pause entry selama X jam (misal 4–6 jam).
7. **Symbol Cooldown**: pair yang baru saja kena SL tidak boleh di-entry ulang dalam X jam (mencegah *revenge trading*).
8. **Spread & Slippage Guard**: tolak eksekusi jika spread bid-ask melebihi ambang batas (misal `> 0.15%`).
9. **SL Tightening Only Rule**: pada aksi `MOVE_SL`, pastikan SL baru selalu lebih baik (lebih dekat ke profit/entry) dibanding SL lama. **AI dilarang memperlebar SL.**

---

## 7. Rancangan Skema Database Baru (MySQL)

Tambahan tabel yang perlu disiapkan di `app/models.py` dan `init_database.sql`:

1. **`automation_config`**
   * `id`, `enabled` (bool), `mode` (`OFF` | `PAPER` | `SEMI_AUTO` | `LIVE`), `kill_switch_active` (bool), `kill_switch_reason`, `max_open_positions`, `max_same_direction`, `max_daily_loss_pct`, `max_risk_per_trade_pct`, `max_spread_pct`, `losing_streak_limit`, `cooldown_minutes`, `symbol_sl_cooldown_minutes`, `min_entry_confidence`, `min_hold_minutes`, `position_action_cooldown_minutes`, `entry_agent_model_id` *(opsional)*, `position_manager_model_id` *(opsional)*, `position_manager_routine_model_id` *(opsional)*, `updated_at`.
2. **`ai_decision_logs`** *(Audit Trail Wajib)*
   * `id`, `decision_type` (`ENTRY` | `POSITION_MGMT`), `symbol`, `setup_id`, `position_id`, `model_used`, `input_snapshot_json`, `ai_action`, `confidence`, `reasoning`, `risk_check_passed` (bool), `risk_reject_reason`, `execution_status` (`EXECUTED` | `REJECTED` | `SKIPPED` | `FAILED`), `created_at`.
3. **`risk_circuit_events`**
   * `id`, `event_type` (`DAILY_LOSS_HIT` | `LOSING_STREAK` | `MANUAL_KILL` | `API_ERROR_SPIKE`), `trigger_value`, `paused_until`, `resolved_at`, `notes`, `created_at`.
4. **`paper_positions` & `paper_orders`**
   * Struktur paralel dengan posisi real untuk menyimpan simulasi entry, partial close, SL/TP hit, estimasi fee taker/maker, slippage, dan equity curve virtual saat `mode = PAPER`.

---

## 8. Execution Reliability, WebSocket & Reconciliation

* **Idempotency Key**: setiap niat order diberi key unik (misal `hash(setup_id + action + timestamp_bucket)`) agar retry atau race condition tidak pernah memicu double order di MEXC.
* **WebSocket (`app/scanner/mexc_ws.py`)**:
  * Subscribe ticker/mark-price untuk posisi aktif (trigger SL/TP virtual di Paper Mode & milestone check di Live Mode).
  * Subscribe private stream (position update & order fill) dengan auto-reconnect + exponential backoff.
* **Reconciliation Job (`reconciler.py`)**:
  * Berjalan setiap 1–2 menit untuk mencocokkan posisi di DB lokal dengan posisi aktual di MEXC (`mexc_private.py`).
  * Jika ada posisi yang tertutup manual oleh user di aplikasi MEXC atau terkena liquidation/SL exchange, status di DB lokal langsung disinkronkan.
  * Memastikan setiap posisi terbuka **selalu memiliki hard SL terpasang di sisi exchange** (bukan hanya soft SL di memori bot), sehingga jika server/VPS mati, akun tetap terlindungi.

---

## 9. Dashboard UI & Telegram Remote Control

### Penambahan di Web Dashboard (`frontend/` & `app/web/dashboard.py`)
* **Automation Control Bar**: switch mode (`OFF` / `PAPER` / `SEMI_AUTO` / `LIVE`) + tombol merah **Emergency Kill Switch** (`Pause All` & `Close All Positions`).
* **Risk Meter**: progress bar Daily PnL vs Daily Loss Limit, jumlah posisi aktif vs kuota, dan status cooldown.
* **AI Decision Audit Feed**: tabel live berisi semua keputusan AI beserta alasan (`reasoning`), apakah lolos *Risk Engine*, dan status eksekusinya.
* **Paper vs Live Performance Tab**: winrate, profit factor, max drawdown, average R:R, dan perbandingan performa antara *hold-to-TP* vs *managed-by-AI*.

### Telegram Bot (`telegram_bot.py`)
* **Notifikasi Real-Time**: setiap kali AI membuka posisi, melakukan partial TP, geser SL, cut loss dini, atau saat Circuit Breaker aktif.
* **Mode Semi-Auto (Inline Buttons)**: AI mengirim ringkasan keputusan + tombol `[Approve]` / `[Reject]` (dengan timeout misal 2–3 menit).
* **Command Darurat**:
  * `/status` — cek equity, posisi aktif, daily PnL, status bot.
  * `/pause` — matikan auto-entry seketika.
  * `/resume` — aktifkan kembali automasi.
  * `/close_all` — tutup seluruh posisi aktif (dengan konfirmasi 2 langkah).

---

## 10. Roadmap Implementasi Bertahap

### Phase 1: Foundation, Hard Risk Engine & Audit Log
- [x] Buat tabel DB baru (`automation_config`, `ai_decision_logs`, `risk_circuit_events`).
- [x] Implementasikan `portfolio_state.py` untuk membaca snapshot akun & posisi aktif.
- [x] Implementasikan `risk_engine.py` beserta unit test lengkap di `tests/` (uji semua skenario circuit breaker & kill switch).
- [x] Tambahkan endpoint API di `app/web/automation_routes.py` (terpasang di `dashboard.py`) untuk baca/ubah `automation_config` dan lihat `ai_decision_logs`.

### Phase 2: Shadow / Paper Trading Engine
- [x] Implementasikan `paper_broker.py` (simulasi fill, fee MEXC, slippage, SL/TP trigger, partial close, equity tracking).
- [x] Implementasikan `execution_router.py` agar seluruh aksi bisa diarahkan ke `PAPER` tanpa menyentuh uang real.
- [x] Integrasikan dengan hasil scanner eksisting agar sistem bisa jalan otomatis penuh di mode `PAPER`.

### Phase 3: Entry Approval Agent
- [x] Buat prompt `prompts/ai_automation/entry_approval.txt` dengan output JSON ketat.
- [x] Implementasikan `entry_agent.py` (menggabungkan setup scanner + konteks BTC + konteks portfolio aktif).
- [x] Jalankan di mode `PAPER` dan audit keputusan AI lewat `ai_decision_logs`.

### Phase 4: AI Position Manager Agent
- [x] Buat prompt `prompts/ai_automation/position_manager.txt` dengan strict actions (`HOLD`, `PARTIAL_CLOSE`, `MOVE_SL`, `CLOSE_NOW`).
- [x] Implementasikan `position_manager.py` lengkap dengan trigger event (candle close, PnL milestone, invalidation) & aturan anti-panik.
- [x] Implementasikan background scheduler event-driven (`app/automation/scheduler.py`) terpasang di lifespan FastAPI untuk mengelola posisi Paper/Semi-Auto secara otomatis 24/7 (dengan deduplikasi anti-spam & 2-tier model routing).
- [x] Uji perbandingan performa di Paper Mode: apakah manajemen aktif AI menghasilkan PnL & drawdown lebih baik dibanding rule statis (TP 50% + SL to BE).

### Phase 5: Real-Time WebSocket, Reconciliation & Telegram Control
- [x] Bangun WebSocket publik & privat MEXC (`app/scanner/mexc_ws_public.py` & `app/scanner/mexc_ws_private.py`) dengan auto-reconnect & fallback ke REST.
- [x] Bangun notifikasi Telegram 1-arah (`app/core/telegram_notifier.py`) untuk setup baru, entry hit, TP50/BEP, TP/SL close, dan BTC reversal.
- [x] Bangun `reconciler.py` untuk sinkronisasi berkala DB vs MEXC (termasuk deteksi posisi orphan) & proteksi wajib *exchange-side hard SL*.
- [x] Perluas integrasi menjadi Telegram Bot 2-arah (`telegram_bot.py`: auto-kirim tombol inline `[Approve]`/`[Reject]` saat `PENDING_APPROVAL`, background long-polling listener `getUpdates` di lifespan FastAPI, serta emergency commands `/status`, `/pause`, `/resume`, `/close_all CONFIRM`).
- [x] Tambahkan panel kontrol automasi & audit feed di `frontend/` (`/automation` dengan auto-refresh 10s + Dark/Light mode) serta halaman panduan (`/automation/guide`).
- [x] **Unified Single Source of Truth (`app/automation/setup_sync.py`) + Anti-Bentrok `tracker.py`:** Setiap keputusan AI Automation di mode `PAPER` & `SEMI_AUTO` (`SKIP` / Risk `REJECTED` → `MANUAL_SKIPPED`, `PENDING` → `OPEN`, `OPEN`/`PARTIAL` → `ENTRY_HIT` + live PnL / `sl_bep_price` / `tp50_hit_at`, `CANCELED` → `MANUAL_SKIPPED`, `CLOSED` → `HIT_TP` / `HIT_SL` / `BEP` / `CLOSED_MANUAL_TP` / `CLOSED_MANUAL_CL`) otomatis memperbarui `trade_setups` & `status_history`, sementara `app/core/tracker.py` otomatis melewati (*skip*) setup yang sedang dikelola aktif oleh `PaperPosition` agar tidak terjadi double-tracking atau konflik status.
- [x] **AI Automation Lifecycle Telegram Notifier (`app/core/telegram_notifier.py` + `app/automation/setup_sync.py`):** Menghubungkan 3 checkbox event Telegram di Scanner Settings (`telegram_notify_entry_hit`, `telegram_notify_tp50_bep`, `telegram_notify_tp_sl`) secara dinamis ke lifecycle AI Automation (`notify_ai_position_entry`, `notify_ai_position_action` untuk `PARTIAL`, `MOVE_SL`, `SL-BEP`, `TRAILING SL`, `TP EXT / OPEN`, dan `notify_ai_position_closed`) dengan tag `[PAPER]` tanpa menyentuh perilaku tracking manual saat Automation `OFF`, lengkap dengan label UI dinamis di Pengaturan Scanner & animasi `Telegram Courier` di Live AI Office (`/live`).

### Sinkronisasi `trade_setups` ↔ AI Automation (Single Source of Truth per Mode)

| Mode Automation | Sumber Kebenaran (Tracker Aktif) | Sinkronisasi ke `trade_setups` (Scanner/Chart/Dashboard) | Perilaku `app/core/tracker.py` |
| :--- | :--- | :--- | :--- |
| **`OFF`** | `tracker.py` (kline/ticker MEXC + `order_executions` manual) | Diperbarui penuh oleh `tracker.py` | Berjalan normal untuk semua setup |
| **`PAPER`** (`Auto Approval — Paper Shadow`) | `PaperBroker` + AI Position Manager | Diperbarui real-time oleh `setup_sync.py` (termasuk `SKIP`/Risk Reject → `MANUAL_SKIPPED`) | Otomatis **skip** setup yang punya `PaperPosition` aktif (`PENDING`/`OPEN`/`PARTIAL`) |
| **`SEMI_AUTO`** (`Semi-Auto Approval — Paper Shadow`) | `PaperBroker` + AI Position Manager setelah user klik `[Approve]` | Sama seperti `PAPER` (termasuk eksekusi `MOVE_SL`/`PARTIAL_CLOSE`/`CLOSE_NOW`/`CANCEL_ORDER` saat `[Approve]`, dan `MANUAL_SKIPPED` saat `[Reject]`) | Otomatis **skip** setup yang punya `PaperPosition` aktif |
| **`SEMI_AUTO_LIVE`** (`Semi-Auto Approval — LIVE`, Phase 6 • Terkunci) | `MexcPrivateClient` / `OrderExecution` + AI Position Manager setelah user `[Approve]` | Diperbarui lewat `setup_sync.py` + `OrderExecution` sync; jika user `[Reject]` / AI `SKIP` → `MANUAL_SKIPPED` | Otomatis **skip** local kline tracking untuk setup yang sudah ada `OrderExecution` aktif (`mexc_managed_ids`), serta skip rule statis TP50/BEP jika `auto_tp50_mode == "NONE"` |
| **`LIVE`** (`Auto — LIVE`, Phase 6 • Terkunci) | `MexcPrivateClient` / `OrderExecution` + AI Position Manager + `reconciler.py` | Diperbarui real-time lewat `setup_sync.py` & MEXC fill/close events (termasuk `SKIP`/Risk Reject → `MANUAL_SKIPPED`) | Hanya tracking setup manual/non-MEXC; seluruh setup dengan `OrderExecution` aktif diserahkan ke MEXC + AI Position Manager |

### Phase 6: Integrasi Live Execution & Rollout Bertahap (Belum Diaktifkan — Terkunci Aman)
**Sisa Pekerjaan Teknis (Koding Saat Siap Masuk Live):**
- [ ] Buka kunci `LIVE_EXECUTION_LOCKED` di `app/automation/execution_router.py` dan sambungkan `OPEN_ORDER` ke `MexcPrivateClient.submit_order()` + `order_sizing.py` (order tipe biasa: Entry + Hard SL + Hard TP penuh dengan `auto_tp50_mode = "NONE"`, proteksi ganda wajib: `automation_config.mode == "LIVE"` atau `SEMI_AUTO` target Live + `mexc_trading_enabled == True`, dan *double cap* risiko `min(equity * max_risk_per_trade_pct, mexc_max_risk_usdt)`).
- [ ] **Dynamic Leverage Auto-Clamp & Liquidation-Safe Order Sizing (Anti-Reject per Koin):**
  - Sebelum submit order ke MEXC, hitung leverage efektif secara dinamis: `eff_leverage = min(configured_leverage, contract_max_leverage, mexc_max_leverage)` sehingga setup bagus tidak pernah ditolak hanya karena batas maksimal kontrak koin di MEXC lebih kecil (mis. user set `25x`, koin hanya mendukung `20x` → otomatis turun ke `20x`).
  - Lakukan pengecekan **`liq_before_sl`** (dari `order_sizing.py`): jika pada `eff_leverage` harga likuidasi (Isolated) masih lebih dekat daripada jarak Stop Loss, otomatis turunkan `eff_leverage` bertahap hingga harga likuidasi aman berada di belakang SL (selama `estimated_margin_usdt <= available_balance_usdt`), sekaligus mendukung eksekusi dinamis `LIMIT` vs `MARKET` (hasil AI Entry Gate atau tombol Approve Limit/Market di Semi-Auto Live).
- [ ] **Aturan Anti-Bentrok (`1 posisi = 1 pengelola`):**
  - AI Position Manager otomatis melewati (*skip*) order manual di `order_executions` yang memakai rule statis (`auto_tp50_mode` = `SL_BEP_ONLY` atau `TP50_AND_BEP`), sehingga rule statis `tracker.py` dan AI Position Manager tidak pernah saling menimpa.
  - Perluas `app/automation/setup_sync.py` dengan helper `sync_setup_from_live_execution()` agar status `trade_setups` di mode `SEMI_AUTO (Live)` & `LIVE (Guarded)` selalu 100% sinkron dengan `OrderExecution` + hasil eksekusi MEXC (termasuk saat `SKIP`, Risk `REJECTED`, `REJECT` approval Telegram, `MOVE_SL`, `PARTIAL_CLOSE`, `CLOSE_NOW`, `CANCEL_ORDER`, maupun hit TP/SL di exchange), sekaligus memanggil notifier Telegram terpadu (`notify_ai_position_entry`, `notify_ai_position_action`, `notify_ai_position_closed`) dengan `venue_tag="LIVE"` (dan memastikan `tracker.py` tidak mengirim notifikasi duplikat untuk order yang dikelola AI).
- [ ] Sambungkan aksi Position Manager ke `MexcPrivateClient` sekaligus **sinkronisasi status ke `order_executions` & `trade_setups` (Daftar Setup di menu Scanner)** + `status_history`:
  - `HOLD` → tidak ada panggilan ke MEXC (tetap dicatat di `ai_decision_logs`).
  - `MOVE_SL` → langsung update SL di MEXC (`change_stop_order_price()`) & perbarui `stop_loss` / `sl_bep_price` di DB (termasuk opsi **Trailing Runner**: `new_take_profit` untuk memperpanjang TP atau `remove_take_profit` untuk melepas TP di MEXC jika SL sudah BEP/profit → `TradeSetup = EXTENDED`).
  - `PARTIAL_CLOSE` → langsung tutup sebagian kontrak di MEXC (`close_position()`) & update `PARTIAL` + opsi geser SL ke BEP serta opsi `new_take_profit` / `remove_take_profit` (Trailing Runner).
  - `CLOSE_NOW` → langsung tutup penuh di MEXC (`close_position()`), lalu sinkronkan `order_executions = CLOSED` dan status `trade_setups` di daftar setup Scanner (profit → `CLOSED_MANUAL_TP` / `HIT_TP`, rugi → `CLOSED_MANUAL_CL` / `HIT_SL`, impas → `BEP`) beserta notifikasi Telegram.
  - `CANCEL_ORDER` → langsung batalkan order LIMIT pending di MEXC (`cancel_order()`) & sinkronkan status order/setup.
- [ ] Perluas `app/automation/scheduler.py` agar juga memantau posisi live (`OrderExecution` berstatus `LIMIT_PENDING`/`FILLED`/`PARTIAL` dengan `auto_tp50_mode == "NONE"`) secara event-driven (`position_manager_poll_seconds`), termasuk opsi toggle terpisah: **Auto Entry Live** vs **Auto Position Manager Live saja** (entry tetap manual, AI hanya mengelola posisi aktif).
- [ ] Tampilkan **Current Live Wallet MEXC** (`Equity`, `Available Balance`, `Position Margin`, `Frozen Margin`, `Unrealized PnL` dari `MexcPrivateClient` / `mexc_ws_private.py`) serta tabel posisi LIVE MEXC di halaman `/automation` saat `mode == "LIVE"` (terpisah jelas dari kartu `Paper Virtual Equity` yang menampilkan `Avail | Used | Frozen`).
- [ ] Tambahkan background loop periodik untuk `reconcile_mexc_positions()` (tiap 2–5 menit) dan sambungkan tombol approval Telegram & Web yang sudah berjalan agar mendukung target **`SEMI_AUTO_LIVE`** (eksekusi real MEXC setelah klik `[Approve]`).
- [ ] **Sinkronisasi Live AI Office (`/live`):** Set `phase6_live_locked = False` di `GET /api/agents/live-state` (`app/web/dashboard.py`), pancarkan event `emit_agent_event("risk_broker", ..., meta={"venue": "MEXC_LIVE"})` dari eksekusi `MexcPrivateClient` & heartbeat `reconcile_mexc_positions()` agar visualisasi meja **Risk & Broker** di 2D Pixel AI Office otomatis beralih dari `SHADOW PAPER` / `LOCKED` menjadi **`⚡ MEXC LIVE`** secara real-time.
- [ ] Tulis unit test lengkap (mock `MexcPrivateClient`) untuk seluruh alur LIVE sebelum menyalakan dengan modal kecil.

**Gerbang Kelulusan Rollout (*Go/No-Go Gate*):**

1. **Stage 1 — Paper / Shadow Mode (Min. 2–4 minggu / 50+ trade)**
   * *Syarat lulus:* Tidak ada bug eksekusi/double-order, profit factor > 1.2, max drawdown terkendali, alasan AI di audit log konsisten & masuk akal.
   * *Pengukuran (2026-12-12):* profit factor dihitung **dalam R** (PnL bersih ÷ risk awal) sejak awal periode paper (`automation_paper_epoch`), di panel 🚦 Kesiapan Paper Shadow (`GET /api/automation/paper/readiness`, `app/automation/shadow_metrics.py`). Leverage paper di-clamp agar likuidasi di belakang SL.
2. **Stage 2 — Semi-Auto Approval via Telegram (Min. 20–30 trade)**
   * AI sudah memutuskan semua aksi (entry & close), manusia hanya klik `[Approve]` / `[Reject]`.
   * *Syarat lulus:* Tingkat persetujuan manusia > 80% dan eksekusi real di MEXC (termasuk fee & slippage) sesuai ekspektasi.
   * *Pengukuran:* approval rate = usulan lolos Risk Engine yang disetujui ÷ (disetujui + ditolak manual), juga di panel 🚦. Bisa dikumpulkan lebih dulu di `SEMI_AUTO` paper.
3. **Stage 3 — Micro-Live Full-Auto (Risk sangat kecil, misal \$1–\$5 per trade)**
   * Uji stabilitas 24/7 di VPS, uji perilaku saat volatilitas ekstrem & reconnect WebSocket.
4. **Stage 4 — Scale-Up Bertahap**
   * Naikkan ukuran risiko perlahan hanya setelah performa Micro-Live terbukti stabil minimal 50–100 trade.

---

## 11. Kebutuhan Infrastruktur & Dependencies Tambahan

### Dependencies Python (`requirements.txt`)
* `websockets` — koneksi WebSocket real-time ke MEXC Futures.
* `apscheduler` (atau `arq` + `redis` jika worker dipisah) — penjadwalan loop scanning, monitoring posisi, dan reconciliation.
* `python-telegram-bot` (atau `httpx` langsung ke Telegram Bot API) — notifikasi & remote control.

### Infrastruktur Produksi (Saat Masuk Live)
* **VPS 24/7** (misal 2 vCPU, 2–4 GB RAM, lokasi server dekat Asia/Singapore untuk latensi rendah ke MEXC).
* **Process Manager**: Docker Compose atau `systemd` dengan auto-restart + healthcheck alert ke Telegram jika proses mati.
* **Keamanan API Key**: MEXC API Key **wajib tanpa izin Withdrawal** dan menggunakan **IP Whitelist** khusus IP VPS.
