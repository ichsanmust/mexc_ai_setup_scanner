-- ====================================================================
-- Update Database: Tuning setting Scanner hasil replay data VPS 4-12 Des 2026
-- Tanggal : 2026-12-12
-- Dasar   : README §9 "Replay Manajemen Posisi" (candle MEXC, dicek silang Gate.io)
-- Jalankan SETELAH 20261212_btc_reversal_gate_threshold.sql
--
-- Nilai di bawah SENGAJA menimpa nilai lama (keputusan tuning, bukan default):
--   invalidation_check_enabled  -> true  : WARNING BTC Reversal & level SL hanya muncul jika checker jalan (0 token AI)
--   btc_reversal_pct_threshold  -> 1.5   : ALARM terbaik (tutup posisi saat BTC berbalik melawan: ~+8.9R / 22 trade)
--   bep_suggest_tp_pct          -> 0     : saran SL->BEP dimatikan (memindah SL ke BEP selalu menurunkan hasil)
--                                          catatan: auto TP50 order MEXC tetap memakai 50% jika dipilih
--   max_active_same_direction   -> 12    : >12 setup searah = 0 TP di kedua sumber data
--   sl_cooldown_minutes         -> 120   : setup ulang simbol sama < 4 jam PF 0.47-0.55
--   autopilot_event_radar_enabled -> true : Hybrid Event Radar ikut aktif bersama AI Hunter + Autopilot
-- Tidak menyentuh: mexc_base_url, pair_selection_mode, selected_pairs, kredensial, automation_config.
-- Aman dijalankan berulang (idempotent)
-- ====================================================================

USE `mexc_scanner`;
SET NAMES utf8mb4;

INSERT INTO `app_settings` (`key`, `value`, `description`) VALUES
('invalidation_check_enabled', 'true', 'Aktifkan pengecekan invalidasi setup otomatis (deterministik, 0 token AI)'),
('btc_reversal_pct_threshold', '1.5', 'Ambang ALARM BTC Intraday Reversal (persen 15m-1H, 0.3-5.0): Telegram, banner, WARNING setup/posisi berlawanan'),
('bep_suggest_tp_pct', '0', 'Saran SL->BEP saat harga mencapai X% menuju TP (0 = nonaktif; replay: BEP menurunkan hasil)'),
('max_active_same_direction', '12', 'Maks simbol aktif bersamaan pada arah yang sama (0 = tanpa batas)'),
('sl_cooldown_minutes', '120', 'Jeda (menit) setup baru pada simbol yang baru kena SL / cut loss (0 = nonaktif)')
ON DUPLICATE KEY UPDATE `value` = VALUES(`value`);

-- AI Event Radar Hybrid 24/7 bersama AI Hunter + Autopilot (keputusan user 2026-12-12).
-- Radar hanya aktif jika pair_selection_mode = AI_AUTOPILOT; menambah panggilan LLM saat ada anomali market.
INSERT INTO `app_settings` (`key`, `value`, `description`) VALUES
('autopilot_event_radar_enabled', 'true', 'Aktifkan AI Event Radar Hybrid 24/7 bersama mode AI Hunter + Autopilot')
ON DUPLICATE KEY UPDATE `value` = VALUES(`value`);
