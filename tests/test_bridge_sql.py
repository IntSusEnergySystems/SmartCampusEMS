#!/usr/bin/env python3
"""The bridge's pending-command query on a real MySQL server (T-STALE).

Skipped unless EMS_TEST_MYSQL_HOST or EMS_TEST_MYSQL_SOCKET is set. Uses a
TEMPORARY ems_commands table, which hides a real one of that name: nothing is
written to any existing table.

Run: EMS_TEST_MYSQL_HOST=127.0.0.1 EMS_TEST_MYSQL_USER=... EMS_TEST_MYSQL_PASS=... \\
     EMS_TEST_MYSQL_DB=... python3 -m unittest tests.test_bridge_sql -v
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
import types
import unittest
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]
ENV = {k: os.environ.get(f"EMS_TEST_MYSQL_{k}") for k in ("HOST", "SOCKET", "USER", "PASS", "DB")}


@unittest.skipUnless(ENV["HOST"] or ENV["SOCKET"], "EMS_TEST_MYSQL_HOST/_SOCKET not set")
class PendingQueryTest(unittest.TestCase):
    def setUp(self) -> None:
        import pymysql
        from pymysql.cursors import DictCursor
        sys.path.insert(0, str(EMS_ROOT / "server"))
        import bridge

        where = {"unix_socket": ENV["SOCKET"]} if ENV["SOCKET"] else {"host": ENV["HOST"]}
        self.db = pymysql.connect(user=ENV["USER"], password=ENV["PASS"] or "", database=ENV["DB"],
                                  autocommit=False, cursorclass=DictCursor, **where)
        self.addCleanup(self.db.close)
        snapshot = (EMS_ROOT / "sql/mysql/schema.snapshot.sql").read_text(encoding="utf-8")
        table = re.search(r"CREATE TABLE `ems_commands` .*?;\n", snapshot, re.S).group(0)
        # A session far from UTC: the age must not depend on it.
        self.sql("SET time_zone = '+05:00'")
        self.sql(table.replace("CREATE TABLE", "CREATE TEMPORARY TABLE", 1))
        self.sent: list[int] = []
        self.b = bridge.EmsBridge.__new__(bridge.EmsBridge)
        self.b._db_lock = threading.RLock()
        self.b._ensure_db = lambda: self.db
        self.b._command_max_age_s = 600
        self.b.client = types.SimpleNamespace(
            is_connected=lambda: True,
            publish=lambda _t, payload, qos=1: self.sent.append(json.loads(payload)["id"])
            or types.SimpleNamespace(rc=0))
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def sql(self, statement: str, args=None) -> list[dict]:
        with self.db.cursor() as cur:
            cur.execute(statement, args)
            return list(cur.fetchall())

    def queue(self, cmd_id: int, created_min_ago: int, due_min_ago: int | None = None) -> None:
        self.sql("INSERT INTO ems_commands (id, site, device, command, params, created_at, execute_at)"
                 " VALUES (%s, 'b52', 'd', 'charge', '{}', UTC_TIMESTAMP() - INTERVAL %s MINUTE,"
                 " UTC_TIMESTAMP() - INTERVAL %s MINUTE)", (cmd_id, created_min_ago, due_min_ago))

    def test_the_age_counts_from_the_due_time(self):
        self.queue(1, created_min_ago=0)                       # just clicked
        self.queue(2, created_min_ago=11)                      # clicked before an outage
        self.queue(3, created_min_ago=600, due_min_ago=1)      # planned long ago, due now
        self.queue(4, created_min_ago=600, due_min_ago=11)     # planned, due during an outage
        self.queue(5, created_min_ago=600, due_min_ago=-30)    # planned for later
        self.queue(6, created_min_ago=1, due_min_ago=60)       # "now", with a due time in the past
        self.b._publish_pending_commands()
        self.assertEqual(self.sent, [1, 3, 6])
        rows = {r["id"]: r for r in self.sql(
            "SELECT id, status, result, ABS(TIMESTAMPDIFF(SECOND, done_at, UTC_TIMESTAMP())) AS closed"
            " FROM ems_commands")}
        self.assertEqual({i: (r["status"], r["result"]) for i, r in rows.items()}, {
            1: ("sent", None), 2: ("failed", "stale"), 3: ("sent", None),
            4: ("failed", "stale"), 5: ("pending", None), 6: ("sent", None)})
        self.assertLess(rows[2]["closed"], 60, "done_at is in UTC")


if __name__ == "__main__":
    unittest.main()
