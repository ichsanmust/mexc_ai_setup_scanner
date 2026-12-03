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

| Komponen | Sudah Ada di Repo | Perlu Ditambahkan / Di-upgrade |
| :--- | :--- | :--- |
| **Market Data** | `app/scanner/mexc_public.py`, `app/scanner/features.py`, `app/core/market_mover.py` | **WebSocket client** untuk harga & update posisi real-time + aggregator konteks makro (trend BTC/ETH, funding rate). |
| **AI Brain** | `app/ai/analyzer.py`, folder `prompts/` | **Entry Approval Agent** (portfolio-aware) & **Position Manager Agent** (keputusan aktif selama posisi berjalan) dengan strict JSON/Enum output. |
| **Risk Management** | `app/core/validator.py`, `app/core/order_sizing.py` | **Global Risk Engine & Circuit Breaker** (daily loss limit, max concurrent positions, directional exposure cap, losing-streak cooldown, global kill switch). |
| **Execution & Tracking** | `app/scanner/mexc_private.py`, `app/core/tracker.py`, `app/core/invalidation_checker.py` | **Execution Router** (support mode `PAPER`, `APPROVAL`, `LIVE`), **Idempotency Key** anti-double order, dan **Reconciliation Job** dengan MEXC. |
| **Database** | MySQL via `SQLAlchemy` + `pymysql` (`app/models.py`, `init_database.sql`) | Tabel baru untuk `automation_config`, `ai_decision_logs`, `risk_circuit_events`, dan `paper_trades`. |
| **UI & Remote Control** | `app/web/dashboard.py`, `frontend/` | Panel Automation Control (mode switch, kill switch, circuit breaker status, audit log AI) + **Telegram Bot** untuk notifikasi & remote control (`/pause`, `/close_all`, approve/reject). |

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
│   ├── reconciler.py            # Sinkronisasi state lokal DB vs posisi & order aktual di MEXC
│   ├── scheduler.py             # Loop runner terpisah (Entry Loop, Position Loop, Reconcile Loop)
│   └── telegram_bot.py          # Notifikasi aksi AI, approval buttons, & kill switch commands
├── scanner/
│   └── mexc_ws.py               # (Baru) WebSocket client MEXC Futures (price & private stream)
prompts/
├── automation_entry_approval.txt        # System prompt untuk Entry Agent
└── automation_position_manager.txt      # System prompt untuk Position Manager Agent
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
  2. Saat PnL menyentuh milestone tertentu (misal +25%, +50%, +75%, atau -50% dari jarak SL).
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

### C. Strategi Model Tiering (Efisiensi Biaya & Latensi)
* **Screening & Routine Position Check**: gunakan model cepat & ekonomis (misal Gemini Flash).
* **Final Entry Approval & Early Close / Cut Loss Decision**: gunakan model dengan penalaran lebih kuat (misal Gemini Pro / Claude Sonnet).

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
   * `id`, `enabled` (bool), `mode` (`OFF` | `PAPER` | `SEMI_AUTO` | `LIVE`), `max_open_positions`, `max_same_direction`, `max_daily_loss_pct`, `max_risk_per_trade_pct`, `losing_streak_limit`, `cooldown_minutes`, `min_entry_confidence`, `updated_at`.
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
- [ ] Buat tabel DB baru (`automation_config`, `ai_decision_logs`, `risk_circuit_events`).
- [ ] Implementasikan `portfolio_state.py` untuk membaca snapshot akun & posisi aktif.
- [ ] Implementasikan `risk_engine.py` beserta unit test lengkap di `tests/` (uji semua skenario circuit breaker & kill switch).
- [ ] Tambahkan endpoint API di `dashboard.py` untuk baca/ubah `automation_config` dan lihat `ai_decision_logs`.

### Phase 2: Shadow / Paper Trading Engine
- [ ] Implementasikan `paper_broker.py` (simulasi fill, fee MEXC, slippage, SL/TP trigger, partial close, equity tracking).
- [ ] Implementasikan `execution_router.py` agar seluruh aksi bisa diarahkan ke `PAPER` tanpa menyentuh uang real.
- [ ] Integrasikan dengan hasil scanner eksisting agar sistem bisa jalan otomatis penuh di mode `PAPER`.

### Phase 3: Entry Approval Agent
- [ ] Buat prompt `prompts/automation_entry_approval.txt` dengan output JSON ketat.
- [ ] Implementasikan `entry_agent.py` (menggabungkan setup scanner + konteks BTC + konteks portfolio aktif).
- [ ] Jalankan di mode `PAPER` dan audit keputusan AI lewat `ai_decision_logs`.

### Phase 4: AI Position Manager Agent
- [ ] Buat prompt `prompts/automation_position_manager.txt` dengan strict actions (`HOLD`, `PARTIAL_CLOSE`, `MOVE_SL`, `CLOSE_NOW`).
- [ ] Implementasikan `position_manager.py` lengkap dengan trigger event (candle close, PnL milestone, invalidation) & aturan anti-panik.
- [ ] Uji perbandingan performa di Paper Mode: apakah manajemen aktif AI menghasilkan PnL & drawdown lebih baik dibanding rule statis (TP 50% + SL to BE).

### Phase 5: Real-Time WebSocket, Reconciliation & Telegram Control
- [ ] Bangun `app/scanner/mexc_ws.py` dengan auto-reconnect & fallback ke REST.
- [ ] Bangun `reconciler.py` untuk sinkronisasi berkala DB vs MEXC & proteksi *exchange-side hard SL*.
- [ ] Integrasikan `telegram_bot.py` (notifikasi, approval buttons untuk mode `SEMI_AUTO`, dan emergency commands).
- [ ] Tambahkan panel kontrol automasi & audit feed di `frontend/`.

### Phase 6: Rollout ke Live Market (Bertahap & Aman)
Jangan langsung menyalakan Full-Auto dengan modal besar. Gunakan gerbang kelulusan (*Go/No-Go Gate*):

1. **Stage 1 — Paper / Shadow Mode (Min. 2–4 minggu / 50+ trade)**
   * *Syarat lulus:* Tidak ada bug eksekusi/double-order, profit factor > 1.2, max drawdown terkendali, alasan AI di audit log konsisten & masuk akal.
2. **Stage 2 — Semi-Auto Approval via Telegram (Min. 20–30 trade)**
   * AI sudah memutuskan semua aksi (entry & close), manusia hanya klik `[Approve]` / `[Reject]`.
   * *Syarat lulus:* Tingkat persetujuan manusia > 80% dan eksekusi real di MEXC (termasuk fee & slippage) sesuai ekspektasi.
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
