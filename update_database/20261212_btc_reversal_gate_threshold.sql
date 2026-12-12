-- ====================================================================
-- Update Database: Ambang terpisah BTC Intraday Reversal (Gate vs Alarm)
-- Tanggal : 2026-12-12
-- btc_reversal_pct_threshold      = ALARM (Telegram, banner, WARNING setup/posisi berlawanan BTC)
-- btc_reversal_gate_pct_threshold = GATE validator (tahan setup baru melawan arus balik BTC)
-- Replay 4-12 Des 2026 (setup searah BTC HTF): gate terbaik 1.0%, alarm terbaik 1.5-2.0%.
-- Nilai alarm yang sudah ada TIDAK diubah; hanya menambah key gate (default 1.0).
-- Aman dijalankan berulang (idempotent)
-- ====================================================================

USE `mexc_scanner`;
SET NAMES utf8mb4;

INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
('btc_reversal_gate_pct_threshold', '1.0', 'Ambang GATE BTC Intraday Reversal (persen, 0.3-5.0): tahan setup baru yang melawan arus balik BTC');

UPDATE `app_settings`
SET `description` = 'Ambang ALARM BTC Intraday Reversal (persen 15m-1H, 0.3-5.0): Telegram, banner, WARNING setup/posisi berlawanan'
WHERE `key` = 'btc_reversal_pct_threshold';
