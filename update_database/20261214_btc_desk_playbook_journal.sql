-- ====================================================================
-- Update Database: BTC Desk tahap B2 — Detektor Playbook (mode sinyal) + jurnal kandidat
-- Tanggal : 2026-12-14
-- Desain  : docs/btc_desk_plan.md (bagian 3.2, 7, 7.2)
--
-- 1. Tabel `btc_replay_runs`: satu run replay historis (in-sample / out-of-sample) + ringkasan statistik.
-- 2. Tabel `btc_playbook_candidates`: kandidat P1 Sweep & Reclaim, P2 Trend Pullback, P3 Squeeze
--    Breakout & Retest beserta entry/SL/target dan hasilnya di atas kertas (source LIVE atau REPLAY).
-- 3. Setting `btc_playbook_detector_enabled` = true: loop detektor tiap candle 5m (hanya bila scheduler aktif).
--
-- Tanpa order, tanpa AI. Tidak menyentuh data scanner alt, paper, maupun LIVE.
-- Tabel juga dibuat otomatis saat aplikasi start (create_all); file ini untuk pencatatan & VPS.
-- Aman dijalankan berulang (idempotent).
-- ====================================================================

USE `mexc_scanner`;

CREATE TABLE IF NOT EXISTS `btc_replay_runs` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `sample` VARCHAR(8) NOT NULL,
  `period_start` DATETIME NOT NULL,
  `period_end` DATETIME NOT NULL,
  `param_version` VARCHAR(16) NOT NULL,
  `params` JSON NULL,
  `summary` JSON NULL,
  `candidate_count` INT NOT NULL DEFAULT 0,
  `notes` VARCHAR(255) NULL,
  `created_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_btc_replay_runs_sample` (`sample`),
  KEY `ix_btc_replay_runs_param_version` (`param_version`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `btc_playbook_candidates` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `source` VARCHAR(8) NOT NULL,
  `replay_run_id` BIGINT NULL,
  `sample` VARCHAR(8) NOT NULL,
  `param_version` VARCHAR(16) NOT NULL,
  `playbook` VARCHAR(4) NOT NULL,
  `side` VARCHAR(8) NOT NULL,
  `detected_at` DATETIME NOT NULL,
  `regime` VARCHAR(16) NULL,
  `session_key` VARCHAR(16) NULL,
  `level_key` VARCHAR(24) NULL,
  `dedupe_key` VARCHAR(64) NOT NULL,
  `entry` DECIMAL(20,2) NOT NULL,
  `sl` DECIMAL(20,2) NOT NULL,
  `tp1` DECIMAL(20,2) NULL,
  `tp2` DECIMAL(20,2) NULL,
  `sl_pct` DECIMAL(8,3) NULL,
  `rr_planned` DECIMAL(8,2) NULL,
  `status` VARCHAR(8) NOT NULL DEFAULT 'PENDING',
  `outcome` VARCHAR(12) NULL,
  `exit_price` DECIMAL(20,2) NULL,
  `exit_at` DATETIME NULL,
  `r_net` DECIMAL(8,3) NULL,
  `mfe_r` DECIMAL(8,3) NULL,
  `mae_r` DECIMAL(8,3) NULL,
  `bars_held` INT NULL,
  `reason` VARCHAR(255) NULL,
  `payload` JSON NULL,
  `created_at` DATETIME NOT NULL,
  `updated_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_btc_playbook_candidates_dedupe` (`source`, `replay_run_id`, `dedupe_key`),
  KEY `ix_btc_playbook_candidates_source` (`source`),
  KEY `ix_btc_playbook_candidates_replay_run_id` (`replay_run_id`),
  KEY `ix_btc_playbook_candidates_playbook` (`playbook`),
  KEY `ix_btc_playbook_candidates_detected_at` (`detected_at`),
  KEY `ix_btc_playbook_candidates_status` (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
(
  'btc_playbook_detector_enabled',
  'true',
  'BTC Desk B2: catat kandidat playbook P1-P3 tiap candle 5m ke jurnal (tanpa order, tanpa AI)'
);
