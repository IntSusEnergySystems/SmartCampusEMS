#!/usr/bin/env python3
"""T-BEAT: the heartbeat of a guard relay and the systemd watchdog. The collector runs
its real loop on the fake site and clock of test_collector_characterisation.py.

Run: PYTHONPATH=src python3 -m unittest tests.test_heartbeat -v
"""

from __future__ import annotations

import itertools
import json
import os
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_collector_characterisation as fake  # noqa: E402  (stubs paho when missing)
from test_snapshot import play  # noqa: E402

from smartcampus_ems import top  # noqa: E402
from smartcampus_ems.heartbeat import Watchdog  # noqa: E402
from smartcampus_ems.scheduler import SchedulerMixin  # noqa: E402


class Guarded(fake.FakeDriver):
    """The « bat » device has a guard relay."""

    def __init__(self, device, site) -> None:
        super().__init__(device, site)
        self.beats = device.dkey == "bat"

    def beat(self) -> None:
        if "bat" in self.site.dead:
            raise OSError("no answer")
        self.site.log("beat")


class HeartbeatTest(unittest.TestCase):
    def play(self, sc: fake.Scenario, at=()):
        with mock.patch.object(fake, "FakeDriver", Guarded):
            snapshots, text = play(sc, at=at)
        self.events = [json.loads(line) for line in text.split("\n--- ")[0].splitlines()]
        return snapshots, [e[0] for e in self.events if e[1] == "beat"]

    def gaps(self, beats: list[float]) -> list[int]:
        return [round(b - a) for a, b in zip(beats, beats[1:])]

    def test_every_minute_whatever_the_cadence(self) -> None:
        live = {"full": True, "seconds": 300, "interval_s": 5}
        slow = "def step(ems):\n    ems.set_interval(290)\n"
        for name, sc in (
            ("one a minute", fake.Scenario("meter", "bat", until=400)),
            ("a cycle every 5 s", fake.Scenario("meter", "bat", until=400, realtime=True).command(20, "_ems", "burst", **live)),
            ("a cycle every 290 s", fake.Scenario("meter", "bat", until=400, strategy=slow)),
        ):
            with self.subTest(name):
                _, beats = self.play(sc)
                self.assertLess(beats[0], 2)
                self.assertEqual(self.gaps(beats), [60] * 6)

    def test_never_before_the_first_cycle_is_done(self) -> None:
        self.play(fake.Scenario("meter", "bat", until=5))
        kinds = [e[1] for e in self.events]
        self.assertGreater(kinds.index("beat"), max(i for i, k in enumerate(kinds) if k == "read"))

    def test_a_cycle_that_fails_stops_it(self) -> None:
        """The loop turns but decides nothing: the guard relay must fall."""
        real, site = SchedulerMixin._read_cycle, {}

        def read(col):
            if site.get("broken"):
                raise RuntimeError("bug")
            return real(col)

        sc = (fake.Scenario("meter", "bat", until=600)
              .at(100, lambda _: site.update(broken=True)).at(400, lambda _: site.update(broken=False)))
        with mock.patch.object(SchedulerMixin, "_read_cycle", read):
            _, beats = self.play(sc)
        self.assertFalse([b for b in beats if 121 < b < 420])
        self.assertGreater(len([b for b in beats if b >= 420]), 2)

    def test_a_silent_device(self) -> None:
        """Tried again every 10 s, said once in the journal, shown, then back by itself."""
        sc = (fake.Scenario("meter", "bat", until=400)
              .at(100, lambda s: s.dead.add("bat")).at(214, lambda s: s.dead.clear()))
        (good, bad), beats = self.play(sc, at=[90, 200])
        self.assertEqual(self.gaps(beats)[0], 60)
        self.assertTrue(any(214 <= b <= 225 for b in beats), beats)
        errors = [e[2] for e in self.events if e[1] == "error"]
        self.assertEqual(errors, ["bat: heartbeat failed: no answer"])
        alerts = [a["status"] for e in self.events if e[1] == "telemetry"
                  for a in e[2]["alerts"] if a["id"] == "heartbeat_bat"]
        self.assertEqual([k for k, _ in itertools.groupby(alerts)], ["ok", "active", "ok"])
        self.assertEqual([(s["heartbeat"][0]["device"], s["heartbeat"][0]["ok"]) for s in (good, bad)],
                         [("bat", True), ("bat", False)])
        for snap, shown in ((good, "battement ✓"), (bad, "battement ✗ bat")):
            line = "".join(t for t, _ in top.header(snap, top.State(), snap["ts"])[0])
            self.assertIn(shown, line)

    def test_a_site_without_guard_relay(self) -> None:
        (snap,), text = play(fake.Scenario("meter", "bat", until=70), at=[65])
        self.assertEqual(snap["heartbeat"], [])
        self.assertNotIn("heartbeat", text)
        self.assertNotIn("battement", "".join(t for t, _ in top.header(snap, top.State(), snap["ts"])[0]))


class WatchdogTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.address = str(Path(tmp.name) / "notify")
        self.systemd = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.systemd.close)
        self.systemd.bind(self.address)
        self.systemd.setblocking(False)

    def env(self, **more: str) -> dict[str, str]:
        return {"NOTIFY_SOCKET": self.address, "WATCHDOG_USEC": "90000000", **more}

    def received(self) -> int:
        n = 0
        while True:
            try:
                self.assertEqual(self.systemd.recv(100), b"WATCHDOG=1")
                n += 1
            except BlockingIOError:
                return n

    def test_fed_three_times_per_period(self) -> None:
        with mock.patch("time.monotonic", return_value=1000.0) as clock:
            watchdog = Watchdog(self.env(WATCHDOG_PID=str(os.getpid())))
            for clock.return_value, expected in ((1000.0, 1), (1029.0, 0), (1030.0, 1), (1031.0, 0)):
                watchdog.feed()
                self.assertEqual(self.received(), expected)
            self.assertEqual(watchdog.wait_s(), 29.0)

    def test_silent_when_not_asked(self) -> None:
        for env in ({}, {"NOTIFY_SOCKET": self.address}, self.env(WATCHDOG_PID="1")):
            watchdog = Watchdog(env)
            watchdog.feed()
            self.assertIsNone(watchdog.wait_s())
        self.assertEqual(self.received(), 0)

    def test_systemd_gone(self) -> None:
        with self.assertLogs("smartcampus_ems.heartbeat", "WARNING"):
            Watchdog(self.env(NOTIFY_SOCKET=self.address + "x")).feed()

    def test_the_main_loop_feeds_it_also_while_it_sleeps(self) -> None:
        fed = []
        with mock.patch.dict(os.environ, self.env()), \
                mock.patch.object(Watchdog, "feed", lambda self: (fed.append(1), real(self))):
            fake.play(fake.Scenario("meter", until=280))
        # 5 cycles of 60 s: 30 s apart at most, so at least twice a minute.
        self.assertGreaterEqual(self.received(), 10)


real = Watchdog.feed

if __name__ == "__main__":
    unittest.main()
