#!/usr/bin/env python3
"""Bridge command dispatch: a command queued from the web must be seen at the
next poll, not when some unrelated write happens to commit.

The bridge's MySQL connection runs with autocommit off. Under REPEATABLE READ
a SELECT inside an open transaction keeps reading the snapshot taken at its
first read — so without a commit after the poll, a row inserted later stayed
invisible until the next telemetry flush committed (up to ~30 s, measured on
production 2026-10-20, docs/realtime.md §6). The fake connection below
reproduces exactly that snapshot rule.

Run: python3 -m unittest discover -s EMS/tests -v
"""

from __future__ import annotations

import sys
import threading
import types
import unittest
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]

# Stub the bridge's third-party imports (local runs without the libs).
for name in ("pymysql", "pymysql.cursors", "pymysql.connections", "paho", "paho.mqtt", "paho.mqtt.client"):
    if name not in sys.modules:
        sys.modules[name] = types.ModuleType(name)
sys.modules["pymysql"].Error = getattr(sys.modules["pymysql"], "Error", Exception)
sys.modules["pymysql"].connections = sys.modules["pymysql.connections"]
sys.modules["pymysql.connections"].Connection = getattr(sys.modules["pymysql.connections"], "Connection", object)
sys.modules["pymysql.cursors"].DictCursor = getattr(sys.modules["pymysql.cursors"], "DictCursor", object)
sys.modules["paho.mqtt.client"].MQTT_ERR_SUCCESS = getattr(sys.modules["paho.mqtt.client"], "MQTT_ERR_SUCCESS", 0)
sys.path.insert(0, str(EMS_ROOT / "server"))

import bridge  # noqa: E402


class SnapshotDb:
    """ems_commands under REPEATABLE READ: a transaction's first read freezes
    what it sees until commit() (or rollback())."""

    def __init__(self):
        self.rows: list[dict] = []
        self._snapshot: list[dict] | None = None

    def insert(self, cmd_id: int) -> None:          # the web page, another session
        self.rows.append({"id": cmd_id, "site": "b52", "device": "_ems",
                          "command": "script_status", "params": "{}", "status": "pending"})

    def cursor(self):
        db = self

        class Cursor:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def execute(self, sql, args=None):
                if sql.lstrip().upper().startswith("SELECT"):
                    if db._snapshot is None:
                        db._snapshot = [dict(r) for r in db.rows]
                    self._result = [r for r in db._snapshot if r["status"] == "pending"]
                else:                                # UPDATE … SET status = 'sent' WHERE id = %s
                    for r in db.rows:
                        if r["id"] == args[1]:
                            r["status"] = "sent"

            def fetchall(self):
                return self._result

        return Cursor()

    def commit(self):
        self._snapshot = None

    def rollback(self):
        self._snapshot = None


class DispatchTest(unittest.TestCase):
    def test_a_command_queued_after_a_poll_is_seen_at_the_next_poll(self):
        db = SnapshotDb()
        published = []
        b = bridge.EmsBridge.__new__(bridge.EmsBridge)
        b._db_lock = threading.RLock()
        b._ensure_db = lambda: db
        b.client = types.SimpleNamespace(
            publish=lambda topic, payload, qos=1: published.append(payload) or types.SimpleNamespace(rc=0))

        b._publish_pending_commands()        # an idle poll: nothing queued
        db.insert(176)                       # the operator clicks
        b._publish_pending_commands()        # the next poll, 3 s later
        self.assertEqual(len(published), 1, "the new command must be dispatched at the next poll")
        self.assertEqual(db.rows[0]["status"], "sent")


if __name__ == "__main__":
    unittest.main()
