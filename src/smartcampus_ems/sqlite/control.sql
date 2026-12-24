-- data/control.sqlite of a site with `transport: local`: the command queue. Rows are
-- added by a page or a tool; the EMS writes the status. Columns of the MySQL table.
CREATE TABLE IF NOT EXISTS ems_commands (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT NOT NULL, device TEXT NOT NULL, command TEXT NOT NULL,
  params TEXT, execute_at TEXT, status TEXT NOT NULL DEFAULT 'pending', result TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_at TEXT, done_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_pending_execute ON ems_commands (status, execute_at);
