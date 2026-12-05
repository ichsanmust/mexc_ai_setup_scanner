# Panduan Deploy VPS — MEXC AI Setup Scanner (Ubuntu 22.04 / 24.04)

Dokumen ini dirancang agar mudah diikuti **oleh manusia maupun AI coding/DevOps agent** secara bertahap dari VPS kosong hingga aplikasi berjalan stabil 24/7 (lengkap dengan MySQL, Realtime WebSocket, AI Event Radar, Notifikasi Telegram, HTTPS, dan systemd).

---

## Instruksi Wajib untuk AI Agent (BACA & TANYAKAN DULU SEBELUM EKSEKUSI!)

> **PERINGATAN UNTUK AI AGENT:** **JANGAN** langsung menjalankan instalasi, membuat user database, atau mengarang password/domain sendiri sebelum menanyakan daftar di bawah ini kepada user dan mendapat konfirmasi!

Sebelum menjalankan perintah apa pun di VPS, **tanyakan terlebih dahulu** kepada user:

1. **Repository & Direktori:**
   - URL repository Git (dan nama branch jika bukan `main`) — atau apakah kode sudah ada di VPS?
   - Direktori instalasi yang diinginkan (default: `/opt/mexc-ai-setup-scanner`) & user Linux (default: `scanner` atau user SSH saat ini).
2. **Domain & Reverse Proxy:**
   - Domain/subdomain yang akan dipakai (mis. `scanner.domainanda.com`) — atau sementara akses via IP saja?
   - Pilihan Reverse Proxy: **Caddy** *(disarankan: SSL & WebSocket otomatis)* atau **Nginx + Certbot**?
   - Jika pakai Nginx + Certbot: alamat email untuk registrasi SSL Let's Encrypt.
3. **Kredensial Database MySQL (WAJIB tanya user):**
   - Apakah MySQL sudah terinstall di VPS atau perlu diinstall baru?
   - Nama database (default: `mexc_scanner`) & username MySQL (default: `mexc_user`).
   - **Password user MySQL** — minta user menentukan sendiri (atau minta izin apakah boleh di-generate acak oleh AI lalu ditampilkan ke user; **hindari karakter `@ # / ? %`** agar `DATABASE_URL` aman).
   - Sumber data awal: **Fresh install** dari `init_database.sql` atau **migrasi dari file backup `.sql` lokal**?
4. **Kredensial Akun Login Dashboard (WAJIB tanya user):**
   - Username login dashboard (default: `admin`).
   - **Password login dashboard** — minta user menentukan sendiri (jangan pakai password lemah/default).
5. **Backup & Opsi Tambahan:**
   - Apakah ingin sekalian memasang **Cron Backup MySQL harian** (jam 03:00, retensi 14 hari)?
   - Konfirmasi apakah `ufw` firewall aman diaktifkan (pastikan port SSH yang sedang dipakai — default `22` — diizinkan dulu sebelum `ufw enable` agar tidak terkunci dari VPS!).

*(Catatan: Untuk **LLM API Key**, **Telegram Bot Token/Chat ID**, dan **MEXC Private API Key/Secret** TIDAK perlu diminta di terminal — semua kredensial itu diisi oleh user sendiri melalui UI **Settings** setelah dashboard menyala, dan disimpan terenkripsi di MySQL.)*

---

## Ringkasan Aturan Arsitektur (WAJIB Dibaca AI Agent)

1. **Wajib `--workers 1` pada Uvicorn:**
   - Aplikasi ini menjalankan background loop in-memory: `_scheduler_scan_loop`, `_event_radar_loop` (`AI_EVENT_DRIVEN`), `_scheduler_tracker_loop`, `_scheduler_invalidation_loop`, `mexc_public_ws_relay`, `mexc_private_ws_client`, dan `asyncio.Lock` pada `scan_pipeline` & `tracker_sync_lock`.
   - **JANGAN pernah menjalankan lebih dari 1 worker** (`--workers 1` saja), agar radar/scheduler/tracker tidak berjalan ganda.
