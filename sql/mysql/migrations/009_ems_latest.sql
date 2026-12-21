-- ============================================================
-- Smart Campus EMS — migration 009: `ems_latest` snapshot table
-- ------------------------------------------------------------
-- /api/monitoring.php?action=latest is polled every 60 s per open
-- Monitoring tab. Even with migration 007's covering index, the
-- MAX(ts)-per-channel subquery still scans every row of the site
-- (~1 s for b49 at 2.8M rows, growing with history).
--
-- This migration adds a tiny (site, device, channel) → (ts, value)
-- snapshot kept up to date by AFTER INSERT / AFTER UPDATE triggers
-- on ems_readings. The `latest` API then reads ~one row per channel
-- (constant time, independent of history size). Raw ems_readings is
-- untouched; triggers add a negligible per-insert PK UPSERT.
--
-- The API transparently falls back to the original MAX-subquery on
-- raw if ems_latest is empty for the site. See
-- docs/monitoring_data_strategy.md § "latest snapshot".
--
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/009_ems_latest.sql
-- Idempotent: CREATE TABLE IF NOT EXISTS + DROP/CREATE triggers +
-- UPSERT backfill (safe to re-run).
-- ============================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS ems_latest (
  site    VARCHAR(8)  NOT NULL,
  device  VARCHAR(40) NOT NULL,
  channel VARCHAR(40) NOT NULL,
  ts      DATETIME    NOT NULL,
  value   DOUBLE      DEFAULT NULL,
  PRIMARY KEY (site, device, channel),
  INDEX (site)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- AFTER INSERT: every new raw reading refreshes the channel's snapshot.
-- ON DUPLICATE KEY UPDATE keeps the newest ts (robust to out-of-order
-- MQTT replays): a late old row never overwrites a newer snapshot.
DROP TRIGGER IF EXISTS ems_readings_ai;
CREATE TRIGGER ems_readings_ai AFTER INSERT ON ems_readings
FOR EACH ROW
INSERT INTO ems_latest (site, device, channel, ts, value)
VALUES (NEW.site, NEW.device, NEW.channel, NEW.ts, NEW.value)
ON DUPLICATE KEY UPDATE
  ts    = IF(VALUES(ts) >= ts, VALUES(ts), ts),
  value = IF(VALUES(ts) >= ts, VALUES(value), value);

-- AFTER UPDATE: covers the bridge's INSERT ... ON DUPLICATE KEY UPDATE
-- path (raw row already existed, only value changed on MQTT replay).
DROP TRIGGER IF EXISTS ems_readings_au;
CREATE TRIGGER ems_readings_au AFTER UPDATE ON ems_readings
FOR EACH ROW
INSERT INTO ems_latest (site, device, channel, ts, value)
VALUES (NEW.site, NEW.device, NEW.channel, NEW.ts, NEW.value)
ON DUPLICATE KEY UPDATE
  ts    = IF(VALUES(ts) >= ts, VALUES(ts), ts),
  value = IF(VALUES(ts) >= ts, VALUES(value), value);

-- One-time backfill from existing raw history (keeps the row with the
-- largest ts per channel; idempotent via ON DUPLICATE KEY UPDATE).
-- The target columns are qualified (ems_latest.*) because bare `ts`/
-- `value` would be ambiguous between the target and ems_readings in the
-- source SELECT; VALUES(col) always refers to the inserted value.
INSERT INTO ems_latest (site, device, channel, ts, value)
SELECT r.site, r.device, r.channel, r.ts, r.value
  FROM ems_readings r
  INNER JOIN (
    SELECT site, device, channel, MAX(ts) AS max_ts
      FROM ems_readings
     GROUP BY site, device, channel
  ) m
    ON r.site = m.site
   AND r.device = m.device
   AND r.channel = m.channel
   AND r.ts = m.max_ts
ON DUPLICATE KEY UPDATE
  ts    = IF(VALUES(ts) >= ems_latest.ts, VALUES(ts), ems_latest.ts),
  value = IF(VALUES(ts) >= ems_latest.ts, VALUES(value), ems_latest.value);
