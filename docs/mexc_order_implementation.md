# Rencana Implementasi Action Order via MEXC Futures API

Dokumen ini merangkum gambaran alur, keamanan akses lokal & sub-account, rancangan arsitektur, pengamanan teknis, dan rencana implementasi bertahap (**Fase 0 – Fase 5**) untuk fitur **eksekusi order langsung ke MEXC Futures** dari Trade Setup di **MEXC AI Setup Scanner**.

---

## 1. Tujuan & Konsep Action Order

Menambahkan tombol aksi langsung pada setiap setup aktif agar eksekusi order tidak perlu input manual di aplikasi MEXC:

- **Status `OPEN` (harga belum menyentuh Entry)** → Tombol **`Limit Order MEXC`**
  - Memasang **Limit Order** pada `entry_price` setup (atau `manual_entry_price` jika ada) beserta `stopLossPrice` dan `takeProfitPrice`.
- **Status `ENTRY_HIT` (harga sudah menyentuh zona Entry)** → Tombol **`Market Order MEXC`**
  - Mengeksekusi **Market Order** pada harga pasar saat itu disertai **Slippage Guard** agar tidak masuk jika harga sudah bergerak terlalu jauh dari rencana.
- **Status `EXTENDED`** → Mengikuti kondisi harga saat itu (Limit jika belum tersentuh, Market jika sudah di zona entry).
- **Order Pending (`LIMIT` belum terisi)** → Tombol **`Cancel Order MEXC`** untuk membatalkan order di MEXC.
- **Posisi Aktif (`FILLED`) + Pindah SL ke BEP (`SL-BEP`)** → Tombol **`Pindahkan SL ke BEP`** juga memanggil endpoint ubah Stop Loss di MEXC agar proteksi BEP sinkron dengan posisi asli.

---

## 2. Persiapan, Keamanan Akses Lokal & Sub-Account

### A. Keamanan Akses dari `localhost` (IP Dinamis)
- Menggunakan API resmi MEXC dari komputer lokal (`localhost`) dengan IP rumah (dinamis) **diperbolehkan resmi** dan **tidak memicu blacklist akun**, selama:
  1. Tidak melakukan spam request / *rate-limit abuse* (aplikasi ini hanya mengirim order saat user klik manual dan polling status di tracker tiap `15–60 detik`).
  2. Tidak menggunakan VPN/proxy publik yang exit IP-nya berasal dari negara/yurisdiksi terlarang (*restricted region*). Akses langsung dari ISP Indonesia via mirror `https://contract.mexc.fm` atau melalui VPS pribadi ber-IP statis di region yang diizinkan jauh lebih aman.
- **Catatan IP Whitelist:**
  - API Key tanpa IP Whitelist tetap bisa dipakai dari `localhost`, namun otomatis **kedaluwarsa setiap 90 hari** (harus buat ulang).
  - Untuk IP Whitelist permanen, arahkan `mexc_proxy_url` melalui VPS pribadi ber-IP statis dan whitelist IP VPS tersebut di MEXC.

### B. Isolasi dengan Sub-Account MEXC (Sangat Disarankan)
- **Endpoint & kode 100% sama** antara akun utama dan sub-account (`contract.mexc.com` / `contract.mexc.fm`, `/api/v1/private/...`, signing HMAC-SHA256).
- **API Key & Secret berbeda (terpisah):** buat API Key khusus untuk sub-account dan masukkan ke `.env`. Dengan demikian saldo akun utama terisolasi penuh jika terjadi kesalahan konfigurasi atau kebocoran lokal.
- Pastikan di akun utama:
  1. Fitur **Futures Trading** diaktifkan untuk sub-account.
  2. Saldo USDT khusus trading ditransfer ke **Futures Wallet Sub-Account** (transfer internal gratis).
  3. Buat API Key dengan izin hanya **Read / Account** + **Futures Trade**. **Jangan pernah aktifkan izin `Withdraw`.**