2. **Bind Lokal Saja (`127.0.0.1:8001`):**
   - Aplikasi FastAPI tetap cukup listen di `127.0.0.1:8001` di belakang Reverse Proxy (**Caddy** atau **Nginx**) — baik saat memakai domain/HTTPS (`wss://`), gratis HTTPS via `<IP_VPS>.sslip.io`, maupun HTTP langsung via IP pada port `80` (`ws://`, lihat Tahap 5 Opsi C). Jangan buka port `8001` langsung ke publik.
3. **Kredensial Sensitif di Database (Bukan `.env`):**
   - `MEXC API Key/Secret`, `Telegram Bot Token`, dan `LLM API Key` disimpan di tabel MySQL `app_settings` (Fernet-encrypted untuk MEXC & Telegram) melalui UI **Settings** — bukan di `.env`.
   - File `.env` hanya menyimpan `DATABASE_URL`, `APP_HOST`, `APP_PORT`, `AUTO_START_SCHEDULER`, dan `AUTH_SECRET_KEY`.
4. **Region VPS Disarankan:**
   - **Singapura / Tokyo / Hong Kong** (latency rendah ke MEXC Futures `contract.mexc.com` & bebas geo-block).
   - Spesifikasi minimal: **1–2 vCPU, 2 GB RAM, 20 GB SSD, Ubuntu 22.04 / 24.04 LTS**.

---

## Tahap 1: Persiapan Awal VPS & Firewall

Jalankan sebagai `root` atau user dengan `sudo`:

```bash
# 1. Update sistem & install paket dasar
sudo apt update && sudo apt upgrade -y
sudo apt install -y git curl ufw ca-certificates gnupg software-properties-common \
  python3 python3-venv python3-pip build-essential

# 2. (Opsional) Buat user non-root khusus aplikasi
sudo adduser --disabled-password --gecos "" scanner
sudo usermod -aG sudo scanner

# 3. Aktifkan Firewall UFW (hanya SSH, HTTP, HTTPS; JANGAN buka 3306 & 8001)
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable
sudo ufw status
```

> **Catatan Python:** Aplikasi berjalan optimal di **Python 3.11 – 3.13**. Cek dengan `python3 --version`.

---

## Tahap 2: Install & Setup Database MySQL

### 2.1 Install MySQL Server
```bash
sudo apt install -y mysql-server
sudo systemctl enable --now mysql
```

Pastikan MySQL **hanya listen di `127.0.0.1`** (cek `/etc/mysql/mysql.conf.d/mysqld.cnf` → `bind-address = 127.0.0.1`).

### 2.2 Buat Database & User Khusus Aplikasi
Ganti `GANTI_PASSWORD_KUAT` dengan password acak yang kuat (hindari karakter `@`, `#`, `/`, `?`, `%` tanpa URL-encoding agar `DATABASE_URL` aman):

```bash
sudo mysql <<'SQL'
CREATE DATABASE IF NOT EXISTS mexc_scanner
  CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

CREATE USER IF NOT EXISTS 'mexc_user'@'127.0.0.1'
  IDENTIFIED BY 'GANTI_PASSWORD_KUAT';

GRANT ALL PRIVILEGES ON mexc_scanner.* TO 'mexc_user'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL
```

### 2.3 Import Skema & Seed Awal (`init_database.sql`)
Setelah repo di-clone pada Tahap 3, import skema & seed awal ke MySQL:

```bash
mysql -h 127.0.0.1 -u mexc_user -p'GANTI_PASSWORD_KUAT' mexc_scanner < /opt/mexc-ai-setup-scanner/init_database.sql
```

> **Migrasi dari Komputer Lokal (Opsional):** Jika ingin memindahkan seluruh histori setup, strategi kustom, dan settings dari lokal ke VPS, export dulu dari lokal dengan `mysqldump -u root -p mexc_scanner > backup.sql`, upload ke VPS via `scp`, lalu import ke database `mexc_scanner` di VPS (sebagai pengganti `init_database.sql`).

---

## Tahap 3: Clone Repo, Virtualenv & Konfigurasi `.env`

