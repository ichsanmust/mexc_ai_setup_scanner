-- ====================================================================
-- Update Database: Hapus setting "Saran SL->BEP (% to TP)"
-- Tanggal : 2026-12-13
-- Dasar   : README §9 "Replay Manajemen Posisi" — memindah SL ke BEP tanpa partial selalu
--           menurunkan hasil (+19.2R -> +6.5 s/d +15.2R). Setting sudah 0 sejak
--           20261212_scanner_tuning_from_replay.sql; kini dihapus dari aplikasi.
--
-- Efek:
--   - Key `bep_suggest_tp_pct` tidak dibaca lagi oleh aplikasi (aman dihapus).
--   - Opsi order manual "Auto Partial TP 50% + BEP" selalu memakai 50% menuju TP.
--   - Opsi order manual "Auto SL->BEP saja" (SL_BEP_ONLY) tidak bisa dipilih lagi untuk
--     order baru; order lama dengan mode itu tetap dipantau tracker sampai selesai.
--   - Pencatatan `trade_setups.tp50_hit_at` tetap ada (data netral untuk analisa).
-- Tidak ada perubahan skema. Urutan bebas.
-- ====================================================================

DELETE FROM app_settings WHERE `key` = 'bep_suggest_tp_pct';
