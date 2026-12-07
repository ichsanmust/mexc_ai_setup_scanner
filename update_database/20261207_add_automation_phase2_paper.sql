-- ====================================================================
-- Update Database: Automation Phase 2 (Paper / Shadow Trading Engine)
-- Tanggal : 2026-12-07
-- Aman dijalankan berulang (idempotent via CREATE TABLE IF NOT EXISTS)
-- ====================================================================

USE `mexc_scanner`;

-- Tambah parameter Paper Trading di automation_config jika belum ada
ALTER TABLE `automation_config`
  ADD COLUMN IF NOT EXISTS `position_manager_poll_seconds` INT NOT NULL DEFAULT 60,
  ADD COLUMN IF NOT EXISTS `paper_initial_balance_usdt` DECIMAL(20, 2) NOT NULL DEFAULT 1000.00,
  ADD COLUMN IF NOT EXISTS `paper_maker_fee_pct` DECIMAL(6, 4) NOT NULL DEFAULT 0.0000,
  ADD COLUMN IF NOT EXISTS `paper_taker_fee_pct` DECIMAL(6, 4) NOT NULL DEFAULT 0.0200,
  ADD COLUMN IF NOT EXISTS `paper_slippage_pct` DECIMAL(6, 4) NOT NULL DEFAULT 0.0300,
  ADD COLUMN IF NOT EXISTS `paper_default_leverage` INT NOT NULL DEFAULT 5;

CREATE TABLE IF NOT EXISTS `paper_positions` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `setup_id` BIGINT NULL,
  `idempotency_key` VARCHAR(64) NULL,
  `symbol` VARCHAR(32) NOT NULL,
  `direction` VARCHAR(8) NOT NULL,
  `entry_type` VARCHAR(16) NOT NULL DEFAULT 'LIMIT',
  `leverage` INT NOT NULL DEFAULT 5,
  `initial_qty` DECIMAL(24, 8) NOT NULL,
  `remaining_qty` DECIMAL(24, 8) NOT NULL,
  `margin_usdt` DECIMAL(20, 8) NOT NULL,
  `risk_usdt` DECIMAL(20, 8) NOT NULL,
  `requested_entry_price` DECIMAL(20, 8) NOT NULL,
  `avg_entry_price` DECIMAL(20, 8) NULL,
  `stop_loss` DECIMAL(20, 8) NOT NULL,
  `initial_stop_loss` DECIMAL(20, 8) NOT NULL,
  `take_profit` DECIMAL(20, 8) NOT NULL,
  `last_mark_price` DECIMAL(20, 8) NULL,
  `unrealized_pnl_usdt` DECIMAL(20, 8) NOT NULL DEFAULT 0.00000000,
  `realized_pnl_usdt` DECIMAL(20, 8) NOT NULL DEFAULT 0.00000000,
  `total_fee_usdt` DECIMAL(20, 8) NOT NULL DEFAULT 0.00000000,
  `status` VARCHAR(24) NOT NULL DEFAULT 'PENDING',
  `close_reason` VARCHAR(32) NULL,
  `avg_close_price` DECIMAL(20, 8) NULL,
  `opened_at` DATETIME NULL,
  `last_action_at` DATETIME NULL,
  `closed_at` DATETIME NULL,
  `notes` TEXT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_paper_positions_idempotency_key` (`idempotency_key`),
  KEY `idx_paper_positions_setup_id` (`setup_id`),
  KEY `idx_paper_positions_symbol` (`symbol`),
  KEY `idx_paper_positions_status` (`status`),
  KEY `idx_paper_positions_closed_at` (`closed_at`),
  KEY `idx_paper_positions_created_at` (`created_at`),
  KEY `idx_paper_positions_symbol_status` (`symbol`, `status`),
  CONSTRAINT `fk_paper_positions_setup_id`
    FOREIGN KEY (`setup_id`) REFERENCES `trade_setups` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `paper_orders` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `position_id` BIGINT NOT NULL,
  `setup_id` BIGINT NULL,
  `idempotency_key` VARCHAR(64) NULL,
  `symbol` VARCHAR(32) NOT NULL,
  `action` VARCHAR(24) NOT NULL,
  `order_type` VARCHAR(16) NOT NULL DEFAULT 'MARKET',
  `side` VARCHAR(16) NOT NULL,
  `qty` DECIMAL(24, 8) NOT NULL DEFAULT 0.00000000,
  `requested_price` DECIMAL(20, 8) NULL,
  `fill_price` DECIMAL(20, 8) NULL,
  `slippage_pct` DECIMAL(8, 5) NOT NULL DEFAULT 0.00000,
  `fee_usdt` DECIMAL(20, 8) NOT NULL DEFAULT 0.00000000,
  `realized_pnl_usdt` DECIMAL(20, 8) NOT NULL DEFAULT 0.00000000,
  `status` VARCHAR(24) NOT NULL DEFAULT 'FILLED',
  `notes` TEXT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_paper_orders_idempotency_key` (`idempotency_key`),
  KEY `idx_paper_orders_position_id` (`position_id`),
  KEY `idx_paper_orders_setup_id` (`setup_id`),
  KEY `idx_paper_orders_symbol` (`symbol`),
  KEY `idx_paper_orders_status` (`status`),
  KEY `idx_paper_orders_created_at` (`created_at`),
  CONSTRAINT `fk_paper_orders_position_id`
    FOREIGN KEY (`position_id`) REFERENCES `paper_positions` (`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_paper_orders_setup_id`
    FOREIGN KEY (`setup_id`) REFERENCES `trade_setups` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
