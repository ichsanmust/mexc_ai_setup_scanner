-- ====================================================================
-- Update Database: Seed data transaksi Spot real (12 transaksi BTCIDR)
-- Tanggal : 2026-12-07
-- Aman dijalankan berulang di VPS (idempotent via WHERE NOT EXISTS)
-- ====================================================================

USE `mexc_scanner`;

SET @spot_uid := (SELECT `id` FROM `users` ORDER BY `id` ASC LIMIT 1);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-15 02:02:00', 1174983000.0000, 0.0042539552, 4998325.00, 10252.00, 'INDODAX', 'DCA on DCL'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-15 02:02:00' AND `total_idr`=4998325.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-20 06:01:00', 1130680000.0000, 0.0008587938, 971021.00, 1022.00, 'INDODAX', 'DCA on DCL'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-20 06:01:00' AND `total_idr`=971021.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-20 06:01:00', 1136200000.0000, 0.0035401505, 4022319.00, 8250.00, 'INDODAX', 'DCA on DCL'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-20 06:01:00' AND `total_idr`=4022319.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-21 00:40:00', 1086657000.0000, 0.0009138118, 993000.00, 2035.00, 'INDODAX', 'DCA'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-21 00:40:00' AND `total_idr`=993000.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-21 03:47:00', 1048442000.0000, 0.0009461754, 992010.00, 1044.00, 'INDODAX', 'DCA'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-21 03:47:00' AND `total_idr`=992010.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'SELL', '2026-11-21 13:41:00', 1110085754.0000, 0.0018080099, 2007046.00, 8333.00, 'INDODAX', 'TP Sebagian'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='SELL' AND `executed_at`='2026-11-21 13:41:00' AND `total_idr`=2007046.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-25 07:44:00', 1078955000.0000, 0.0018533627, 1999695.00, 4211.00, 'INDODAX', 'Low Ranging'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-25 07:44:00' AND `total_idr`=1999695.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-25 14:54:00', 1063374000.0000, 0.0009403991, 999996.00, 2105.00, 'INDODAX', 'Low Ranging'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-25 14:54:00' AND `total_idr`=999996.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-27 14:54:00', 1096830000.0000, 0.0009117083, 999989.00, 2105.00, 'INDODAX', 'Low Ranging'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-27 14:54:00' AND `total_idr`=999989.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-11-27 15:08:00', 1090500000.0000, 0.0009109179, 993356.00, 2092.00, 'INDODAX', 'Low Ranging'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-11-27 15:08:00' AND `total_idr`=993356.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-12-03 05:32:00', 1068610000.0000, 0.0046774118, 4998329.00, 10528.00, 'INDODAX', 'DCA on Retest DCL'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-12-03 05:32:00' AND `total_idr`=4998329.00
);

INSERT INTO `spot_transactions` (`user_id`, `symbol`, `base_asset`, `quote_asset`, `side`, `executed_at`, `price_idr`, `quantity`, `total_idr`, `fee_idr`, `exchange`, `notes`)
SELECT @spot_uid, 'BTCIDR', 'BTC', 'IDR', 'BUY', '2026-12-04 21:21:00', 897966000.0000, 0.0111344238, 9998334.00, 21061.00, 'INDODAX', 'DCA on Deep'
FROM DUAL WHERE NOT EXISTS (
  SELECT 1 FROM `spot_transactions` WHERE `symbol`='BTCIDR' AND `side`='BUY' AND `executed_at`='2026-12-04 21:21:00' AND `total_idr`=9998334.00
);
