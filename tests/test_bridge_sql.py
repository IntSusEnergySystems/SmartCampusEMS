#!/usr/bin/env python3
"""The server's SQL on a real MySQL server: the pending commands (T-STALE), the
catalogue (T-CAT) and the averages (T-ROLLUP).

Skipped unless EMS_TEST_MYSQL_HOST or EMS_TEST_MYSQL_SOCKET is set. Uses a
TEMPORARY tables, which hide the real ones of the same name: nothing is written
to any existing table.

Run: EMS_TEST_MYSQL_HOST=127.0.0.1 EMS_TEST_MYSQL_USER=... EMS_TEST_MYSQL_PASS=... \\
     EMS_TEST_MYSQL_DB=... python3 -m unittest tests.test_bridge_sql -v
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import tempfile
import threading
import types
import unittest
from datetime import datetime
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EMS_ROOT / "tests"), str(EMS_ROOT / "src")]
ENV = {k: os.environ.get(f"EMS_TEST_MYSQL_{k}") for k in ("HOST", "SOCKET", "USER", "PASS", "DB")}


@unittest.skipUnless(ENV["HOST"] or ENV["SOCKET"], "EMS_TEST_MYSQL_HOST/_SOCKET not set")
class SqlTest(unittest.TestCase):
    TABLES: tuple[str, ...] = ()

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
        # A session far from UTC: the age must not depend on it.
        self.sql("SET time_zone = '+05:00'")
        for name in self.TABLES:
            table = re.search(rf"CREATE TABLE `{name}` .*?;\n", snapshot, re.S).group(0)
            self.sql(table.replace("CREATE TABLE", "CREATE TEMPORARY TABLE", 1))
        self.b = bridge.EmsBridge.__new__(bridge.EmsBridge)
        self.b._db_lock = threading.RLock()
        self.b._ensure_db = lambda: self.db
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def sql(self, statement: str, args=None) -> list[dict]:
        with self.db.cursor() as cur:
            cur.execute(statement, args)
            return list(cur.fetchall())


class PendingQueryTest(SqlTest):
    TABLES = ("ems_commands",)

    def setUp(self) -> None:
        super().setUp()
        self.sent: list[int] = []
        self.b._command_max_age_s = 600
        self.b.client = types.SimpleNamespace(
            is_connected=lambda: True,
            publish=lambda _t, payload, qos=1: self.sent.append(json.loads(payload)["id"])
            or types.SimpleNamespace(rc=0))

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


def device(label=None, ip=None, channels=(), **extra) -> dict:
    return {"type": "t", "label": label, "ip": ip, "parent": None, "roles": [], **extra,
            "channels": {c: {"label": f"L {c}", "unit": "W", "kind": "power", "sign": None} for c in channels}}


class CatalogueTest(SqlTest):
    TABLES = ("ems_devices", "ems_channels")

    def setUp(self) -> None:
        super().setUp()
        self.b._catalogue_columns_missing = False
        # As a site migration left them.
        self.sql("INSERT INTO ems_devices (site, dkey, name, type, ip, description)"
                 " VALUES ('x', 'a', 'Nom A', 'old', '192.0.2.9', 'Texte'), ('y', 'z', 'Nom Z', 't', NULL, NULL)")
        self.sql("INSERT INTO ems_channels (device_dkey, ckey, label, unit)"
                 " VALUES ('a', 'p', 'Vieux', 'kW'), ('a', 'gone', 'Retiré', 'V')")
        self.db.commit()

    def receive(self, devices: dict, digest: str = "1" * 64, **extra) -> None:
        payload = {"format": 1, "site": "x", "hash": digest, "devices": devices, **extra}
        self.b._on_message(None, None, types.SimpleNamespace(
            topic="smartcampus/x/catalogue", payload=json.dumps(payload).encode()))
        self.db.rollback()      # only what the bridge committed counts

    def devices(self) -> dict:
        return {r["dkey"]: r for r in self.sql("SELECT * FROM ems_devices")}

    def channels(self) -> dict:
        return {(r["device_dkey"], r["ckey"]): r for r in self.sql("SELECT * FROM ems_channels")}

    def test_new_device(self):
        roles = [{"role": "pv", "channel": "p", "sign": -1, "label": "Toit"}]
        self.receive({"b": device("Neuf", "192.0.2.1", ["p"], parent="a", roles=roles), "c": device()})
        b = self.devices()["b"]
        self.assertEqual((b["site"], b["name"], b["ip"], b["parent"], b["active"], b["catalogue_hash"]),
                         ("x", "Neuf", "192.0.2.1", "a", 1, "1" * 64))
        self.assertEqual(json.loads(b["roles"]), roles)
        self.assertEqual(self.devices()["c"]["name"], "c")
        p = self.channels()["b", "p"]
        self.assertEqual((p["label"], p["unit"], p["kind"], p["source"]), ("L p", "W", "power", "catalogue"))

    def test_changed_label_and_what_is_kept(self):
        self.receive({"a": device("Nouveau", None, ["p"])})
        a = self.devices()["a"]
        self.assertEqual((a["name"], a["type"], a["ip"], a["description"]), ("Nouveau", "t", "192.0.2.9", "Texte"))
        self.assertEqual((self.channels()["a", "p"]["label"], self.channels()["a", "p"]["unit"]), ("L p", "W"))
        # Without a label in the registry, the name stays.
        unnamed = device(channels=["p"])
        unnamed["channels"]["p"]["label"] = None
        self.receive({"a": unnamed}, "2" * 64)
        self.assertEqual((self.devices()["a"]["name"], self.devices()["a"]["catalogue_hash"]), ("Nouveau", "2" * 64))
        self.assertEqual(self.channels()["a", "p"]["label"], "L p")

    def test_nothing_is_deleted(self):
        self.receive({"b": device("B", None, ["p", "q"])})
        self.receive({"b": device("B", None, ["p"])}, "2" * 64)
        self.assertEqual(sorted(self.devices()), ["a", "b", "z"])
        self.assertEqual(self.devices()["z"]["name"], "Nom Z")
        self.assertIn(("b", "q"), self.channels())
        gone = self.channels()["a", "gone"]
        self.assertEqual((gone["label"], gone["source"]), ("Retiré", "migration"))

    def test_the_same_catalogue_twice(self):
        for _ in range(2):
            self.receive({"b": device("B", None, ["p"])})
        self.assertEqual((len(self.devices()), len(self.channels())), (3, 3))

    def test_refused(self):
        self.receive({"b": device("B")}, format=2)
        self.receive({"b": {"label": "no type"}})
        self.receive({"b": "text"})
        self.assertNotIn("b", self.devices())

    def test_all_or_nothing(self):
        bad = device("B", None, ["p"])
        bad["channels"]["k" * 200] = bad["channels"]["p"]
        self.receive({"b": bad})
        self.assertNotIn("b", self.devices())

    def test_before_the_migration(self):
        self.sql("ALTER TABLE ems_devices DROP COLUMN catalogue_hash")
        self.receive({"b": device("B")})
        self.assertTrue(self.b._catalogue_columns_missing)
        self.receive({"b": device("B")})
        self.assertEqual(sorted(self.devices()), ["a", "z"])


class RollupTest(SqlTest):
    """T-ROLLUP: the averages of a local site (local_store.py) are those of server/rollup.py."""

    TABLES = ("ems_readings", "ems_readings_15m", "ems_readings_1h", "ems_readings_1d")

    def test_same_numbers_as_sqlite(self):
        import rollup
        from smartcampus_ems.local_store import TIERS, History
        from test_local_store import minutes, telemetry

        self.sql("SET time_zone = '+00:00'")
        with tempfile.TemporaryDirectory() as tmp:
            history = History(Path(tmp) / "history.sqlite")
            self.addCleanup(history.close)
            for ts, value in minutes(1700):
                history.write_telemetry(telemetry(ts.replace(" ", "T") + "Z", value))
                self.sql("INSERT INTO ems_readings (ts, site, device, channel, value) VALUES (%s, 'x', 'd', 't', %s)",
                         (ts, value))
            history.update_rollups()
            self.assertEqual([(table, seconds) for table, seconds in TIERS], rollup.TIERS)
            for table, seconds in rollup.TIERS:
                rollup.aggregate_window(self.db, table, seconds, datetime(2026, 1, 1), datetime(2027, 1, 1))
                columns = "ts_bucket, avg_value, min_value, max_value, cnt"
                theirs = [(str(r["ts_bucket"]), round(r["avg_value"], 9), r["min_value"], r["max_value"], r["cnt"])
                          for r in self.sql(f"SELECT {columns} FROM {table} ORDER BY ts_bucket")]
                ours = [(ts, round(avg, 9), *rest) for ts, avg, *rest
                        in history._conn.execute(f"SELECT {columns} FROM {table} ORDER BY ts_bucket")]
                self.assertTrue(theirs)
                self.assertEqual(ours, theirs, table)


if __name__ == "__main__":
    unittest.main()