### C. Penyimpanan Kredensial & Hard Safety Caps (`.env` Only)
Simpan seluruh kredensial & batas pengaman **hanya di `.env`** (jangan di tabel `app_settings` plain-text, jangan pernah dikirim ke frontend atau ditulis ke log):
```env
MEXC_API_KEY=
MEXC_API_SECRET=
MEXC_TRADING_ENABLED=false
MEXC_MAX_RISK_USDT=25
MEXC_MAX_MARGIN_USDT=100
MEXC_MAX_LEVERAGE=20
```
- `MEXC_TRADING_ENABLED=false` (default): aplikasi berjalan dalam mode **Dry-Run / Read-Only**; tombol eksekusi live order tidak aktif dan endpoint submit order menolak eksekusi sampai diaktifkan secara sadar di `.env`.
- `MEXC_MAX_RISK_USDT`, `MEXC_MAX_MARGIN_USDT`, dan `MEXC_MAX_LEVERAGE` menjadi **hard cap di backend** (mengingat server dapat diakses dari tablet/HP di Wi-Fi lokal melalui `0.0.0.0:8001`).

### D. Konfigurasi Jaringan (ISP Indonesia)
- Gunakan `mexc_base_url` (`https://contract.mexc.fm` atau `https://contract.mexc.com`) dan `mexc_proxy_url` yang sudah tersedia di menu **Settings** agar request private API melewati jalur jaringan yang sama.

---

## 3. Alur Eksekusi Order (End-to-End Flow)

```mermaid
flowchart TD
    A["Setup di Dashboard"] --> B{"Cek Status Setup"}
    B -- "OPEN" --> C["Tombol: Limit Order MEXC"]
    B -- "ENTRY_HIT" --> D["Tombol: Market Order MEXC"]
    C --> E["Modal Konfirmasi Order"]
    D --> E
    E --> F["Input: Risk/Margin USDT, Leverage, Isolated/Cross"]
    F --> G["Backend: Preview Sizing, Cek Posisi Eksisting & Slippage Guard"]
    G --> H{"Valid & User Klik Konfirmasi?"}
    H -- "Tidak" --> I["Batal / Tampilkan Peringatan"]
    H -- "Ya" --> J["Cek MEXC_TRADING_ENABLED, Hard Caps & Anti-Double-Order"]
    J --> K["Set Leverage & Submit Order (dengan externalOid unik)"]
    K --> L{"Order Sukses?"}
    L -- "Gagal / Timeout" --> M["Catat Error (Jangan Blind Retry) & Cek Status Order"]
    L -- "LIMIT Pending" --> N["Simpan order_executions (LIMIT_PENDING) • Status Setup tetap OPEN"]
    L -- "MARKET / Langsung Filled" --> O["Simpan avg_fill_price (FILLED) • Sync ke manual_entry_price (ME) & ENTRY_HIT"]
```

### Aturan Guard Teknis
1. **Limit Order (Setup `OPEN`):**
   - Pastikan harga saat ini (`last_price`) masih di sisi yang valid:
     - `LONG`: `last_price > stop_loss` dan `entry_price <= last_price` (jika harga sudah tembus ke bawah entry dan masih valid, sarankan Market atau Limit sesuai kondisi).
     - `SHORT`: `last_price < stop_loss` dan `entry_price >= last_price`.
2. **Market Order (Setup `ENTRY_HIT`):**
   - **Slippage Guard:** hitung deviasi `abs(last_price - entry_price) / entry_price`. Jika melebihi batas maksimal (misal `> 0.5%` atau `> 0.5x ATR14`) atau R:R aktual (termasuk estimasi fee API) turun di bawah `1.2`, tampilkan peringatan keras / blokir eksekusi.
3. **Cek Posisi Eksisting & Mode Posisi:**
   - Sebelum submit, cek `GET /api/v1/private/position/open_positions` untuk mendeteksi jika sudah ada posisi aktif pada `symbol` yang sama serta memastikan kecocokan mode akun (**One-Way** vs **Hedge Mode**).
4. **Idempotensi Order (`externalOid`):**
   - Auto-retry saat error `510` / `429` hanya boleh dilakukan pada endpoint baca (`GET`).
   - Untuk `submit_order`, wajib sertakan `externalOid` unik per eksekusi dan **jangan melakukan blind retry saat timeout** tanpa mengecek status order terlebih dahulu agar tidak terjadi double position.

---

## 4. Perhitungan Position Sizing & Presisi Kontrak MEXC

