-- ====================================================================
-- Update Database: Tambah tabel spot_transactions untuk Spot DCA Tracker (Indodax IDR)
-- Tanggal : 2026-12-07
-- Aman dijalankan berulang (idempotent via CREATE TABLE IF NOT EXISTS)
-- ====================================================================

USE `mexc_scanner`;

CREATE TABLE IF NOT EXISTS `spot_transactions` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `user_id` INT NULL,
  `symbol` VARCHAR(24) NOT NULL,
  `base_asset` VARCHAR(16) NOT NULL,
  `quote_asset` VARCHAR(16) NOT NULL DEFAULT 'IDR',
  `side` VARCHAR(8) NOT NULL,
  `executed_at` DATETIME NOT NULL,
  `price_idr` DECIMAL(24, 4) NOT NULL,
  `quantity` DECIMAL(24, 10) NOT NULL,
  `total_idr` DECIMAL(24, 2) NOT NULL,
  `fee_idr` DECIMAL(20, 2) NOT NULL DEFAULT 0.00,
  `exchange` VARCHAR(32) NOT NULL DEFAULT 'INDODAX',
  `notes` TEXT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_spot_transactions_user_id` (`user_id`),
  KEY `idx_spot_transactions_symbol` (`symbol`),
  KEY `idx_spot_transactions_base_asset` (`base_asset`),
  KEY `idx_spot_transactions_executed_at` (`executed_at`),
  KEY `idx_spot_tx_symbol_executed` (`symbol`, `executed_at`),
  CONSTRAINT `fk_spot_transactions_user_id`
    FOREIGN KEY (`user_id`) REFERENCES `users` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
