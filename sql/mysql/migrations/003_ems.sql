-- ============================================================
-- Smart Campus EMS — migration 003: devices, channels, readings, commands
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/003_ems.sql
-- ============================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS ems_devices (
  id INT AUTO_INCREMENT PRIMARY KEY,
  site VARCHAR(8) NOT NULL,
  dkey VARCHAR(40) NOT NULL,
  name VARCHAR(120) NOT NULL,
  type VARCHAR(40) NOT NULL,
  ip VARCHAR(64) DEFAULT NULL,
  description VARCHAR(255) DEFAULT NULL,
  active TINYINT(1) NOT NULL DEFAULT 1,
  UNIQUE KEY uq_site_dkey (site, dkey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_channels (
  id INT AUTO_INCREMENT PRIMARY KEY,
  device_dkey VARCHAR(40) NOT NULL,
  ckey VARCHAR(40) NOT NULL,
  label VARCHAR(120) DEFAULT NULL,
  unit VARCHAR(16) DEFAULT NULL,
  UNIQUE KEY uq_dev_ckey (device_dkey, ckey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_readings (
  ts DATETIME NOT NULL,
  site VARCHAR(8) NOT NULL,
  device VARCHAR(40) NOT NULL,
  channel VARCHAR(40) NOT NULL,
  value DOUBLE DEFAULT NULL,
  PRIMARY KEY (ts, device, channel),
  INDEX idx_dev_chan_ts (device, channel, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ems_commands (
  id INT AUTO_INCREMENT PRIMARY KEY,
  site VARCHAR(8) NOT NULL,
  device VARCHAR(40) NOT NULL,
  command VARCHAR(40) NOT NULL,
  params JSON DEFAULT NULL,
  status ENUM('pending','sent','done','failed') NOT NULL DEFAULT 'pending',
  result TEXT DEFAULT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  sent_at DATETIME DEFAULT NULL,
  done_at DATETIME DEFAULT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- B49 devices
INSERT INTO ems_devices (site, dkey, name, type, ip) VALUES
  ('b49', 'sma_b49', 'Onduleur SMA Tripower B49', 'sma_tripower', '10.0.0.41'),
  ('b49', 'eem_b49', 'Compteur EEM-MA371 B49', 'eem_ma371', '10.0.0.11')
ON DUPLICATE KEY UPDATE
  name = VALUES(name),
  type = VALUES(type),
  ip = VALUES(ip),
  active = 1;

-- B49 channels — sma_b49
INSERT INTO ems_channels (device_dkey, ckey, label, unit) VALUES
  ('sma_b49', 'ac_power', 'Puissance AC', 'W'),
  ('sma_b49', 'dc_power', 'Puissance DC totale', 'W'),
  ('sma_b49', 'dc_power_a', 'Puissance DC chaîne A', 'W'),
  ('sma_b49', 'dc_power_b', 'Puissance DC chaîne B', 'W'),
  ('sma_b49', 'battery_power', 'Puissance batterie', 'W'),
  ('sma_b49', 'battery_charge_w', 'Charge batterie', 'W'),
  ('sma_b49', 'battery_discharge_w', 'Décharge batterie', 'W'),
  ('sma_b49', 'battery_soc', 'État de charge batterie', '%'),
  ('sma_b49', 'daily_yield_wh', 'Production journalière', 'Wh'),
  ('sma_b49', 'dc_voltage_a', 'Tension DC chaîne A', 'V'),
  ('sma_b49', 'dc_voltage_b', 'Tension DC chaîne B', 'V'),
  ('sma_b49', 'grid_v_l1', 'Tension réseau L1', 'V'),
  ('sma_b49', 'grid_v_l2', 'Tension réseau L2', 'V'),
  ('sma_b49', 'grid_v_l3', 'Tension réseau L3', 'V'),
  ('sma_b49', 'grid_hz', 'Fréquence réseau', 'Hz'),
  ('sma_b49', 'int_temp_c', 'Température interne', '°C'),
  ('sma_b49', 'health', 'État de santé', 'code'),
  ('sma_b49', 'interlock', 'Interverrouillage', 'code'),
  ('sma_b49', 'grid_relay', 'Relais réseau', 'code'),
  ('sma_b49', 'wmod', 'Mode puissance', 'code'),
  ('sma_b49', 'wmax', 'Puissance max active', 'W')
ON DUPLICATE KEY UPDATE
  label = VALUES(label),
  unit = VALUES(unit);

-- B49 channels — eem_b49
INSERT INTO ems_channels (device_dkey, ckey, label, unit) VALUES
  ('eem_b49', 'u1', 'Tension phase L1', 'V'),
  ('eem_b49', 'u2', 'Tension phase L2', 'V'),
  ('eem_b49', 'u3', 'Tension phase L3', 'V'),
  ('eem_b49', 'i1', 'Courant phase L1', 'A'),
  ('eem_b49', 'i2', 'Courant phase L2', 'A'),
  ('eem_b49', 'i3', 'Courant phase L3', 'A'),
  ('eem_b49', 'p', 'Puissance active totale', 'W'),
  ('eem_b49', 'f', 'Fréquence', 'Hz'),
  ('eem_b49', 'import_wh', 'Énergie importée', 'Wh'),
  ('eem_b49', 'export_wh', 'Énergie exportée', 'Wh')
ON DUPLICATE KEY UPDATE
  label = VALUES(label),
  unit = VALUES(unit);
