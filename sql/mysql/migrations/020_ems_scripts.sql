-- ============================================================
-- Smart Campus EMS — migration 020: site strategy script versions
-- ------------------------------------------------------------
-- Backing store for the web script editor (/control/script.html).
--
-- The EMS host (the Pi) remains the AUTHORITY: what actually runs is
-- EMS/data/strategy.<site>.py on that machine. This table is the editing
-- surface and the version history — every save is a new row, pushed to the
-- Pi through the existing `ems_commands` queue (device `_ems`, command
-- `script_put`). `command_id` links a version to the row that carries the
-- Pi's verdict (status + compile error), so the editor can show "installé"
-- or the exact syntax error without any new transport.
--
-- Nothing else in the EMS depends on this table: if it is missing, the
-- editor degrades to "unavailable" and the Pi keeps running its script.
--
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/020_ems_scripts.sql
-- Idempotent: CREATE TABLE IF NOT EXISTS only.
-- ============================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS ems_scripts (
  id         INT AUTO_INCREMENT PRIMARY KEY,
  site       VARCHAR(8)   NOT NULL,
  body       MEDIUMTEXT   NOT NULL,
  sha256     CHAR(64)     NOT NULL,
  note       VARCHAR(160) DEFAULT NULL,
  -- ems_commands.id of the script_put that pushed this version to the EMS
  -- (NULL for a version imported from the EMS with `script_get`).
  command_id INT          DEFAULT NULL,
  origin     ENUM('web','ems') NOT NULL DEFAULT 'web',
  created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_site_id (site, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
