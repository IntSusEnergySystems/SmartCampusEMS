DROP TABLE IF EXISTS `ems_alerts`;
CREATE TABLE `ems_alerts` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `site` varchar(8) NOT NULL,
  `alert_key` varchar(64) NOT NULL,
  `status` enum('active','resolved') NOT NULL DEFAULT 'active',
  `severity` varchar(16) NOT NULL DEFAULT 'warning',
  `message` varchar(512) NOT NULL,
  `detail` json DEFAULT NULL,
  `opened_at` datetime NOT NULL,
  `updated_at` datetime NOT NULL,
  `resolved_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_site_status` (`site`,`status`),
  KEY `idx_site_key_status` (`site`,`alert_key`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_channels`;
CREATE TABLE `ems_channels` (
  `id` int NOT NULL AUTO_INCREMENT,
  `device_dkey` varchar(40) NOT NULL,
  `ckey` varchar(40) NOT NULL,
  `label` varchar(120) DEFAULT NULL,
  `unit` varchar(16) DEFAULT NULL,
  `kind` varchar(16) DEFAULT NULL,
  `sign` varchar(32) DEFAULT NULL,
  `source` enum('migration','catalogue') NOT NULL DEFAULT 'migration',
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_dev_ckey` (`device_dkey`,`ckey`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_commands`;
CREATE TABLE `ems_commands` (
  `id` int NOT NULL AUTO_INCREMENT,
  `site` varchar(8) NOT NULL,
  `device` varchar(40) NOT NULL,
  `command` varchar(40) NOT NULL,
  `params` json DEFAULT NULL,
  `execute_at` datetime DEFAULT NULL,
  `status` enum('pending','sent','done','failed','cancelled') NOT NULL DEFAULT 'pending',
  `result` text,
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `sent_at` datetime DEFAULT NULL,
  `done_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_pending_execute` (`status`,`execute_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_daily_stats`;
CREATE TABLE `ems_daily_stats` (
  `device` varchar(40) NOT NULL,
  `day` date NOT NULL,
  `site` varchar(8) NOT NULL,
  `stats` json NOT NULL,
  `computed_at` datetime NOT NULL,
  PRIMARY KEY (`device`,`day`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_devices`;
CREATE TABLE `ems_devices` (
  `id` int NOT NULL AUTO_INCREMENT,
  `site` varchar(8) NOT NULL,
  `dkey` varchar(40) NOT NULL,
  `name` varchar(120) NOT NULL,
  `type` varchar(40) NOT NULL,
  `ip` varchar(64) DEFAULT NULL,
  `description` varchar(255) DEFAULT NULL,
  `active` tinyint(1) NOT NULL DEFAULT '1',
  `parent` varchar(40) DEFAULT NULL,
  `roles` json DEFAULT NULL,
  `catalogue_hash` char(64) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_site_dkey` (`site`,`dkey`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_latest`;
CREATE TABLE `ems_latest` (
  `site` varchar(8) NOT NULL,
  `device` varchar(40) NOT NULL,
  `channel` varchar(40) NOT NULL,
  `ts` datetime NOT NULL,
  `value` double DEFAULT NULL,
  PRIMARY KEY (`site`,`device`,`channel`),
  KEY `site` (`site`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_readings`;
CREATE TABLE `ems_readings` (
  `ts` datetime NOT NULL,
  `site` varchar(8) NOT NULL,
  `device` varchar(40) NOT NULL,
  `channel` varchar(40) NOT NULL,
  `value` double DEFAULT NULL,
  PRIMARY KEY (`ts`,`device`,`channel`),
  KEY `idx_dev_chan_ts` (`device`,`channel`,`ts`),
  KEY `idx_site_dev_chan_ts` (`site`,`device`,`channel`,`ts`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DELIMITER ;;
CREATE TRIGGER `ems_readings_ai` AFTER INSERT ON `ems_readings` FOR EACH ROW INSERT INTO ems_latest (site, device, channel, ts, value)
VALUES (NEW.site, NEW.device, NEW.channel, NEW.ts, NEW.value)
ON DUPLICATE KEY UPDATE
  ts    = IF(VALUES(ts) >= ts, VALUES(ts), ts),
  value = IF(VALUES(ts) >= ts, VALUES(value), value) ;;
DELIMITER ;
DELIMITER ;;
CREATE TRIGGER `ems_readings_au` AFTER UPDATE ON `ems_readings` FOR EACH ROW INSERT INTO ems_latest (site, device, channel, ts, value)
VALUES (NEW.site, NEW.device, NEW.channel, NEW.ts, NEW.value)
ON DUPLICATE KEY UPDATE
  ts    = IF(VALUES(ts) >= ts, VALUES(ts), ts),
  value = IF(VALUES(ts) >= ts, VALUES(value), value) ;;
DELIMITER ;
DROP TABLE IF EXISTS `ems_readings_15m`;
CREATE TABLE `ems_readings_15m` (
  `ts_bucket` datetime NOT NULL,
  `site` varchar(8) NOT NULL,
  `device` varchar(40) NOT NULL,
  `channel` varchar(40) NOT NULL,
  `avg_value` double DEFAULT NULL,
  `min_value` double DEFAULT NULL,
  `max_value` double DEFAULT NULL,
  `cnt` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`ts_bucket`,`device`,`channel`),
  KEY `idx_dev_chan_bucket` (`device`,`channel`,`ts_bucket`),
  KEY `idx_site_bucket` (`site`,`ts_bucket`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_readings_1d`;
CREATE TABLE `ems_readings_1d` (
  `ts_bucket` datetime NOT NULL,
  `site` varchar(8) NOT NULL,
  `device` varchar(40) NOT NULL,
  `channel` varchar(40) NOT NULL,
  `avg_value` double DEFAULT NULL,
  `min_value` double DEFAULT NULL,
  `max_value` double DEFAULT NULL,
  `cnt` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`ts_bucket`,`device`,`channel`),
  KEY `idx_dev_chan_bucket` (`device`,`channel`,`ts_bucket`),
  KEY `idx_site_bucket` (`site`,`ts_bucket`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_readings_1h`;
CREATE TABLE `ems_readings_1h` (
  `ts_bucket` datetime NOT NULL,
  `site` varchar(8) NOT NULL,
  `device` varchar(40) NOT NULL,
  `channel` varchar(40) NOT NULL,
  `avg_value` double DEFAULT NULL,
  `min_value` double DEFAULT NULL,
  `max_value` double DEFAULT NULL,
  `cnt` int NOT NULL DEFAULT '0',
  PRIMARY KEY (`ts_bucket`,`device`,`channel`),
  KEY `idx_dev_chan_bucket` (`device`,`channel`,`ts_bucket`),
  KEY `idx_site_bucket` (`site`,`ts_bucket`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_scripts`;
CREATE TABLE `ems_scripts` (
  `id` int NOT NULL AUTO_INCREMENT,
  `site` varchar(8) NOT NULL,
  `body` mediumtext NOT NULL,
  `sha256` char(64) NOT NULL,
  `note` varchar(160) DEFAULT NULL,
  `command_id` int DEFAULT NULL,
  `origin` enum('web','ems') NOT NULL DEFAULT 'web',
  `created_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`id`),
  KEY `idx_site_id` (`site`,`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
DROP TABLE IF EXISTS `ems_setpoint`;
CREATE TABLE `ems_setpoint` (
  `site` varchar(8) NOT NULL,
  `setpoints` json NOT NULL,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`site`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
