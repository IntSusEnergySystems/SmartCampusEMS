-- data/control.sqlite of a site with `transport: local`: the command queue and the
-- versions of the strategy script. Rows are added by a page or a tool; the EMS writes the
-- status of the commands. Columns of the MySQL tables.
CREATE TABLE IF NOT EXISTS ems_commands (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT NOT NULL, device TEXT NOT NULL, command TEXT NOT NULL,
  params TEXT, execute_at TEXT, status TEXT NOT NULL DEFAULT 'pending', result TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_at TEXT, done_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_pending_execute ON ems_commands (status, execute_at);
CREATE TABLE IF NOT EXISTS ems_scripts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site TEXT NOT NULL, body TEXT NOT NULL, sha256 TEXT NOT NULL,
  note TEXT, command_id INTEGER, origin TEXT NOT NULL DEFAULT 'web',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
