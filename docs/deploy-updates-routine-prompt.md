# Deploy & Update Routine Prompt (VPS)

Tolong update kode (dan database jika ada migrasi baru) di folder ini dengan langkah berikut. Backup database dilakukan **hanya jika saya menjawab ya** di langkah 0.

## ATURAN

- Jangan tampilkan password / API key di output, log, atau history shell.
- Jangan ubah setting aplikasi di luar file SQL migrasi (automation, auto scan, trading, kredensial, `.env`).
- Jangan DROP / DELETE / restore database di luar isi file SQL migrasi.
- Jangan mulai langkah 1 sebelum saya menjawab pertanyaan backup di langkah 0.
- Jika ada langkah yang error, **BERHENTI** dan laporkan errornya. Jangan improvisasi, jangan lanjut ke langkah berikutnya, dan jangan restart service.
- Tugas belum selesai sebelum laporan wajib (langkah 7) lengkap.

## LANGKAH

0. **Tanya dulu:** "Apakah mau backup database `mexc_scanner` sebelum update? (ya/tidak)". Tunggu jawaban saya, jangan menebak.
   - **ya** → jalankan langkah 2.
   - **tidak** → lewati langkah 2, catat "backup dilewati atas permintaan user". Jika di langkah 4 ternyata ada file SQL migrasi, **BERHENTI sebelum menjalankan SQL** dan tanya sekali lagi: "Ada migrasi `<daftar file>`. Tetap jalankan tanpa backup? (ya/tidak/backup dulu)". Jalankan migrasi tanpa backup hanya jika saya jawab ya; jika "backup dulu", kerjakan langkah 2 lalu lanjut ke migrasi.

1. Masuk ke folder project dan simpan commit hash sebelum pull (catat nilainya, dipakai di langkah 4):
   ```bash
   cd /home/mustbecrazy/experiment/mexc-ai-setup-scanner
   OLD_HEAD=$(git rev-parse HEAD); echo "$OLD_HEAD"
   ```

2. Backup database `mexc_scanner` ke `/home/mustbecrazy/backups/mexc-ai-setup-scanner` (hanya jika langkah 0 dijawab **ya**, sebelum pull & migrasi):
   - Kredensial DB diambil dari `DATABASE_URL` di `.env` project.
   - Pakai `~/.my.cnf` (chmod 600) dengan section `[client]` berisi user, password, `host=127.0.0.1`. Jika sudah ada dan valid, pakai yang ada; jika belum, buat tanpa mencetak password.
   ```bash
   mkdir -p /home/mustbecrazy/backups/mexc-ai-setup-scanner && chmod 700 /home/mustbecrazy/backups/mexc-ai-setup-scanner
   umask 077; BACKUP_FILE=/home/mustbecrazy/backups/mexc-ai-setup-scanner/mexc_scanner_$(date +%F_%H%M%S).sql.gz
   mysqldump --defaults-extra-file=/home/mustbecrazy/.my.cnf --single-transaction --routines --triggers --no-tablespaces mexc_scanner | gzip > "$BACKUP_FILE"
   ```
   Verifikasi sebelum lanjut: file ada, ukuran > 0, `gzip -t "$BACKUP_FILE"` lolos, `zcat "$BACKUP_FILE" | head` berisi header `-- MySQL dump`, izin file 600 (`stat -c '%a %s' "$BACKUP_FILE"`).
   Jika backup gagal → BERHENTI.

3. Pull kode terbaru & install dependency:
   ```bash
   git pull && .venv/bin/pip install -r requirements.txt
   ```

4. Cek apakah ada file SQL baru atau berubah di folder `update_database/` antara `$OLD_HEAD` dan `HEAD`:
   ```bash
   git diff --name-only "$OLD_HEAD" HEAD -- 'update_database/*.sql' | sort
   ```
   - Jika **ADA** file SQL yang keluar, jalankan satu per satu secara berurutan (urutan output di atas) ke database `mexc_scanner`:
     ```bash
     mysql --defaults-extra-file=/home/mustbecrazy/.my.cnf mexc_scanner < <file.sql>
     ```
     (atau `sudo mysql mexc_scanner < <file.sql>` sesuai setup VPS). Jika satu file error → BERHENTI, jangan restart; laporkan file & errornya beserta path backup dari langkah 2 (atau keterangan bahwa backup dilewati).
   - Jika **TIDAK ADA** file SQL baru/berubah, lewati langkah update database.

5. Restart service:
   ```bash
   sudo systemctl restart mexc-scanner
   ```

6. Verifikasi:
   ```bash
   sudo systemctl status mexc-scanner --no-pager
   journalctl -u mexc-scanner -n 20 --no-pager
   ```
   Pastikan service berjalan normal tanpa error.
   Jika `docs/HANDOVER.md` mencantumkan nilai setting yang harus dicek setelah migrasi terbaru, tampilkan nilai `app_settings` tersebut (hanya baca) dan bandingkan.

7. LAPORAN WAJIB (semua poin harus ada):
   - Jawaban pertanyaan backup (langkah 0). Jika backup dibuat: path & ukuran file, hasil verifikasi (`gzip -t`, header dump), dan izin file (harus 600). Jika dilewati: tulis "backup dilewati atas permintaan user" (dan jawaban konfirmasi migrasi tanpa backup, jika ada)
   - Commit hash sebelum (`OLD_HEAD`) dan sesudah pull (`git rev-parse HEAD`)
   - Daftar file SQL di `update_database/` yang dijalankan beserta hasilnya (atau keterangan bahwa tidak ada update database)
   - Status service setelah restart + ringkasan error di journal (jika ada)
