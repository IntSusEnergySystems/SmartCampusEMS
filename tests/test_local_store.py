#!/usr/bin/env python3
"""T-LOCAL: storage and transport of a site that runs on one computer (ROADMAP E1).

Run: PYTHONPATH=src python3 -m unittest tests.test_local_store -v
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems.local_store import SQL_DIR, TIERS, CommandQueue, History, day_figures  # noqa: E402
from smartcampus_ems.transport import local  # noqa: E402
from smartcampus_ems.transport.local import LocalTransport  # noqa: E402

START = datetime(2026, 12, 23, 22, 50)


def telemetry(ts: str, value: float | None, alerts=None) -> dict:
    return {"site": "x", "ts": ts, "alerts": alerts,
            "readings": [{"device": "d", "channel": "t", "value": value, "unit": "°C"}]}


class Files(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def rows(self, sql: str, name: str = "history.sqlite") -> list:
        conn = sqlite3.connect(self.dir / name)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()


class SchemaTest(Files):
    """T-SQL-SQLITE: the MySQL schema is the reference."""

    TYPES = {"INTEGER": ("int", "bigint"), "REAL": ("double",), "TEXT": ("varchar", "char", "date", "datetime", "json",
                                                                        "text", "mediumtext", "enum")}

    def test_every_column_exists_in_mysql_with_a_compatible_type(self) -> None:
        mysql = (EMS_ROOT / "sql/mysql/schema.snapshot.sql").read_text(encoding="utf-8")
        for schema in ("history.sql", "control.sql"):
            conn = sqlite3.connect(":memory:")
            self.addCleanup(conn.close)
            conn.executescript((SQL_DIR / schema).read_text(encoding="utf-8"))
            tables = [t for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"
                                                 " AND name LIKE 'ems_%'")]
            self.assertTrue(tables)
            for table in tables:
                body = mysql.split(f"CREATE TABLE `{table}` (")[1].split("ENGINE=")[0]
                for _, column, kind, *_ in conn.execute(f"PRAGMA table_info({table})"):
                    with self.subTest(table=table, column=column):
                        found = re.search(rf"^\s*`{column}` (\w+)", body, re.M)
                        self.assertIsNotNone(found)
                        self.assertIn(found.group(1), self.TYPES[kind])

    def test_a_database_of_an_older_version_gets_the_new_columns(self) -> None:
        old = sqlite3.connect(self.dir / "history.sqlite")
        old.execute("CREATE TABLE ems_channels (id INTEGER PRIMARY KEY, device_dkey TEXT NOT NULL,"
                    " ckey TEXT NOT NULL, label TEXT, unit TEXT, UNIQUE (device_dkey, ckey))")
        old.execute("INSERT INTO ems_channels (device_dkey, ckey, unit) VALUES ('d', 't', '°C')")
        old.commit()
        old.close()
        for _ in range(2):
            History(self.dir / "history.sqlite").close()
        self.assertEqual(self.rows("SELECT device_dkey, ckey, unit, kind, sign FROM ems_channels"),
                         [("d", "t", "°C", None, None)])


class HistoryTest(Files):
    def setUp(self) -> None:
        super().setUp()
        self.history = History(self.dir / "history.sqlite")
        self.addCleanup(self.history.close)

    def test_replayed_payload_does_not_replace_a_newer_value(self) -> None:
        self.history.write_telemetry(telemetry("2026-12-23T08:01:00Z", 21.0))
        self.history.write_telemetry(telemetry("2026-12-23T08:00:00Z", 20.0))
        self.history.write_telemetry(telemetry("2026-12-23T08:00:00Z", 20.0))
        self.assertEqual(self.rows("SELECT ts, value FROM ems_latest"), [("2026-12-23 08:01:00", 21.0)])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM ems_readings"), [(2,)])

    def test_a_channel_without_sensor_is_in_latest_but_not_in_the_history(self) -> None:
        for minute, value in enumerate((None, None, 20.0, None, None)):
            self.history.write_telemetry(telemetry(f"2026-12-23T08:0{minute}:00Z", value))
        self.assertEqual(self.rows("SELECT ts, value FROM ems_latest"), [("2026-12-23 08:04:00", None)])
        self.assertEqual(self.rows("SELECT ts, value FROM ems_readings ORDER BY ts"),
                         [("2026-12-23 08:02:00", 20.0), ("2026-12-23 08:03:00", None)])   # lost at 08:03

    def test_alert_life(self) -> None:
        active = {"id": "a", "status": "active", "severity": "error", "message": "m"}
        manual = {"id": "manual:x", "status": "active", "message": "n"}
        self.history.write_telemetry(telemetry("2026-12-23T08:00:00Z", 1, [active, manual]))
        self.history.write_telemetry(telemetry("2026-12-23T08:01:00Z", 1, [{**active, "message": "m2"}]))
        self.assertEqual(self.rows("SELECT alert_key, status, message, opened_at FROM ems_alerts ORDER BY id"),
                         [("a", "active", "m2", "2026-12-23 08:00:00"),
                          ("manual:x", "resolved", "n", "2026-12-23 08:00:00")])
        self.history.write_telemetry(telemetry("2026-12-23T08:02:00Z", 1, [{"id": "a", "status": "ok"}]))
        self.assertEqual(self.rows("SELECT COUNT(*) FROM ems_alerts WHERE status = 'active'"), [(0,)])

    def test_catalogue_names_and_what_it_keeps(self) -> None:
        self.history.write_telemetry(telemetry("2026-12-23T08:00:00Z", 1))
        channel = {"label": "Ballon", "unit": "°C", "kind": "temperature", "sign": None}
        device = {"type": "t", "label": "Base", "ip": "192.0.2.1", "parent": None, "roles": [], "channels": {"t": channel}}
        self.history.write_catalogue({"site": "x", "hash": "1", "devices": {"d": device}})
        self.history.write_catalogue({"site": "x", "hash": "2", "devices": {
            "d": {**device, "label": None, "ip": None, "channels": {"t": {**channel, "label": None}}}}})
        self.assertEqual(self.rows("SELECT name, type, ip, catalogue_hash FROM ems_devices"),
                         [("Base", "t", "192.0.2.1", "2")])
        self.assertEqual(self.rows("SELECT label, unit, kind FROM ems_channels"), [("Ballon", "°C", "temperature")])


def minutes(count: int) -> list[tuple[str, float | None]]:
    """A reading per minute from START, over two midnights when it is long
    enough; with a hole of three hours and a few nulls."""
    return [((START + timedelta(minutes=m)).strftime("%Y-%m-%d %H:%M:%S"),
             None if m % 97 == 5 else round((m * 37 % 101) / 7 - 5, 3))
            for m in range(count) if not 200 <= m < 380]


class DaysTest(Files):
    """T-DAYS: the figures of each day, in the time zone of the computer."""

    def setUp(self) -> None:
        super().setUp()
        self.history = History(self.dir / "history.sqlite")
        self.addCleanup(self.history.close)
        zone = mock.patch.dict(os.environ, TZ="Europe/Brussels")
        zone.start()
        time.tzset()
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)

    def feed(self, start: datetime, hours: float, step_s: int, **channels) -> datetime:
        """channel=(unit, value); the same value from start on."""
        for i in range(int(hours * 3600 / step_s)):
            at = (start + timedelta(seconds=i * step_s)).astimezone(timezone.utc)
            self.history.write_telemetry({"site": "x", "ts": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "readings": [
                {"device": "d", "channel": c, "unit": unit, "value": value} for c, (unit, value) in channels.items()]})
        return start + timedelta(hours=hours)

    def days(self) -> dict[str, dict]:
        return {day: json.loads(stats) for day, stats in self.rows("SELECT day, stats FROM ems_daily_stats ORDER BY day")}

    def test_figures(self) -> None:
        self.assertEqual(day_figures([(0, 1000.0), (60, -2000.0), (120, None), (180, 3000.0)], 240, "W"),
                         {"mean": 666.667, "min": -2000.0, "max": 3000.0, "hours": 0.05,
                          "plus_kwh": 0.067, "minus_kwh": 0.033})
        self.assertEqual(day_figures([(0, 20.0), (3600, 22.0)], 3660, "°C"),            # a hole counts for a minute
                         {"mean": 21.0, "min": 20.0, "max": 22.0, "hours": 0.033})
        self.assertEqual(day_figures([(0, 2.0)], 60, "kW")["plus_kwh"], 0.033)
        self.assertIsNone(day_figures([(0, None)], 60, "W"))
        self.assertIsNone(day_figures([], 60, "W"))

    def test_local_days_once_they_are_over(self) -> None:
        start = datetime(2026, 10, 24, 12, 0).astimezone()
        end = self.feed(start, 60, 240, p=("W", 1000.0), t=("°C", 20.5), none=("°C", None))     # clocks back on the 25th
        for now, expected in ((datetime(2026, 10, 25, 1, 59), []), (datetime(2026, 10, 25, 2, 1), ["2026-10-24"]),
                              (end + timedelta(days=5), ["2026-10-24", "2026-10-25", "2026-10-26"])):
            self.history.update_days(now.timestamp())
            self.assertEqual(list(self.days()), expected)
        self.assertEqual([(d["p"]["hours"], d["p"]["plus_kwh"], d["p"]["minus_kwh"]) for d in self.days().values()],
                         [(12.0, 12.0, 0.0), (25.0, 25.0, 0.0), (22.95, 22.95, 0.0)])     # its last reading: a minute
        self.assertEqual(self.days()["2026-10-25"]["t"], {"mean": 20.5, "min": 20.5, "max": 20.5, "hours": 25.0})
        self.assertNotIn("none", self.days()["2026-10-25"])

    def test_a_day_is_computed_once_and_a_silent_one_is_skipped(self) -> None:
        self.feed(datetime(2026, 12, 1, 8, 0).astimezone(), 1, 60, t=("°C", 20.0))
        self.feed(datetime(2026, 12, 4, 8, 0).astimezone(), 1, 60, t=("°C", 21.0))
        now = datetime(2026, 12, 10, 12, 0).timestamp()
        self.assertEqual([self.history.update_days(now) for _ in range(2)], [2, 0])
        self.assertEqual(list(self.days()), ["2026-12-01", "2026-12-04"])

    def test_nothing_yet(self) -> None:
        self.assertEqual(self.history.update_days(), 0)


class RollupTest(Files):
    def setUp(self) -> None:
        super().setUp()
        self.history = History(self.dir / "history.sqlite")
        self.addCleanup(self.history.close)

    def write(self, samples: list[tuple[str, float | None]]) -> None:
        for ts, value in samples:
            self.history.write_telemetry(telemetry(ts.replace(" ", "T") + "Z", value))

    def expected(self, samples, seconds: int) -> list[tuple]:
        buckets: dict[str, list[float]] = {}
        for ts, value in samples:
            if value is not None:
                t = datetime.fromisoformat(ts)
                day = t.replace(hour=0, minute=0, second=0)
                start = day + timedelta(seconds=int((t - day).total_seconds()) // seconds * seconds)
                buckets.setdefault(str(start), []).append(value)
        return [(b, round(sum(v) / len(v), 9), min(v), max(v), len(v)) for b, v in sorted(buckets.items())]

    def check(self, samples) -> None:
        for table, seconds in TIERS:
            with self.subTest(table):
                got = self.rows(f"SELECT ts_bucket, avg_value, min_value, max_value, cnt FROM {table} ORDER BY 1")
                self.assertEqual([(b, round(a, 9), *rest) for b, a, *rest in got], self.expected(samples, seconds))

    def test_from_nothing_then_as_readings_arrive(self) -> None:
        samples = minutes(1700)
        self.write(samples[:900])
        self.history.update_rollups()
        self.check(samples[:900])
        for part in (samples[900:907], samples[907:]):      # in the middle of a quarter of an hour
            self.write(part)
            self.history.update_rollups()
        self.check(samples)

    def test_a_late_reading_is_counted(self) -> None:
        samples = minutes(150)
        self.write(samples[:100] + samples[110:])
        self.history.update_rollups()
        self.write(samples[100:110])                        # came from the spool
        self.history.update_rollups()
        self.check(samples)

    def test_only_the_last_hours_are_computed_again(self) -> None:
        self.write(minutes(1700))
        self.history.update_rollups()
        self.assertLess(self.history.update_rollups(), 20)


class CommandQueueTest(Files):
    def setUp(self) -> None:
        super().setUp()
        self.queue = CommandQueue(self.dir / "control.sqlite")
        self.addCleanup(self.queue.close)

    def test_command_queue(self) -> None:
        first = self.queue.add("x", "d", "q1_on", {"control": "q1"})
        self.queue.add("x", "d", "q1_off", execute_at="2999-01-01T00:00:00Z")
        self.queue.add("other", "d", "q1_off")
        self.assertEqual(self.queue.take_due("x"),
                         [{"id": first, "device": "d", "command": "q1_on", "params": {"control": "q1"}}])
        self.assertEqual(self.queue.take_due("x"), [])
        self.queue.fail_interrupted("x")
        self.assertEqual(self.rows("SELECT status FROM ems_commands ORDER BY id", "control.sqlite"),
                         [("failed",), ("pending",), ("pending",)])

    def test_the_age_counts_from_the_due_time(self) -> None:
        """T-STALE, the cases of tests/test_bridge_sql.py."""
        conn = sqlite3.connect(self.dir / "control.sqlite")
        for cmd_id, created, due in ((1, 0, None), (2, 11, None), (3, 600, 1), (4, 600, 11), (5, 600, -30), (6, 1, 60)):
            conn.execute("INSERT INTO ems_commands (id, site, device, command, params, created_at, execute_at)"
                         " VALUES (?, 'x', 'd', 'charge', '{}', datetime('now', ?), datetime('now', ?))",
                         (cmd_id, f"-{created} minutes", None if due is None else f"{-due} minutes"))
        conn.commit()
        conn.close()
        self.assertEqual([c["id"] for c in self.queue.take_due("x")], [1, 3, 6])
        self.assertEqual(self.rows("SELECT id, status FROM ems_commands WHERE status IN ('failed', 'pending')"
                                   " ORDER BY id", "control.sqlite"), [(2, "failed"), (4, "failed"), (5, "pending")])


class TransportTest(Files):
    def setUp(self) -> None:
        super().setUp()
        self.transport = LocalTransport("x", self.dir)
        self.addCleanup(self.transport.disconnect)

    def publish(self, setpoints: dict) -> bool:
        return self.transport.publish_setpoint({"site": "x", "ts": "2026-12-23T08:00:00Z", "setpoints": setpoints})

    def test_only_setpoint_changes_are_written_without_the_live_readings(self) -> None:
        written: list[dict] = []
        real = self.transport._history.write_setpoint
        self.transport._history.write_setpoint = lambda p: (real(p), written.append(p["setpoints"]))
        q2 = {"d": {"q2": "on"}}
        for setpoints in ({**q2, "_live": {"values": 1}}, {**q2, "_live": {"values": 2}}, {}):
            self.assertTrue(self.publish(setpoints))
        self.assertEqual(written, [q2, {}])

    def test_a_failed_write_is_reported_and_tried_again(self) -> None:
        good = self.transport._history.write_setpoint

        def broken(_payload: dict) -> None:
            raise sqlite3.OperationalError("disk I/O error")

        self.transport._history.write_setpoint = broken
        with self.assertLogs("smartcampus_ems.transport.local", "ERROR"):
            self.assertFalse(self.publish({"a": 1}))
        self.transport._history.write_setpoint = good
        self.assertTrue(self.publish({"a": 1}))
        self.assertEqual(self.rows("SELECT setpoints FROM ems_setpoint"), [('{"a": 1}',)])

    def test_commands_reach_the_callback_and_get_their_answer(self) -> None:
        answered = threading.Event()

        def on_command(command: dict) -> None:
            if command["command"] == "bad":
                raise ValueError("no such relay")
            self.transport.publish_feedback({"id": command["id"], "status": "done", "result": "ok"})
            answered.set()

        self.transport.subscribe_commands(on_command)
        self.assertFalse(self.transport.connected)
        with unittest.mock.patch.object(local, "POLL_S", 0.01), self.assertLogs("smartcampus_ems", "ERROR"):
            self.transport._queue.add("x", "d", "bad")
            self.transport._queue.add("x", "d", "good", {"control": "q2"})
            self.transport.connect()
            self.assertTrue(self.transport.connected)
            self.assertTrue(answered.wait(10))
        self.assertEqual(self.rows("SELECT status, result FROM ems_commands ORDER BY id", "control.sqlite"),
                         [("failed", "no such relay"), ("done", "ok")])


if __name__ == "__main__":
    unittest.main()