```bash
# 1. Siapkan direktori aplikasi
sudo mkdir -p /opt/mexc-ai-setup-scanner
sudo chown -R scanner:scanner /opt/mexc-ai-setup-scanner

# 2. Clone repository (ganti URL repo Anda)
sudo -u scanner git clone <URL_REPO_ANDA> /opt/mexc-ai-setup-scanner
cd /opt/mexc-ai-setup-scanner

# 3. Buat virtualenv & install dependencies
sudo -u scanner python3 -m venv .venv
sudo -u scanner .venv/bin/pip install --upgrade pip
sudo -u scanner .venv/bin/pip install -r requirements.txt
```

### 3.1 Generate `AUTH_SECRET_KEY` & Buat File `.env`
Generate secret acak 64 karakter hex:
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
```

Buat `/opt/mexc-ai-setup-scanner/.env`:
```env
# Database MySQL (gunakan 127.0.0.1, bukan localhost socket)
DATABASE_URL=mysql+pymysql://mexc_user:GANTI_PASSWORD_KUAT@127.0.0.1:3306/mexc_scanner?charset=utf8mb4

# Web Server (bind lokal di belakang Reverse Proxy)
APP_HOST=127.0.0.1
APP_PORT=8001
AUTO_START_SCHEDULER=true

# JWT Auth Secret (WAJIB isi acak & panjang di produksi)
AUTH_SECRET_KEY=TEMPEL_HASIL_TOKEN_HEX_DI_SINI
```

Kunci izin file `.env`:
```bash
sudo chown scanner:scanner /opt/mexc-ai-setup-scanner/.env
sudo chmod 600 /opt/mexc-ai-setup-scanner/.env
```

### 3.2 Import Database & Buat/Reset Akun Login Admin
```bash
cd /opt/mexc-ai-setup-scanner

# Import skema & seed awal (jika belum dijalankan di Tahap 2.3)
mysql -h 127.0.0.1 -u mexc_user -p'GANTI_PASSWORD_KUAT' mexc_scanner < init_database.sql

# Buat / ganti password akun login dashboard
sudo -u scanner .venv/bin/python scripts/reset_password.py --username admin --password "PASSWORD_LOGIN_KUAT"
```

---

## Tahap 4: Jalankan Sebagai Service `systemd` (24/7 Auto-Restart)

Buat file `/etc/systemd/system/mexc-scanner.service`:

```ini
[Unit]
Description=MEXC AI Setup Scanner (FastAPI + Event Radar + WS Tracker)
After=network-online.target mysql.service
Wants=network-online.target

[Service]
Type=simple
User=scanner
Group=scanner
WorkingDirectory=/opt/mexc-ai-setup-scanner
EnvironmentFile=/opt/mexc-ai-setup-scanner/.env
ExecStart=/opt/mexc-ai-setup-scanner/.venv/bin/uvicorn app.web.dashboard:app --host 127.0.0.1 --port 8001 --workers 1 --proxy-headers --forwarded-allow-ips=127.0.0.1 --timeout-graceful-shutdown 5
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=15

# Hardening dasar
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

