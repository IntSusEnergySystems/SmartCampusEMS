-- ems-0100: the device catalogue published by each collector (ROADMAP R3c).
--
-- Only adds columns, to two small tables: the code of 1.3.0 and earlier works
-- unchanged on the new schema. Idempotent, also after a partial run.

SET NAMES utf8mb4;

-- ems_devices.parent: the meter it is measured behind
SET @n := (SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_devices' AND COLUMN_NAME = 'parent');
SET @q := IF(@n = 0, 'ALTER TABLE ems_devices ADD COLUMN parent VARCHAR(40) NULL', 'DO 0');
PREPARE s FROM @q; EXECUTE s; DEALLOCATE PREPARE s;

-- ems_devices.roles: [{"role","channel","sign","label"}]: what it is for the site
SET @n := (SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_devices' AND COLUMN_NAME = 'roles');
SET @q := IF(@n = 0, 'ALTER TABLE ems_devices ADD COLUMN roles JSON NULL', 'DO 0');
PREPARE s FROM @q; EXECUTE s; DEALLOCATE PREPARE s;

-- ems_devices.catalogue_hash: the catalogue that last listed it; NULL = never, only a migration did
SET @n := (SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_devices' AND COLUMN_NAME = 'catalogue_hash');
SET @q := IF(@n = 0, 'ALTER TABLE ems_devices ADD COLUMN catalogue_hash CHAR(64) NULL', 'DO 0');
PREPARE s FROM @q; EXECUTE s; DEALLOCATE PREPARE s;

-- ems_channels.kind: power, energy, soc... (channels.py)
SET @n := (SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_channels' AND COLUMN_NAME = 'kind');
SET @q := IF(@n = 0, 'ALTER TABLE ems_channels ADD COLUMN kind VARCHAR(16) NULL', 'DO 0');
PREPARE s FROM @q; EXECUTE s; DEALLOCATE PREPARE s;

-- ems_channels.sign: sign convention, as shown
SET @n := (SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_channels' AND COLUMN_NAME = 'sign');
SET @q := IF(@n = 0, 'ALTER TABLE ems_channels ADD COLUMN sign VARCHAR(32) NULL', 'DO 0');
PREPARE s FROM @q; EXECUTE s; DEALLOCATE PREPARE s;

-- ems_channels.source: who last described it
SET @n := (SELECT COUNT(*) FROM information_schema.COLUMNS
           WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_channels' AND COLUMN_NAME = 'source');
SET @q := IF(@n = 0, 'ALTER TABLE ems_channels ADD COLUMN source ENUM(''migration'',''catalogue'') NOT NULL DEFAULT ''migration''', 'DO 0');
PREPARE s FROM @q; EXECUTE s; DEALLOCATE PREPARE s;