MEXC Futures menggunakan satuan **jumlah kontrak (`vol`)**, bukan langsung USDT. Sebelum mengirim order, backend wajib membaca metadata kontrak dari `/api/v1/contract/detail`:
- `contractSize` (nilai 1 kontrak dalam koin dasar, misal `0.0001` BTC atau `1` DOGE)
- `priceUnit` / `priceScale` (kelipatan pembulatan harga untuk Entry, SL, TP)
- `volUnit`, `minVol`, `maxVol` (kelipatan & batas jumlah kontrak)
- `maxLeverage` (batas leverage maksimal pair)

### Dua Mode Sizing
1. **Berdasarkan Risk per Trade (Direkomendasikan):**
   - User isi `Risk USDT` (misal `$10` jika kena SL).
   - `jarak_sl = abs(entry_price - stop_loss)`
   - `qty_coin = risk_usdt / jarak_sl`
   - `vol = floor_to_step(qty_coin / contractSize, volUnit)`
2. **Berdasarkan Margin & Leverage:**
   - User isi `Margin USDT` (misal `$20`) dan `Leverage` (misal `10x`).
   - `notional_usdt = margin_usdt * leverage`
   - `qty_coin = notional_usdt / entry_price`
   - `vol = floor_to_step(qty_coin / contractSize, volUnit)`

Semua harga (`entry_price`, `stop_loss`, `take_profit`) wajib dibulatkan ke kelipatan `priceUnit` kontrak sebelum dikirim ke MEXC. Kalkulasi R:R preview dan estimasi PnL juga memperhitungkan **fee trading API Futures MEXC** (yang dapat berbeda dari promo fee web/app).

---

## 5. Rancangan Perubahan Kode & Database

### A. Database (`app/models.py` & `init_database.sql`)
**Status `trade_setups.status` tidak perlu ditambah** — tetap memakai **11 status** yang sudah ada (`OPEN`, `ENTRY_HIT`, `EXTENDED`, `MANUAL_TAKEN`, `MANUAL_SKIPPED`, `HIT_TP`, `HIT_SL`, `BEP`, `EXPIRED`, `CLOSED_MANUAL_TP`, `CLOSED_MANUAL_CL`).

Tambahkan tabel baru **`order_executions`** (relasi ke `trade_setups.id`) untuk menyimpan status order MEXC secara terpisah beserta harga eksekusi aktual:
- `id`, `setup_id` (FK ke `trade_setups.id`)
- `external_oid` (String, unique, indexed — untuk idempotensi)
- `symbol`, `side` (`OPEN_LONG` / `OPEN_SHORT`)
- `order_type` (`LIMIT` / `MARKET`)
- `open_type` (`ISOLATED` / `CROSS`)
- `leverage`, `vol`, `margin_usdt`, `risk_usdt`
- `entry_price` *(harga rencana)*, `avg_fill_price` *(harga aktual terisi dari MEXC `dealAvgPrice`)*, `stop_loss`, `take_profit`
- `avg_close_price` *(harga aktual saat posisi ditutup di MEXC)*, `realized_pnl_usdt`, `fee_usdt`, `close_reason` (`TP_HIT`, `SL_HIT`, `BEP_HIT`, `MANUAL_CLOSE`, `LIQUIDATION`)
- `mexc_order_id` (String, indexed), `mexc_stop_order_id` (String, nullable — untuk sinkronisasi ubah SL/BEP)
- `status` (`LIMIT_PENDING`, `FILLED`, `PARTIAL`, `CANCELED`, `CLOSED`, `FAILED`)
- `filled_at`, `closed_at`, `error_message`, `raw_response` (JSON)
- `created_at`, `updated_at`

