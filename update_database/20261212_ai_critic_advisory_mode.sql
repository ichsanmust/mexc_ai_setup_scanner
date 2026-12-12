-- ====================================================================
-- Update Database: AI Critic (Tahap 2) — mode SARAN / BLOKIR
-- Tanggal : 2026-12-12
-- Dasar   : analisa data VPS — 65% penolakan Critic lama sudah tercakup Filter Searah BTC,
--           ~30% jawaban Critic terpotong (fail-open). Critic kini jalan SETELAH validator
--           dengan level final, dan default-nya SARAN (setup tetap disimpan + label risiko).
-- Tidak mengubah ai_critic_enabled (ON/OFF tetap pilihan user).
-- Aman dijalankan berulang (idempotent)
-- ====================================================================

USE `mexc_scanner`;
SET NAMES utf8mb4;

INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
('ai_critic_mode', 'ADVISORY', 'Mode Critic: ADVISORY (setup tetap disimpan + label risiko) / BLOCK (setup ditolak bila Critic REJECT)');

UPDATE `app_settings`
SET `description` = 'Aktifkan verifikasi AI tahap ke-2 (Devil''s Advocate / Critic) khusus kandidat yang lolos validator'
WHERE `key` = 'ai_critic_enabled';
