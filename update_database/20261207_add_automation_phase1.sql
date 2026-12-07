-- ====================================================================
-- Update Database: Automation Phase 1 (Config, AI Decision Audit Log, Risk Circuit Events)
-- Tanggal : 2026-12-07
-- Aman dijalankan berulang (idempotent via CREATE TABLE IF NOT EXISTS & INSERT IGNORE)
-- ====================================================================

USE `mexc_scanner`;

CREATE TABLE IF NOT EXISTS `automation_config` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `enabled` TINYINT(1) NOT NULL DEFAULT 0,
  `mode` VARCHAR(16) NOT NULL DEFAULT 'OFF',
  `kill_switch_active` TINYINT(1) NOT NULL DEFAULT 0,
  `kill_switch_reason` VARCHAR(255) NULL,
  `kill_switch_triggered_at` DATETIME NULL,
  `max_open_positions` INT NOT NULL DEFAULT 3,
  `max_same_direction` INT NOT NULL DEFAULT 2,
  `max_daily_loss_pct` DECIMAL(6, 2) NOT NULL DEFAULT 3.00,
  `max_risk_per_trade_pct` DECIMAL(6, 2) NOT NULL DEFAULT 1.00,
  `max_spread_pct` DECIMAL(6, 4) NOT NULL DEFAULT 0.1500,
  `losing_streak_limit` INT NOT NULL DEFAULT 3,
  `cooldown_minutes` INT NOT NULL DEFAULT 240,
  `symbol_sl_cooldown_minutes` INT NOT NULL DEFAULT 90,
  `min_entry_confidence` INT NOT NULL DEFAULT 75,
  `min_hold_minutes` INT NOT NULL DEFAULT 15,
  `position_action_cooldown_minutes` INT NOT NULL DEFAULT 10,
  `entry_agent_model_id` VARCHAR(150) NULL,
  `position_manager_model_id` VARCHAR(150) NULL,
  `position_manager_routine_model_id` VARCHAR(150) NULL,
  `updated_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT IGNORE INTO `automation_config` (`id`, `enabled`, `mode`) VALUES (1, 0, 'OFF');

CREATE TABLE IF NOT EXISTS `ai_decision_logs` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `decision_type` VARCHAR(24) NOT NULL,
  `symbol` VARCHAR(32) NOT NULL,
  `setup_id` BIGINT NULL,
  `position_id` VARCHAR(64) NULL,
  `mode` VARCHAR(16) NOT NULL DEFAULT 'OFF',
  `provider_used` VARCHAR(32) NULL,
  `model_used` VARCHAR(150) NULL,
  `input_snapshot_json` JSON NULL,
  `ai_action` VARCHAR(24) NOT NULL,
  `confidence` DECIMAL(5, 2) NULL,
  `position_size_multiplier` DECIMAL(5, 3) NULL,
  `reasoning` TEXT NULL,
  `key_risks_json` JSON NULL,
  `risk_check_passed` TINYINT(1) NOT NULL DEFAULT 0,
  `risk_reject_reason` VARCHAR(255) NULL,
  `execution_status` VARCHAR(24) NOT NULL DEFAULT 'SKIPPED',
  `idempotency_key` VARCHAR(64) NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_ai_decision_logs_decision_type` (`decision_type`),
  KEY `idx_ai_decision_logs_symbol` (`symbol`),
  KEY `idx_ai_decision_logs_setup_id` (`setup_id`),
  KEY `idx_ai_decision_logs_position_id` (`position_id`),
  KEY `idx_ai_decision_logs_execution_status` (`execution_status`),
  KEY `idx_ai_decision_logs_idempotency_key` (`idempotency_key`),
  KEY `idx_ai_decision_logs_created_at` (`created_at`),
  KEY `idx_ai_decision_logs_type_created` (`decision_type`, `created_at`),
  KEY `idx_ai_decision_logs_symbol_created` (`symbol`, `created_at`),
  CONSTRAINT `fk_ai_decision_logs_setup_id`
    FOREIGN KEY (`setup_id`) REFERENCES `trade_setups` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `risk_circuit_events` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `event_type` VARCHAR(32) NOT NULL,
  `trigger_value` DECIMAL(14, 4) NULL,
  `threshold_value` DECIMAL(14, 4) NULL,
  `paused_until` DATETIME NULL,
  `resolved_at` DATETIME NULL,
  `notes` TEXT NULL,
  `created_at` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_risk_circuit_events_event_type` (`event_type`),
  KEY `idx_risk_circuit_events_paused_until` (`paused_until`),
  KEY `idx_risk_circuit_events_resolved_at` (`resolved_at`),
  KEY `idx_risk_circuit_events_created_at` (`created_at`),
  KEY `idx_risk_circuit_active` (`event_type`, `resolved_at`, `paused_until`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
