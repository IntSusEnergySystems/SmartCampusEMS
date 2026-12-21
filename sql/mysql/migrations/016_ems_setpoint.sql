-- ============================================================
-- Smart Campus EMS — migration 016: active-setpoint mirror table
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/016_ems_setpoint.sql
--
-- One row per site holding the latest `smartcampus/<site>/setpoint`
-- payload published by the Pi (the override the EMS is actually
-- applying). Consumed by the web control interface (control/api.php)
-- to display the authoritative active override — including overrides
-- set via sc.py or edited by hand on the Pi.
-- ============================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS ems_setpoint (
  site VARCHAR(8) NOT NULL PRIMARY KEY,
  setpoints JSON NOT NULL,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
             ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
