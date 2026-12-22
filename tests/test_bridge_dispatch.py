#!/usr/bin/env python3
"""Bridge command dispatch: a command queued from the web must be seen at the
next poll, not when some unrelated write happens to commit.

The bridge's MySQL connection runs with autocommit off. Under REPEATABLE READ
a SELECT inside an open transaction keeps reading the snapshot taken at its
first read — so without a commit after the poll, a row inserted later stayed
invisible until the next telemetry flush committed (up to ~30 s, measured on
production 2026-10-20, docs/realtime.md §6). The fake connection below
reproduces exactly that snapshot rule.

T-STALE: a command more than command_max_age_s overdue is refused, not sent
(decision D9). The SQL that measures the age is tested in test_bridge_sql.py.

Run: python3 -m unittest discover -s EMS/tests -v
"""

from __future__ import annotations

import json
import logging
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

    def insert(self, cmd_id: int, overdue_s: int = 0, **columns) -> None:   # the web page
        self.rows.append({"result": None, "done_at": None, "overdue_s": overdue_s,
                          "id": cmd_id, "site": "b52", "device": "_ems",
                          "command": "script_status", "params": "{}", "status": "pending", **columns})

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
                elif "'failed'" in sql:              # SET result = %s, done_at = %s WHERE id = %s
                    for r in db.rows:
                        if r["id"] == args[2] and r["status"] == "pending":
                            r.update(status="failed", result=args[0], done_at=args[1])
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


class Broker:
    """paho client: a QoS 1 publish made while disconnected returns an error but
    stays queued in the client, and goes out at the next connection."""

    def __init__(self, connected: bool = True):
        self.connected = connected
        self.delivered: list[int] = []
        self._queued: list[int] = []

    def is_connected(self) -> bool:
        return self.connected

    def publish(self, _topic, payload, qos=1):
        (self.delivered if self.connected else self._queued).append(json.loads(payload)["id"])
        return types.SimpleNamespace(rc=0 if self.connected else 4)

    def reconnect(self) -> None:
        self.connected = True
        self.delivered += self._queued
        self._queued = []


class DispatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.db, self.broker = SnapshotDb(), Broker()
        self.b = bridge.EmsBridge.__new__(bridge.EmsBridge)
        self.b._db_lock = threading.RLock()
        self.b._ensure_db = lambda: self.db
        self.b._command_max_age_s = 600
        self.b.client = self.broker
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def poll(self) -> None:
        self.b._publish_pending_commands()

    def test_a_command_queued_after_a_poll_is_seen_at_the_next_poll(self):
        self.poll()                          # an idle poll: nothing queued
        self.db.insert(176)                  # the operator clicks
        self.poll()                          # the next poll, 3 s later
        self.assertEqual(self.broker.delivered, [176],
                         "the new command must be dispatched at the next poll")
        self.assertEqual(self.db.rows[0]["status"], "sent")

    def test_a_stale_command_is_refused_and_the_others_are_sent(self):
        self.db.insert(1, overdue_s=601)
        self.db.insert(2, overdue_s=600)     # the limit itself is still accepted
        self.db.insert(3)
        self.poll()
        self.assertEqual(self.broker.delivered, [2, 3])
        self.assertEqual([r["status"] for r in self.db.rows], ["failed", "sent", "sent"])
        self.assertEqual(self.db.rows[0]["result"], "stale")
        self.assertIsNotNone(self.db.rows[0]["done_at"])

    def test_a_stale_command_with_unusable_params_is_closed_too(self):
        self.db.insert(1, overdue_s=601, params="[]")
        self.poll()
        self.assertEqual(self.db.rows[0]["status"], "failed")

    def test_the_limit_is_configurable(self):
        self.b._command_max_age_s = 30
        self.db.insert(1, overdue_s=31)
        self.poll()
        self.assertEqual((self.broker.delivered, self.db.rows[0]["result"]), ([], "stale"))

    def test_a_short_broker_outage_sends_the_command_once(self):
        self.broker.connected = False
        self.db.insert(1)
        for _ in range(3):
            self.poll()
        self.assertEqual(self.db.rows[0]["status"], "pending")
        self.broker.reconnect()
        self.poll()
        self.assertEqual(self.broker.delivered, [1], "one copy, not one per poll")

    def test_a_command_gone_stale_during_a_broker_outage_is_never_sent(self):
        self.broker.connected = False
        self.db.insert(1)
        self.poll()
        self.db.rows[0]["overdue_s"] = 601
        self.poll()                          # refused although still disconnected
        self.assertEqual(self.db.rows[0]["result"], "stale")
        self.broker.reconnect()
        self.poll()
        self.assertEqual(self.broker.delivered, [])


if __name__ == "__main__":
    unittest.main()