#### Sinkronisasi MEXC sebagai *Source of Truth* di Outcome Tracker (`app/core/tracker.py`)
Jika sebuah setup memiliki `order_executions` aktif (`LIMIT_PENDING` / `FILLED` / `PARTIAL`), **status aktual dari MEXC menjadi acuan utama** (menggantikan simulasi candle lokal untuk setup tersebut agar tidak terjadi konflik status):
- **Saat `LIMIT` masih pending (`LIMIT_PENDING`):** status `trade_setups` tetap `OPEN`, UI menampilkan badge `MEXC: LIMIT PENDING` + tombol `Cancel Order`.
- **Saat order `LIMIT` atau `MARKET` terisi (`FILLED`):**
  - Simpan `dealAvgPrice` ke `order_executions.avg_fill_price` dan salin ke `trade_setups.manual_entry_price` (tampil sebagai label **`ME` / Entry Aktual**).
  - Jika status setup masih `OPEN`/`EXTENDED`, ubah ke **`ENTRY_HIT`** dan catat di `status_history`: *"MEXC Order Filled @ {avg_fill_price}"*.
- **Saat user klik `Pindahkan SL ke BEP`:**
  - Panggil endpoint ubah Stop Loss di MEXC (`modify_stop_loss`) sebelum mencatat `sl_bep_price` di database.
- **Saat posisi ditutup di MEXC (`CLOSED`):**
  - Simpan `avg_close_price`, `realized_pnl_usdt`, `fee_usdt`, dan `close_reason` di `order_executions`.
  - Otomatis sinkronkan `trade_setups`: isi `resolved_price = avg_close_price`, `resolved_at = closed_at`, dan set status (`HIT_TP` / `HIT_SL` / `BEP` / `CLOSED_MANUAL_TP` / `CLOSED_MANUAL_CL`).

### B. Backend Private Client (`app/scanner/mexc_private.py`)
Modul baru khusus endpoint terautentikasi MEXC Futures:
- Signing **HMAC-SHA256** (`ApiKey`, `Request-Time`, `Signature`, `Recv-Window`)
- `get_account_assets()` → cek saldo USDT tersedia
- `get_open_positions(symbol=None)` → cek posisi terbuka & deteksi konflik
- `get_contract_detail(symbol)` → cache metadata `contractSize`, `priceUnit`, `volUnit`, `minVol`, `maxVol`, `maxLeverage`
- `change_leverage(symbol, leverage, open_type)`
- `submit_order(...)` → `LIMIT` / `MARKET` dengan `stopLossPrice`, `takeProfitPrice`, dan `externalOid`
- `cancel_order(order_id)` & `get_order(order_id)`
- `modify_stop_loss(...)` → sinkronisasi fitur `SL → BEP` ke MEXC

### C. Backend Endpoints (`app/web/dashboard.py` & `app/schemas.py`)
- `GET /api/mexc/account` → status koneksi API Key, mode (`LIVE` / `DRY_RUN`), & saldo USDT tersedia
- `POST /api/setups/{setup_id}/order/preview` → hitung `vol`, estimasi margin, estimasi rugi SL, estimasi profit TP, R:R aktual (termasuk fee), cek posisi eksisting, dan cek slippage
- `POST /api/setups/{setup_id}/order` → validasi `MEXC_TRADING_ENABLED`, hard caps, anti-double-order, eksekusi ke MEXC, simpan ke `order_executions`
- `POST /api/setups/{setup_id}/order/cancel` → batalkan order `LIMIT_PENDING` di MEXC
- Integrasi `PATCH /api/setups/{setup_id}/status` (aksi `SL-BEP`) → update stop-order di MEXC bila setup memiliki posisi MEXC aktif

### D. Frontend (`frontend/index.html`, `frontend/app.js`, `frontend/styles.css`)
- Indikator status koneksi MEXC & saldo USDT (hanya tampil jika API terkonfigurasi; tombol eksekusi hanya aktif jika `MEXC_TRADING_ENABLED=true`).
- Tombol aksi sesuai status (`Limit Order` untuk `OPEN`, `Market Order` untuk `ENTRY_HIT`, `Cancel Order` untuk `LIMIT_PENDING`).
- Modal konfirmasi order: pilih mode sizing (**Risk USDT** / **Margin USDT**), **Leverage**, **Isolated / Cross**, tampilkan hasil preview backend (`vol`, margin, estimasi rugi/profit, R:R aktual, peringatan slippage/posisi eksisting), serta tombol konfirmasi yang hanya aktif bila preview valid.
- Tampilan **`ME` (Entry Aktual)** dan panel **Perbandingan Rencana App vs Hasil Aktual MEXC** (Entry AI vs Entry Aktual, TP/SL Rencana vs Close Aktual, Realized PnL & Fee).

