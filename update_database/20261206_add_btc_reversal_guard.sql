-- ====================================================================
-- Update Database: Tambah setting BTC Intraday Reversal Radar & Hybrid BTC Market Mover
-- Tanggal : 2026-12-06
-- Aman dijalankan berulang (idempotent via INSERT IGNORE)
-- ====================================================================

USE `mexc_scanner`;

INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
(
  'btc_reversal_guard_enabled',
  'true',
  'Aktifkan BTC Intraday Reversal Radar & Gate (alert Telegram/dashboard, WARNING invalidation Auto/AI, & tahan setup baru melawan balik arah BTC)'
),
(
  'btc_reversal_pct_threshold',
  '1.0',
  'Ambang pergerakan cepat BTC_USDT dalam 15m-1H (persen, 0.3-5.0) untuk memicu BTC Intraday Reversal Radar & Gate'
),
(
  'btc_mover_auto_interval_minutes',
  '15',
  'Interval refresh otomatis laporan BTC Market Mover di background dalam menit (0 = manual saja, 0 token AI)'
);
