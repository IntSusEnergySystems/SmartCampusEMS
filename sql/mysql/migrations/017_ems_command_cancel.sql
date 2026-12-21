-- ============================================================
-- Smart Campus EMS — migration 017: cancellable scheduled commands
-- Apply: mysql -u smartcampus -p smartcampus < sql/migrations/017_ems_command_cancel.sql
-- ============================================================

-- 'cancelled' = scheduled command (execute_at in the future) removed from the
-- queue by an operator from /control/. The bridge only ever selects
-- status='pending', and feedback updates only touch pending/sent rows, so the
-- new value needs no bridge change. Re-running this ALTER is harmless (same
-- definition).

ALTER TABLE ems_commands
  MODIFY COLUMN status ENUM('pending','sent','done','failed','cancelled')
  NOT NULL DEFAULT 'pending';
