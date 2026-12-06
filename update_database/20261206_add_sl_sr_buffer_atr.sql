-- ====================================================================
-- Update Database: Tambah setting SL S/R Wick Buffer (sl_sr_buffer_atr)
-- Tanggal : 2026-12-06
-- Aman dijalankan berulang (idempotent via INSERT IGNORE)
-- ====================================================================

USE `mexc_scanner`;

INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
(
  'sl_sr_buffer_atr',
  '0.4',
  'Auto-pad buffer SL (kelipatan ATR14 LTF, 0-2.0) di luar S/R atau ujung wick jika SL dari AI menempel terlalu mepet (0 = nonaktif)'
);
