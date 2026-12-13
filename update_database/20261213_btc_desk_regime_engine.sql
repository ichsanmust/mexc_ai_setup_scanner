-- ====================================================================
-- Update Database: BTC Desk tahap B1 — Regime Engine + Gerbang Regime BTC (mode bayangan)
-- Tanggal : 2026-12-13
-- Desain  : docs/btc_desk_plan.md (bagian 3.1, 6, 7)
--
-- 1. Tabel `btc_regime_snapshots`: snapshot kondisi BTC_USDT tiap candle 15m ditutup
--    (regime, bias, volatilitas, sesi, level kunci, funding, open interest). 0 token AI.
-- 2. Tabel `btc_gate_shadow_logs`: perbandingan filter BTC lama (F4/F6) vs Gerbang Regime BTC
--    untuk tiap setup alt LONG/SHORT. Hanya dicatat; tidak mengubah keputusan scanner.
-- 3. Setting `btc_filter_source` = LEGACY (default). REGIME membuat Gerbang Regime menggantikan
--    F4/F6 — JANGAN diubah di tengah epoch paper yang sedang berjalan.
--
-- Tabel juga dibuat otomatis saat aplikasi start (create_all); file ini untuk pencatatan & VPS.
-- Aman dijalankan berulang (idempotent). Tidak menyentuh data alt, paper, maupun LIVE.
-- ====================================================================

USE `mexc_scanner`;

CREATE TABLE IF NOT EXISTS `btc_regime_snapshots` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `computed_at` DATETIME NOT NULL,
  `price` DECIMAL(20,2) NULL,
  `regime` VARCHAR(16) NOT NULL,
  `bias` VARCHAR(16) NULL,
  `volatility_state` VARCHAR(16) NULL,
  `vol_percentile` DECIMAL(5,1) NULL,
  `session_key` VARCHAR(16) NULL,
  `funding_rate_pct` DECIMAL(10,5) NULL,
  `open_interest` DECIMAL(24,4) NULL,
  `payload` JSON NULL,
  `created_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_btc_regime_snapshots_computed_at` (`computed_at`),
  KEY `ix_btc_regime_snapshots_regime` (`regime`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS `btc_gate_shadow_logs` (
  `id` BIGINT NOT NULL AUTO_INCREMENT,
  `scan_run_id` BIGINT NULL,
  `symbol` VARCHAR(32) NOT NULL,
  `strategy_used` VARCHAR(64) NOT NULL,
  `decision` VARCHAR(8) NOT NULL,
  `confidence` INT NOT NULL DEFAULT 0,
  `legacy_verdict` VARCHAR(8) NOT NULL,
  `legacy_reason` VARCHAR(255) NULL,
  `regime_verdict` VARCHAR(8) NOT NULL,
  `regime_reason` VARCHAR(255) NULL,
  `regime` VARCHAR(16) NULL,
  `source_used` VARCHAR(8) NOT NULL DEFAULT 'LEGACY',
  `final_valid` TINYINT(1) NOT NULL DEFAULT 0,
  `final_reason` VARCHAR(255) NULL,
  `created_at` DATETIME NOT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_btc_gate_shadow_logs_scan_run_id` (`scan_run_id`),
  KEY `ix_btc_gate_shadow_logs_symbol` (`symbol`),
  KEY `ix_btc_gate_shadow_logs_created_at` (`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
(
  'btc_filter_source',
  'LEGACY',
  'Sumber filter BTC scanner alt: LEGACY (F4/F6 EMA bias) atau REGIME (Gerbang Regime BTC Desk)'
);
