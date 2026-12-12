-- ====================================================================
-- Update Database: Tuning Hard Risk Engine AI Automation (mode PAPER) dari analisa paper 7-11 Des 2026
-- Tanggal : 2026-12-12
-- Dasar   : README §9 "Analisa AI Automation (Paper 7-11 Des 2026)" (replay candle MEXC, dicek silang Gate.io)
-- Urutan  : bebas (hanya menimpa nilai baris automation_config, tanpa perubahan skema)
--
-- Nilai di bawah SENGAJA menimpa nilai lama (keputusan tuning, bukan default):
--   max_risk_per_trade_pct      3.00 -> 1.00 : replay setup yang di-APPROVE (57 trade, TP <= 2R): max drawdown
--                                              40% pada risk 3% vs 15% pada risk 1%; win rate & R tidak berubah
--   max_daily_loss_pct         20.00 -> 5.00 : 20% tidak pernah tersentuh (hari terburuk ±-1.3%); 5% = 5 SL penuh
--                                              pada risk 1% sebelum auto-entry di-pause sampai 00:00 UTC
--   symbol_sl_cooldown_minutes    60 -> 120  : disamakan dengan scanner (sl_cooldown_minutes = 120;
--                                              setup ulang simbol sama < 4 jam PF 0.47-0.55)
-- Tidak menyentuh: mode, enabled, kill switch, losing_streak_limit, max_open_positions, max_same_direction,
-- model per peran, saldo/fee/leverage paper. Mode LIVE tetap terkunci (LIVE_EXECUTION_LOCKED).
-- Aman dijalankan berulang (idempotent)
-- ====================================================================

USE `mexc_scanner`;
SET NAMES utf8mb4;

UPDATE `automation_config`
SET `max_risk_per_trade_pct` = 1.00,
    `max_daily_loss_pct` = 5.00,
    `symbol_sl_cooldown_minutes` = 120,
    `updated_at` = UTC_TIMESTAMP()
WHERE `id` = 1;
