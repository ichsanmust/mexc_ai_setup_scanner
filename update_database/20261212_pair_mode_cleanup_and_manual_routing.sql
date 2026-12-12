-- ====================================================================
-- Update Database: Sederhanakan Mode Pemilihan Pair + Routing AI Pair Manual
-- Tanggal : 2026-12-12
-- Mode yang tersisa: AI_AUTOPILOT (opsional + Hybrid Event Radar) dan CUSTOM (Pilih Pair Manual).
--   * AI_EVENT_DRIVEN  -> AI_AUTOPILOT + autopilot_event_radar_enabled = true
--   * TOP_N / AUTO     -> AI_AUTOPILOT
-- Juga mendaftarkan setting baru (tidak menimpa nilai yang sudah ada):
--   manual_ai_routing, btc_alignment_mode, btc_alignment_neutral_min_confidence, tp_max_rr
-- Aman dijalankan berulang (idempotent)
-- ====================================================================

USE `mexc_scanner`;

-- 1) Mode Event Radar mandiri dilebur ke Autopilot + Hybrid Radar
INSERT INTO `app_settings` (`key`, `value`, `description`)
SELECT 'autopilot_event_radar_enabled', 'true', 'Aktifkan AI Event Radar (Hybrid 24/7) di atas AI Hunter + Autopilot'
FROM `app_settings`
WHERE `key` = 'pair_selection_mode' AND `value` = 'AI_EVENT_DRIVEN'
ON DUPLICATE KEY UPDATE `value` = 'true';

-- 2) Mode lama dipetakan ke AI_AUTOPILOT
UPDATE `app_settings`
SET `value` = 'AI_AUTOPILOT'
WHERE `key` = 'pair_selection_mode' AND `value` IN ('TOP_N', 'AUTO', 'AI_EVENT_DRIVEN');

UPDATE `app_settings`
SET `description` = 'Mode pemilihan pair saat scan: AI_AUTOPILOT (AI Hunter + Autopilot, opsional Hybrid Event Radar) atau CUSTOM (Pilih Pair Manual)'
WHERE `key` = 'pair_selection_mode';

-- 3) Setting baru (default aman, tidak menimpa nilai existing)
INSERT IGNORE INTO `app_settings` (`key`, `value`, `description`) VALUES
('manual_ai_routing', 'true', 'Pair Manual: skor Stage-1 (0 token) + 1x triage AI, tiap pair dianalisa dengan 1 strategi terbaik (false = semua strategi aktif)'),
('btc_alignment_mode', 'SOFT', 'Filter Searah BTC HTF di validator: OFF / SOFT / STRICT'),
('btc_alignment_neutral_min_confidence', '85', 'Mode SOFT: min confidence saat BTC HTF netral (MIXED/FLAT_RANGING)'),
('tp_max_rr', '2.0', 'Batas TP maksimal dalam R (TP ditarik ke max(min R:R strategi, nilai ini); 0 = nonaktif)');
