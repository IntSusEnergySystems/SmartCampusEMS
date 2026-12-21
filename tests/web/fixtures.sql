-- Deterministic relative-time fixtures for B5 PHP API contract tests.
-- Loaded after sql/mysql/migrations/*.sql.
-- Every device/channel row uses INSERT IGNORE so migrations never collide.

SET time_zone = '+00:00';

-- B49 devices (config/devices.b49.yaml)
INSERT IGNORE INTO ems_devices (site, dkey, name, type, ip, active) VALUES
  ('b49', 'sma_b49',     'Onduleur SMA Tripower B49', 'sma_tripower',  '10.0.0.41', 1),
  ('b49', 'eem_b49',     'Compteur EEM-MA371 B49',    'eem_ma371',     '10.0.0.11', 1),
  ('b49', 'sigen_b49',   'Sigenergy B49',             'sigen_hybrid',  '10.0.0.51', 1),
  ('b49', 'ambibox_b49', 'Ambibox V2G B49',           'ambibox',       '10.0.0.61', 1),
  ('b49', 'signals_b49', 'Signaux B49',               'signals',       NULL,        1);

-- B52 devices (config/devices.b52.yaml)
INSERT IGNORE INTO ems_devices (site, dkey, name, type, ip, active) VALUES
  ('b52', 'eem_b52_main',      'Compteur principal B52', 'eem_ma371',    '10.0.0.10',  1),
  ('b52', 'eem_b52_branch',    'Compteur branche B52',   'eem_ma371',    '10.0.0.12',  1),
  ('b52', 'sigen_b52_dc_152',  'Borne DC 1 B52',         'sigen_hybrid', '10.0.0.152', 1),
  ('b52', 'sigen_b52_dc_153',  'Borne DC 3 B52',         'sigen_hybrid', '10.0.0.153', 1),
  ('b52', 'sigen_b52_dc_154',  'Borne DC 4 B52',         'sigen_hybrid', '10.0.0.154', 1),
  ('b52', 'sigen_b52_dc_155',  'Borne DC 5 B52',         'sigen_hybrid', '10.0.0.155', 1),
  ('b52', 'sigen_b52_dc_156',  'Borne DC 2 B52',         'sigen_hybrid', '10.0.0.156', 1),
  ('b52', 'sigen_b52_stack',   'Sigenstack B52',         'sigen_hybrid', '10.0.0.150', 1),
  ('b52', 'eniris_b52',        'Agrégat Eniris B52',     'eniris_local', '10.0.0.20',  1),
  ('b52', 'solaredge_b52_inv_1', 'Onduleur PV 1 B52',    'solaredge',    '10.0.0.41',  1),
  ('b52', 'solaredge_b52_inv_2', 'Onduleur PV 2 B52',    'solaredge',    '10.0.0.42',  1),
  ('b52', 'solaredge_b52_inv_3', 'Onduleur PV 3 B52',    'solaredge',    '10.0.0.43',  1),
  ('b52', 'signals_b52',       'Signaux B52',            'signals',      NULL,         1);

-- Channels (INSERT IGNORE preserves any rows from 003_ems.sql)
INSERT IGNORE INTO ems_channels (device_dkey, ckey, label, unit) VALUES
  ('sma_b49',         'ac_power',         'Puissance AC',           'W'),
  ('sma_b49',         'battery_power',    'Puissance batterie',     'W'),
  ('sma_b49',         'battery_soc',      'État de charge batterie','%'),
  ('sigen_b49',       'ess_soc',          'SoC ESS',                '%'),
  ('ambibox_b49',     'ac_power',         'Puissance AC',           'W'),
  ('ambibox_b49',     'ev_connected',     'VE connecté',            'bool'),
  ('signals_b49',     'house_demand_w',   'Demande ménage',         'W'),
  ('signals_b49',     'dayahead_eur_mwh', 'Prix day-ahead',         'EUR/MWh'),
  ('sigen_b52_stack', 'ac_power',         'Puissance AC',           'W'),
  ('sigen_b52_stack', 'ess_power',        'Puissance ESS',          'W'),
  ('sigen_b52_stack', 'ess_soc',          'SoC ESS',                '%'),
  ('sigen_b52_stack', 'ess_capacity_kwh', 'Capacité ESS',           'kWh'),
  ('signals_b52',     'dayahead_eur_mwh', 'Prix day-ahead',         'EUR/MWh');

-- 2 hours of readings every 60 s (120 points per channel) via recursive CTE.
-- Triggers ems_readings_ai populate ems_latest automatically.
INSERT INTO ems_readings (ts, site, device, channel, value)
WITH RECURSIVE seq(n) AS (
  SELECT 0
  UNION ALL
  SELECT n + 1 FROM seq WHERE n < 119
)
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b49', 'sma_b49', 'ac_power', 1500 + (n % 10) * 50 FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b49', 'sigen_b49', 'ess_soc', 55 + (n % 5) FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b49', 'ambibox_b49', 'ac_power', 0 FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b49', 'signals_b49', 'dayahead_eur_mwh', 95.5 FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b52', 'sigen_b52_stack', 'ac_power', -2000 + (n % 6) * 200 FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b52', 'sigen_b52_stack', 'ess_power', 2000 - (n % 6) * 200 FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b52', 'sigen_b52_stack', 'ess_soc', 60 + (n % 4) FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b52', 'sigen_b52_stack', 'ess_capacity_kwh', 200 FROM seq
UNION ALL
SELECT UTC_TIMESTAMP() - INTERVAL (119 - n) MINUTE, 'b52', 'signals_b52', 'dayahead_eur_mwh', 100.0 FROM seq;

-- Rollup rows (15m and 1h)
INSERT INTO ems_readings_15m (ts_bucket, site, device, channel, avg_value, min_value, max_value, cnt) VALUES
  (UTC_TIMESTAMP() - INTERVAL 60 MINUTE, 'b49', 'sma_b49', 'ac_power', 1700, 1500, 1950, 15),
  (UTC_TIMESTAMP() - INTERVAL 45 MINUTE, 'b49', 'sma_b49', 'ac_power', 1750, 1500, 1950, 15),
  (UTC_TIMESTAMP() - INTERVAL 30 MINUTE, 'b49', 'sma_b49', 'ac_power', 1800, 1550, 1950, 15),
  (UTC_TIMESTAMP() - INTERVAL 60 MINUTE, 'b52', 'sigen_b52_stack', 'ess_power', 1500, 1000, 2000, 15);

INSERT INTO ems_readings_1h (ts_bucket, site, device, channel, avg_value, min_value, max_value, cnt) VALUES
  (UTC_TIMESTAMP() - INTERVAL 2 HOUR, 'b49', 'sma_b49', 'ac_power', 1650, 1500, 1950, 60),
  (UTC_TIMESTAMP() - INTERVAL 1 HOUR, 'b49', 'sma_b49', 'ac_power', 1750, 1500, 1950, 60),
  (UTC_TIMESTAMP() - INTERVAL 1 HOUR, 'b52', 'sigen_b52_stack', 'ess_power', 1500, 1000, 2000, 60);

-- Two daily stats rows for sigen_b52_stack
INSERT INTO ems_daily_stats (device, day, site, stats, computed_at) VALUES
  (
    'sigen_b52_stack',
    UTC_DATE() - INTERVAL 2 DAY,
    'b52',
    JSON_OBJECT(
      'v', 1, 'samples', 1440, 'covered_s', 86400, 'coverage', 1.0,
      'e_in_kwh', 50.0, 'e_out_kwh', 44.0, 'dc_in_kwh', 48.0, 'dc_out_kwh', 46.0,
      'cost_in_eur', 8.5, 'value_out_eur', 11.0, 'e_in_priced_kwh', 50.0, 'e_out_priced_kwh', 44.0,
      'charge_h', 4.0, 'discharge_h', 3.5, 'idle_h', 16.5, 'idle_dc_kwh', 2.0,
      'soc_start', 30.0, 'soc_end', 35.0, 'soc_min', 25.0, 'soc_max', 80.0, 'capacity_kwh', 200.0,
      'profile', JSON_OBJECT('price_ct', JSON_ARRAY(), 'charge_kw', JSON_ARRAY(), 'discharge_kw', JSON_ARRAY())
    ),
    UTC_TIMESTAMP()
  ),
  (
    'sigen_b52_stack',
    UTC_DATE() - INTERVAL 1 DAY,
    'b52',
    JSON_OBJECT(
      'v', 1, 'samples', 1440, 'covered_s', 86400, 'coverage', 1.0,
      'e_in_kwh', 60.0, 'e_out_kwh', 54.0, 'dc_in_kwh', 58.0, 'dc_out_kwh', 56.0,
      'cost_in_eur', 10.2, 'value_out_eur', 13.5, 'e_in_priced_kwh', 60.0, 'e_out_priced_kwh', 54.0,
      'charge_h', 5.0, 'discharge_h', 4.0, 'idle_h', 15.0, 'idle_dc_kwh', 2.1,
      'soc_start', 35.0, 'soc_end', 40.0, 'soc_min', 20.0, 'soc_max', 85.0, 'capacity_kwh', 200.0,
      'profile', JSON_OBJECT('price_ct', JSON_ARRAY(), 'charge_kw', JSON_ARRAY(), 'discharge_kw', JSON_ARRAY())
    ),
    UTC_TIMESTAMP()
  );

-- Five b49 command rows, one per status. The pending row is scheduled 1 h ahead
-- so POST ?action=cancel can cancel it.
INSERT INTO ems_commands (id, site, device, command, params, execute_at, status, result, created_at, sent_at, done_at) VALUES
  (1, 'b49', 'sma_b49', 'charge', '{"control":"battery","value":1000}', UTC_TIMESTAMP() + INTERVAL 1 HOUR, 'pending',   NULL,                        UTC_TIMESTAMP() - INTERVAL 5 MINUTE,  NULL,                                NULL),
  (2, 'b49', 'sma_b49', 'charge', '{"control":"battery","value":1500}', NULL,                              'sent',      NULL,                        UTC_TIMESTAMP() - INTERVAL 10 MINUTE, UTC_TIMESTAMP() - INTERVAL 9 MINUTE, NULL),
  (3, 'b49', 'sma_b49', 'charge', '{"control":"battery","value":2000}', NULL,                              'done',      'applied',                   UTC_TIMESTAMP() - INTERVAL 20 MINUTE, UTC_TIMESTAMP() - INTERVAL 19 MINUTE, UTC_TIMESTAMP() - INTERVAL 18 MINUTE),
  (4, 'b49', 'sma_b49', 'charge', '{"control":"battery","value":2500}', NULL,                              'failed',    'simulated failure',         UTC_TIMESTAMP() - INTERVAL 30 MINUTE, UTC_TIMESTAMP() - INTERVAL 29 MINUTE, UTC_TIMESTAMP() - INTERVAL 28 MINUTE),
  (5, 'b49', 'sma_b49', 'charge', '{"control":"battery","value":500}',  UTC_TIMESTAMP() + INTERVAL 2 HOUR, 'cancelled', 'Annulée depuis l\'interface web', UTC_TIMESTAMP() - INTERVAL 40 MINUTE, NULL,                                UTC_TIMESTAMP() - INTERVAL 39 MINUTE);

-- Strategy enabled for b49 only (b52 has no _strategy block -> pilot returns 409 on b52).
INSERT INTO ems_setpoint (site, setpoints, updated_at) VALUES
  ('b49', '{"sma_b49":{"battery":{"command":"charge","params":{"value":1000},"source":"manual"}},"_strategy":{"state":"running","auto_count":1,"interval_s":60,"conflicts":[]},"_pilot":{"sma_b49/battery":"manual"}}', UTC_TIMESTAMP());

INSERT INTO ems_scripts (site, body, sha256, note, origin, created_at) VALUES
  ('b49', 'def step(ems):\n    pass\n', SHA2('def step(ems):\n    pass\n', 256), 'v1', 'web', UTC_TIMESTAMP() - INTERVAL 2 HOUR),
  ('b49', 'def step(ems):\n    # v2\n    pass\n', SHA2('def step(ems):\n    # v2\n    pass\n', 256), 'v2', 'web', UTC_TIMESTAMP() - INTERVAL 1 HOUR);

INSERT INTO ems_alerts (site, alert_key, status, severity, message, opened_at, updated_at) VALUES
  ('b49', 'test_alert', 'active', 'warning', 'fixture alert', UTC_TIMESTAMP() - INTERVAL 10 MINUTE, UTC_TIMESTAMP());
