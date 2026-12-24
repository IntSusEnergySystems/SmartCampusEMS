-- data/history.sqlite of a site with `transport: local`, written by the EMS only.
-- Same table and column names as the MySQL schema (sql/mysql/schema.snapshot.sql).
-- Times: UTC, 'YYYY-MM-DD HH:MM:SS'. A column added here is added to existing
-- databases at the next start (local_store.py): it must accept NULL.
CREATE TABLE IF NOT EXISTS ems_readings (
  ts TEXT NOT NULL, site TEXT NOT NULL, device TEXT NOT NULL, channel TEXT NOT NULL, value REAL,
  PRIMARY KEY (device, channel, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ems_readings_15m (
  ts_bucket TEXT NOT NULL, site TEXT NOT NULL, device TEXT NOT NULL, channel TEXT NOT NULL,
  avg_value REAL, min_value REAL, max_value REAL, cnt INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (device, channel, ts_bucket)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ems_readings_1h (
  ts_bucket TEXT NOT NULL, site TEXT NOT NULL, device TEXT NOT NULL, channel TEXT NOT NULL,
  avg_value REAL, min_value REAL, max_value REAL, cnt INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (device, channel, ts_bucket)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ems_readings_1d (
  ts_bucket TEXT NOT NULL, site TEXT NOT NULL, device TEXT NOT NULL, channel TEXT NOT NULL,
  avg_value REAL, min_value REAL, max_value REAL, cnt INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (device, channel, ts_bucket)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ems_daily_stats (
  device TEXT NOT NULL, day TEXT NOT NULL, site TEXT NOT NULL, stats TEXT NOT NULL, computed_at TEXT NOT NULL,
  PRIMARY KEY (device, day)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ems_latest (
  site TEXT NOT NULL, device TEXT NOT NULL, channel TEXT NOT NULL, ts TEXT NOT NULL, value REAL,
  PRIMARY KEY (site, device, channel)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ems_devices (
  id INTEGER PRIMARY KEY, site TEXT NOT NULL, dkey TEXT NOT NULL, name TEXT NOT NULL, type TEXT NOT NULL,
  ip TEXT, parent TEXT, roles TEXT, catalogue_hash TEXT,
  UNIQUE (site, dkey)
);
CREATE TABLE IF NOT EXISTS ems_channels (
  id INTEGER PRIMARY KEY, device_dkey TEXT NOT NULL, ckey TEXT NOT NULL, label TEXT, unit TEXT,
  kind TEXT, sign TEXT,
  UNIQUE (device_dkey, ckey)
);
CREATE TABLE IF NOT EXISTS ems_alerts (
  id INTEGER PRIMARY KEY, site TEXT NOT NULL, alert_key TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active', severity TEXT NOT NULL DEFAULT 'warning',
  message TEXT NOT NULL, detail TEXT, opened_at TEXT NOT NULL, updated_at TEXT NOT NULL, resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_site_key_status ON ems_alerts (site, alert_key, status);
CREATE TABLE IF NOT EXISTS ems_setpoint (
  site TEXT PRIMARY KEY, setpoints TEXT NOT NULL, updated_at TEXT NOT NULL
);