---

## 6. Rencana Implementasi Bertahap (Fase 0 – Fase 5)

### Fase 0 — Uji Kelayakan Private API (Wajib Sebelum Coding Fitur Utama)
- **Target:** Memastikan akun (atau sub-account) dan jaringan/region Anda benar-benar diizinkan mengakses endpoint private dan submit order Futures MEXC (mengingat MEXC tidak punya sandbox API resmi dan kadang membatasi izin Futures order pada akun/sub-account tertentu).
- **Deliverables:**
  - Buat script CLI ringan `scripts/test_mexc_private.py`.
  - Uji HMAC-SHA256 signing + `GET /api/v1/private/account/assets` (baca saldo USDT).
  - Uji `GET /api/v1/private/position/open_positions` (baca posisi aktif).
  - Opsional (`--test-order`): uji 1× `LIMIT` order ukuran minimum jauh dari harga pasar lalu langsung `cancel` untuk memverifikasi izin `order/submit` & `order/cancel`.
- **Kriteria Lulus:** Saldo terbaca akurat dan test submit + cancel order diterima MEXC tanpa error izin/maintenance.

### Fase 1 — Private Client & Konfigurasi Pengaman
- **Target:** Membangun fondasi klien private API yang aman, terisolasi di `.env`, dan dilengkapi hard safety caps.
- **Deliverables:**
  - Tambah konfigurasi `MEXC_API_KEY`, `MEXC_API_SECRET`, `MEXC_TRADING_ENABLED` (default `false`), `MEXC_MAX_RISK_USDT`, `MEXC_MAX_MARGIN_USDT`, `MEXC_MAX_LEVERAGE` di `app/config.py` dan `.env.example`.
  - Buat `app/scanner/mexc_private.py` (HMAC-SHA256 signing, reuse `mexc_base_url` & `mexc_proxy_url`, retry/backoff khusus `GET`, tanpa blind retry untuk `submit_order`).
  - Tambah endpoint `GET /api/mexc/account` di `app/web/dashboard.py`.
  - Unit test signing, error handling, dan masking kredensial (`tests/test_mexc_private.py`).
- **Kriteria Lulus:** `GET /api/mexc/account` mengembalikan status koneksi & saldo USDT tanpa pernah mengekspos secret di response maupun log.

### Fase 2 — Position Sizing Calculator & Order Preview
- **Target:** Menghitung jumlah kontrak (`vol`), pembulatan harga sesuai aturan MEXC, dan memvalidasi risiko/slippage sebelum order dikirim.
- **Deliverables:**
  - Buat `app/core/order_sizing.py` (mode **Risk USDT** dan **Margin + Leverage**, rounding `priceUnit`/`volUnit`, validasi `minVol`/`maxVol`/`maxLeverage`, slippage guard, kalkulasi R:R aktual termasuk fee API).
  - Tambah skema Pydantic request/response preview & order di `app/schemas.py`.
  - Tambah endpoint `POST /api/setups/{setup_id}/order/preview` (termasuk cek saldo cukup & cek posisi eksisting di MEXC).
  - Unit test presisi desimal untuk koin besar (`BTC_USDT`) hingga koin bernilai sangat kecil (`0.00000xxx`) di `tests/test_order_sizing.py`.
- **Kriteria Lulus:** Semua perhitungan `vol`, margin, estimasi SL/TP, slippage guard, dan hard caps tervalidasi konsisten.

### Fase 3 — Database `order_executions`, Eksekusi Order & Sync `SL → BEP`
- **Target:** Menjalankan eksekusi order live yang aman dari double-order, tercatat lengkap untuk audit, serta mendukung cancel & pindah SL ke BEP.
- **Deliverables:**
  - Tambah model `OrderExecution` di `app/models.py` dan skema tabel/migrasi di `init_database.sql` & `app/database.py`.
  - Tambah endpoint di `app/web/dashboard.py`:
    - `POST /api/setups/{setup_id}/order` (validasi `MEXC_TRADING_ENABLED`, hard caps, anti-double-order via DB check + `externalOid`, set leverage, submit order, simpan `raw_response`).
    - `POST /api/setups/{setup_id}/order/cancel` (batalkan order `LIMIT_PENDING`).
  - Integrasikan aksi `SL-BEP` di `PATCH /api/setups/{setup_id}/status` agar ikut memanggil `modify_stop_loss()` ke MEXC bila setup memiliki posisi aktif.
  - Unit & API test dengan mock MEXC private client (`tests/test_order_execution_api.py`).
