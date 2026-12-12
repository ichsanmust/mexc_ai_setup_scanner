-- ====================================================================
-- Update Database: Metrik Paper Shadow (Go/No-Go dalam R, token LLM, periode paper)
-- Tanggal : 2026-12-12
-- 1. ai_decision_logs.prompt_tokens / completion_tokens: token tiap panggilan LLM Entry Agent &
--    Position Manager (NULL untuk keputusan deterministik). Dipakai panel "Kesiapan Paper Shadow".
-- 2. app_settings `automation_paper_epoch`: awal periode paper untuk Go/No-Go, dimulai 2026-12-12
--    00:00 UTC (aturan scanner baru + Guardrail Anti-BEP + setting risk 20261212_automation_risk_tuning).
--    Histori paper lama TIDAK dihapus; bisa diubah dari tombol "Mulai Periode Baru" di /automation.
-- Tidak menyentuh mode, enabled, kill switch, maupun setting LIVE.
-- Aman dijalankan berulang (idempotent)
-- ====================================================================

USE `mexc_scanner`;
SET NAMES utf8mb4;

SET @col_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ai_decision_logs' AND COLUMN_NAME = 'prompt_tokens'
);
SET @ddl := IF(@col_exists = 0,
  'ALTER TABLE `ai_decision_logs` ADD COLUMN `prompt_tokens` INT NULL AFTER `idempotency_key`',
  'SELECT 1');
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

SET @col_exists := (
  SELECT COUNT(*) FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ai_decision_logs' AND COLUMN_NAME = 'completion_tokens'
);
SET @ddl := IF(@col_exists = 0,
  'ALTER TABLE `ai_decision_logs` ADD COLUMN `completion_tokens` INT NULL AFTER `prompt_tokens`',
  'SELECT 1');
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- Periode paper: hanya dibuat bila belum ada (tidak menimpa periode yang sudah diatur dari UI)
INSERT INTO `app_settings` (`key`, `value`, `description`, `updated_at`)
SELECT 'automation_paper_epoch',
       '{"start": "2026-12-12T00:00:00", "note": "Aturan scanner baru + Guardrail Anti-BEP + risk 1%", "set_at": "2026-12-12T00:00:00"}',
       'Awal periode paper AI Automation untuk Go/No-Go (UTC)',
       UTC_TIMESTAMP()
FROM DUAL
WHERE NOT EXISTS (SELECT 1 FROM `app_settings` WHERE `key` = 'automation_paper_epoch');
