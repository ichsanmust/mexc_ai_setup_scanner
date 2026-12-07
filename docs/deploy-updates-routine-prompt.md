# Deploy & Update Routine Prompt (VPS)

Tolong update kode (dan database jika ada migrasi baru) di folder ini dengan langkah berikut:

1. Masuk ke folder project dan simpan commit hash sebelum pull:
   ```bash
   cd /home/mustbecrazy/experiment/mexc-ai-setup-scanner
   OLD_HEAD=$(git rev-parse HEAD)
   ```

2. Pull kode terbaru & install dependency:
   ```bash
   git pull && .venv/bin/pip install -r requirements.txt
   ```

3. Cek apakah ada file SQL baru atau berubah di folder `update_database/` antara `$OLD_HEAD` dan `HEAD`:
   ```bash
   git diff --name-only "$OLD_HEAD" HEAD -- 'update_database/*.sql' | sort
   ```
   - Jika **ADA** file SQL yang keluar, jalankan satu per satu secara berurutan ke database `mexc_scanner` (pakai kredensial MySQL dari `.env` atau `sudo mysql mexc_scanner < <file.sql>` sesuai setup VPS).
   - Jika **TIDAK ADA** file SQL baru/berubah, lewati langkah update database.

4. Restart service:
   ```bash
   sudo systemctl restart mexc-scanner
   ```

5. Verifikasi & laporan:
   Setelah selesai, cek:
   ```bash
   sudo systemctl status mexc-scanner --no-pager
   journalctl -u mexc-scanner -n 20 --no-pager
   ```
   Pastikan service berjalan normal tanpa error, lalu laporkan:
   - Commit hash terbaru yang aktif
   - Daftar file SQL di `update_database/` yang dijalankan (atau keterangan bahwa tidak ada update database).