- **Kriteria Lulus:** Order live hanya bisa terkirim jika `MEXC_TRADING_ENABLED=true`, terlindung dari double-order, dan seluruh audit tersimpan di `order_executions`.

### Fase 4 — Sinkronisasi Outcome Tracker (MEXC sebagai *Source of Truth*)
- **Target:** Memastikan status setup, harga entry aktual, dan hasil close/PnL selalu sinkron dengan posisi nyata di MEXC.
- **Deliverables:**
  - Update `app/core/tracker.py` agar setup dengan `order_executions` aktif (`LIMIT_PENDING`, `FILLED`, `PARTIAL`) disinkronkan dari API MEXC (bukan dari simulasi candle lokal).
  - Saat `FILLED`: simpan `avg_fill_price` ke `order_executions` & `trade_setups.manual_entry_price` (tampil sebagai `ME`), ubah `OPEN` → `ENTRY_HIT`, catat ke `status_history`.
  - Saat `CLOSED`: simpan `avg_close_price`, `realized_pnl_usdt`, `fee_usdt`, dan sinkronkan `resolved_price`, `resolved_at`, serta status akhir (`HIT_TP` / `HIT_SL` / `BEP` / `CLOSED_MANUAL_TP` / `CLOSED_MANUAL_CL`).
  - Unit test sinkronisasi tracker di `tests/test_tracker.py`.
- **Kriteria Lulus:** Tidak ada konflik antara simulasi candle tracker dan status posisi asli di MEXC.

### Fase 5 — Frontend UI (Tombol Action, Modal Konfirmasi & Perbandingan Aktual)
- **Target:** Menyediakan antarmuka eksekusi 1-klik yang informatif, responsif (desktop & tablet), dan aman dari salah klik.
- **Deliverables:**
  - Update `frontend/index.html`, `frontend/app.js`, dan `frontend/styles.css`:
    - Status koneksi MEXC & saldo USDT di UI (sembunyikan tombol order live jika `MEXC_TRADING_ENABLED=false`).
    - Tombol **`Limit Order`** (`OPEN`), **`Market Order`** (`ENTRY_HIT`), dan **`Cancel Order`** (`LIMIT_PENDING`) + badge status `MEXC: ...`.
    - Modal Konfirmasi Order dengan input Risk/Margin, Leverage, Isolated/Cross, live preview dari backend, peringatan slippage/posisi eksisting, dan tombol konfirmasi 2-tahap.
    - Tampilan label **`ME` (Entry Aktual)** dan ringkasan **Rencana AI vs Hasil Aktual MEXC** (Entry, Close, Realized PnL, Fee) di detail setup.
- **Kriteria Lulus:** Alur end-to-end dari klik tombol → preview → konfirmasi → fill/cancel → sinkronisasi close berjalan mulus di desktop & tablet.

---

### Ringkasan Checklist Progres
- [x] **Fase 0:** Script verifikasi `scripts/test_mexc_private.py` (cek saldo, posisi, & izin order Futures API)
- [x] **Fase 1:** `app/scanner/mexc_private.py`, config safety caps di `.env`/`app/config.py`, & `GET /api/mexc/account`
- [x] **Fase 2:** `app/core/order_sizing.py`, `app/schemas.py`, & `POST /api/setups/{id}/order/preview`
- [x] **Fase 3:** Tabel `order_executions`, endpoint `order` & `cancel`, anti-double-order (`externalOid`), & sync `SL → BEP`
- [x] **Fase 4:** Sinkronisasi `app/core/tracker.py` (MEXC *source of truth*, `ME`, auto-close, & Realized PnL/Fee)
- [x] **Fase 5:** UI tombol aksi, modal konfirmasi sizing/slippage, badge MEXC, & perbandingan Rencana AI vs Aktual
