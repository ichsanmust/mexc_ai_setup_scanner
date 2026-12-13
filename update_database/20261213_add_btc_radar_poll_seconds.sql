-- ====================================================================
-- Update Database: Tambah setting interval BTC Intraday Reversal Radar
-- Tanggal : 2026-12-13
-- Sebelumnya interval loop BTC Radar hardcode 60 detik (app/web/dashboard.py).
-- Rentang 15-300 detik, default 60 (perilaku lama). 0 token AI; tiap putaran = 2 kline BTC + 1 all-tickers MEXC publik.
-- Aman dijalankan berulang (idempotent via INSERT IGNORE). Tidak ada perubahan skema.
-- ====================================================================

USE `mexc_scanner`;

INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
(
  'btc_radar_poll_seconds',
  '60',
  'Interval cek BTC Intraday Reversal Radar di background dalam detik (15-300, 0 token AI)'
);
