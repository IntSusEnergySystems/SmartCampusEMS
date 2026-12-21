-- ============================================================
-- Smart Campus EMS — migration 014: ems_alerts (active / resolved)
-- ------------------------------------------------------------
-- YAML-defined reachability rules on the Pi (devices.<site>.yaml
-- `alerts:`) are evaluated each poll and published on the telemetry
-- payload. The bridge upserts this table:
--   * condition true  → one ACTIVE row per (site, alert_key)
--   * condition false → that row is marked RESOLVED (history kept)
--   * next incident   → a new ACTIVE row
--
-- The Monitoring tab reads status='active' for the site.
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/014_ems_alerts.sql
-- Idempotent (CREATE TABLE IF NOT EXISTS).
-- ============================================================

SET NAMES utf8mb4;

CREATE TABLE IF NOT EXISTS ems_alerts (
  id          BIGINT AUTO_INCREMENT PRIMARY KEY,
  site        VARCHAR(8)  NOT NULL,
  alert_key   VARCHAR(64) NOT NULL,
  status      ENUM('active','resolved') NOT NULL DEFAULT 'active',
  severity    VARCHAR(16) NOT NULL DEFAULT 'warning',
  message     VARCHAR(512) NOT NULL,
  detail      JSON DEFAULT NULL,
  opened_at   DATETIME NOT NULL,
  updated_at  DATETIME NOT NULL,
  resolved_at DATETIME DEFAULT NULL,
  INDEX idx_site_status (site, status),
  INDEX idx_site_key_status (site, alert_key, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
