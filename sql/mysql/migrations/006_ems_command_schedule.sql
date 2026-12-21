-- Optional scheduled execution time for EMS commands (UTC).
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/006_ems_command_schedule.sql

ALTER TABLE ems_commands
  ADD COLUMN execute_at DATETIME NULL DEFAULT NULL AFTER params,
  ADD INDEX idx_pending_execute (status, execute_at);