Aktifkan dan jalankan service:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now mexc-scanner
sudo systemctl status mexc-scanner
```

Cek health lokal:
```bash
curl -s http://127.0.0.1:8001/api/health
```
Output yang diharapkan: JSON berisi `"status":"ok"` dan koneksi database sehat.

---

## Tahap 5: Reverse Proxy HTTPS + WebSocket (Pilih Salah Satu)

> **Prasyarat:** Arahkan DNS A-Record domain/subdomain Anda (misal `scanner.domainanda.com`) ke **IP Publik VPS**.

### Opsi A — Caddy *(Paling Praktis: SSL Let's Encrypt & WebSocket 100% Otomatis)*

```bash
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install -y caddy
```

Edit `/etc/caddy/Caddyfile`:
```caddyfile
scanner.domainanda.com {
    encode gzip
    reverse_proxy 127.0.0.1:8001
}
```

Reload Caddy:
```bash
sudo systemctl enable --now caddy
sudo systemctl reload caddy
```

### Opsi B — Nginx + Certbot (Jika Sudah Menggunakan Nginx)

```bash
sudo apt install -y nginx certbot python3-certbot-nginx
```

Buat `/etc/nginx/sites-available/mexc-scanner`:
```nginx
server {
    listen 80;
    server_name scanner.domainanda.com;

    location /ws/ {
        proxy_pass http://127.0.0.1:8001;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }

    location / {
        proxy_pass http://127.0.0.1:8001;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 180s;
    }
}
```

Aktifkan site & pasang SSL gratis:
```bash
sudo ln -sf /etc/nginx/sites-available/mexc-scanner /etc/nginx/sites-enabled/mexc-scanner
sudo nginx -t
sudo systemctl reload nginx
sudo certbot --nginx -d scanner.domainanda.com
```

### Opsi C — Belum Punya Domain (Masih Pakai IP Publik VPS)

Jika belum punya domain, ada **2 cara** yang bisa dipilih (AI Agent wajib menanyakan pilihan ini ke user):

#### C1. Gratis HTTPS Instan via `sslip.io` + Caddy *(Disarankan — tetap dapat HTTPS & `wss://` gratis tanpa beli domain!)*
Cukup gunakan domain wildcard publik gratis `<IP_VPS>.sslip.io` (misal IP VPS `203.0.113.10` → `203.0.113.10.sslip.io` otomatis mengarah ke IP VPS tersebut tanpa setting DNS apa pun!).
Edit `/etc/caddy/Caddyfile`:
```caddyfile
203.0.113.10.sslip.io {
    encode gzip
    reverse_proxy 127.0.0.1:8001
}
```
Reload Caddy (`sudo systemctl reload caddy`), lalu akses dashboard aman lewat `https://203.0.113.10.sslip.io`.

#### C2. Akses Langsung HTTP via IP (`http://<IP_VPS>`)
Jika ingin langsung akses lewat IP tanpa domain sama sekali (port `80` HTTP; WebSocket otomatis memakai `ws://`):
- **Dengan Caddy** (`/etc/caddy/Caddyfile`):
  ```caddyfile
  :80 {
      encode gzip
      reverse_proxy 127.0.0.1:8001
  }
  ```
- **Atau dengan Nginx** (`/etc/nginx/sites-available/mexc-scanner`): gunakan konfigurasi Opsi B dengan `server_name _;` dan lewati perintah `certbot`.
- *(Catatan: tetap pertahankan uvicorn di `127.0.0.1:8001` di belakang Caddy/Nginx dan port `8001` tetap tertutup di UFW; hindari login dari WiFi publik tanpa HTTPS, dan segera pindah ke domain/C1 jika sudah siap.)*

---

## Tahap 6: Konfigurasi Pasca-Deploy di Dashboard UI

Buka `https://scanner.domainanda.com` dan login dengan akun admin:

1. **AI Provider & Model:**
   - Masuk ke **Settings → AI Models & Provider**, isi API Key (Command Code AI / OpenRouter / Custom), klik **Test Koneksi**, dan aktifkan model.
2. **Mode Scan (`AI_EVENT_DRIVEN` / `AI_AUTOPILOT`):**
   - Masuk ke **Settings → Scanner, MEXC & Risk Guard**.
   - Pilih mode **AI Event Radar** (otomatis 24/7 tanpa interval, dilengkapi *Candle-Close Confirmation Queue* +5 detik setelah candle `Min5`/`Min15` close) atau **AI Hunter + Autopilot**, atur *Batas Minimal Likuiditas 24h* dan threshold yang diinginkan.
3. **Notifikasi Telegram:**
   - Aktifkan **Notifikasi Telegram**, isi **Bot Token** (identitas bot pengirim dari `@BotFather`, tanpa awalan `bot`) dan **Chat ID** (tujuan penerima: ID pribadi dari `@userinfobot` atau ID grup `-100...`, *bukan* ID bot), klik **Test Telegram**.
   - Centang event yang diinginkan (**Setup Baru** berlaku untuk semua mode scan dengan format 1-tap copy; **Entry Hit / TP50 / TP-SL** khusus order MEXC).
4. **MEXC Private API & Master Toggle (Opsional, untuk Order Execution):**
   - Tersedia **Master Toggle `Aktifkan Koneksi Private API MEXC` (`mexc_private_enabled`)**:
     - Jika ingin **100% Dry-Run / Scanner Publik saja**, matikan toggle ini (`OFF`) → **0 koneksi ke Private API & Private WS MEXC** (Live Trading otomatis `OFF`), sementara Live Chart, Live Tracker, AI Event Radar, dan Telegram tetap berjalan penuh.
     - Jika ingin mengaktifkan baca saldo/posisi atau Live Trading: buat/edit API Key di akun MEXC (**aktifkan** hanya izin *Contract/Futures Read & Trade*, **MATIKAN** izin *Withdraw*, dan **daftarkan IPv4 Publik VPS** ke **IP Whitelist** — cek di terminal VPS dengan `curl -4 -s ifconfig.me`).
     - Masukkan API Key & Secret di Settings Dashboard, nyalakan **Koneksi Private API MEXC**, uji dulu dengan **Live Trading = OFF** (Dry-Run) sebelum menyalakan Live Trading.
5. **Perawatan Database Berkala (Smart Prune):**
   - Dari tab **Riwayat Scan → Bersihkan Riwayat**, Anda dapat menghapus `scan_runs` kosong (`setups_created_count = 0`) & `scan_evaluations` lama secara berkala tanpa menyentuh `trade_setups` maupun `order_executions`.

---

## Tahap 7: Verifikasi, Monitoring, Update & Backup

### Cek Log Realtime
```bash
sudo journalctl -u mexc-scanner -f -n 100
```

### Cek Koneksi VPS ke MEXC & Telegram
```bash
curl -sI https://contract.mexc.com/api/v1/contract/ping | head -n 5
curl -sI https://api.telegram.org | head -n 5
```

### Prosedur Update Kode dari Git
```bash
cd /opt/mexc-ai-setup-scanner
sudo -u scanner git pull
sudo -u scanner .venv/bin/pip install -r requirements.txt
sudo systemctl restart mexc-scanner
sudo systemctl status mexc-scanner --no-pager
```

### Backup Database MySQL Harian (Cron)
```bash
sudo mkdir -p /opt/backups/mexc-scanner
sudo crontab -e
```
Tambahkan baris berikut (backup otomatis tiap pukul 03:00, hapus backup lebih dari 14 hari):
```cron
0 3 * * * mysqldump -h 127.0.0.1 -u mexc_user -p'GANTI_PASSWORD_KUAT' mexc_scanner | gzip > /opt/backups/mexc-scanner/mexc_$(date +\%F).sql.gz && find /opt/backups/mexc-scanner -name "*.sql.gz" -mtime +14 -delete
```

---

## Troubleshooting Cepat

| Gejala | Penyebab Umum | Solusi |
| :--- | :--- | :--- |
| WebSocket chart/live tidak nyambung (`wss://` gagal) | Header `Upgrade` di Nginx belum terpasang | Pastikan blok `location /ws/` di Nginx memiliki `proxy_http_version 1.1`, `Upgrade`, dan `Connection "upgrade"`. |
| Radar / Auto Scan berjalan dobel | Uvicorn dijalankan dengan `--workers > 1` | Ubah `ExecStart` di `mexc-scanner.service` menjadi `--workers 1`, lalu `systemctl daemon-reload && systemctl restart mexc-scanner`. |
| `Can't connect to MySQL server` | Service MySQL mati atau user host salah | Cek `sudo systemctl status mysql` dan pastikan `DATABASE_URL` memakai `127.0.0.1` sesuai user `'mexc_user'@'127.0.0.1'`. |
| MEXC API `403` / timeout | Region VPS diblokir MEXC | Pindah ke VPS region **Singapura / Tokyo / Hong Kong** atau isi `MEXC Proxy URL` di Settings. |
| Telegram `Forbidden: the bot can't send messages to the bot` | Chat ID diisi ID bot, bukan User ID Anda | Ganti Chat ID dengan User ID pribadi dari `@userinfobot` atau ID grup (`-100...`), dan pastikan sudah klik **Start** di chat bot. |
| `HTTP 502` lama saat restart & log `State 'stop-sigterm' timed out` | Uvicorn menunggu koneksi WebSocket (`/ws`) browser tertutup tanpa batas waktu | Tambahkan `--timeout-graceful-shutdown 5` pada `ExecStart` dan `TimeoutStopSec=15` di `mexc-scanner.service`, lalu jalankan `sudo systemctl daemon-reload && sudo systemctl restart mexc-scanner`. |
