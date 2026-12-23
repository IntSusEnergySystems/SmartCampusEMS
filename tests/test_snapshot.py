#!/usr/bin/env python3
"""The snapshot file of ems-top, its fast-mode requests, and a prompt stop (T-TOP).

The collector runs its real loop on the fake site and clock of
test_collector_characterisation.py; one test uses the real clock and signal.

Run: PYTHONPATH=src python3 -m unittest tests.test_snapshot -v
"""

from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_collector_characterisation as fake  # noqa: E402  (stubs paho when missing)

from smartcampus_ems import collector as collector_mod  # noqa: E402
from smartcampus_ems.channels import Channel  # noqa: E402
from smartcampus_ems.snapshot import ChannelLog, FastRequests, request_path  # noqa: E402

# The contract with ems-top (docs/ems_top.md). Adding a key is fine; removing
# or renaming one needs a new `format`.
KEYS = {
    "": {"format", "site", "version", "started_at", "ts", "cycles", "cycle_s", "interval_s",
         "base_interval_s", "realtime", "fast_until", "transport", "buses", "devices",
         "energy_since", "readings", "roles", "controls", "strategy", "alerts"},
    "buses": {"name", "devices", "silent", "read_s"},
    "devices": {"dkey", "label", "type", "ok", "interval_s"},
    "readings": {"device", "channel", "value", "unit", "ts", "label", "kind", "sign"},
    "controls": {"device", "control", "label", "pilot", "applied"},
    "alerts": {"id", "severity", "message"},
}


def play(scenario: fake.Scenario, at: list[float] = (), snapshot: bool = True) -> tuple[list[dict], str]:
    """The snapshot at each moment of ``at``, and the events of the run."""
    seen: list[dict] = []
    real_config = fake.make_config

    def config(sc, root):
        cfg = real_config(sc, root)
        if snapshot:
            cfg.snapshot_path = root / "run/snapshot.json"
        return cfg

    for t in at:
        scenario.at(t, lambda site: seen.append(json.loads((site.root / "run/snapshot.json").read_text())))
    # The watcher's thread would run on the fake clock; it has its own tests.
    with mock.patch.object(fake, "make_config", config), mock.patch.object(FastRequests, "start"):
        events = fake.play(scenario)
    return seen, events


class SnapshotTest(unittest.TestCase):
    def test_format(self) -> None:
        (snap,), _ = play(fake.Scenario("meter", "bat", until=70, alerts=True, strategy=fake.STRATEGY)
                          .at(0.1, lambda site: site.dead.add("meter")), at=[65])
        self.assertEqual(snap["format"], 1)
        self.assertLessEqual(KEYS[""], set(snap))
        for name, keys in KEYS.items():
            if name:
                self.assertTrue(snap[name], name)
                self.assertLessEqual(keys, set(snap[name][0]), name)

    def test_content(self) -> None:
        sc = (fake.Scenario("meter", "bat", until=200, alerts=True)
              .command(20, "bat", "charge", value=2000, duration_s=600)
              .at(90, lambda site: site.dead.add("meter")))
        (first, engaged, silent), _ = play(sc, at=[10, 21, 130])
        self.assertEqual([d["ok"] for d in first["devices"]], [True, True])
        self.assertEqual(first["alerts"], [])
        self.assertIsNone(first["controls"][0]["applied"])
        # A command shows at once, not at the next cycle.
        applied = engaged["controls"][0]["applied"]
        self.assertEqual((applied["mode"], applied["params"]), ("charge", {"power_w": 2000}))
        self.assertEqual(engaged["cycles"], first["cycles"])
        # A silent device: no value, but when it last had one.
        self.assertEqual([d["ok"] for d in silent["devices"]], [False, True])
        self.assertEqual([b["silent"] for b in silent["buses"]], [["meter"], []])
        self.assertEqual([a["message"] for a in silent["alerts"]], ["1/2: METER"])
        meter = next(r for r in silent["readings"] if r["device"] == "meter")
        self.assertIsNone(meter["value"])
        self.assertAlmostEqual(meter["ts"], fake.START.timestamp() + 60, delta=2)
        self.assertEqual(meter["trend"][-3:], [100, 200, None])

    def test_nothing_else_changes(self) -> None:
        """Same reads, writes, telemetry and mirror with and without the file."""
        for name in ("2_setpoint_with_expiry", "3_realtime_burst", "4_live_mode", "7_broker_down"):
            with self.subTest(name):
                _, events = play(fake.scenarios()[name])
                self.assertEqual(events, (fake.GOLDEN / f"{name}.txt").read_text(encoding="utf-8"))

    def test_burst_refreshes_the_readings(self) -> None:
        sc = fake.Scenario("meter", "dc", until=58, realtime=True).command(20, "dc", "charge", value=5000)
        (before, after), _ = play(sc, at=[15, 45])
        value = [next(r["value"] for r in s["readings"] if (r["device"], r["channel"]) == ("dc", "power"))
                 for s in (before, after)]
        self.assertGreater(value[1], value[0])
        self.assertEqual(before["cycles"], after["cycles"])

    def test_removed_at_the_end(self) -> None:
        root = []
        play(fake.Scenario("meter", until=20).at(10, lambda site: root.append(site.root)))
        self.assertFalse((root[0] / "run/snapshot.json").exists())

    def test_a_write_error_does_not_stop_the_cycle(self) -> None:
        def block(site) -> None:
            (site.root / "run/snapshot.json").unlink()
            (site.root / "run").rmdir()
            (site.root / "run").write_text("a file where the folder was")
        _, events = play(fake.Scenario("meter", until=200).at(10, block))
        self.assertEqual(events.count('"read", "meter"'), 4)
        self.assertEqual(events.count("not written"), 1)        # said once

    def test_off_by_default(self) -> None:
        roots = []
        play(fake.Scenario("meter", until=20).at(10, lambda site: roots.append(list(site.root.rglob("*")))),
             snapshot=False)
        self.assertFalse([p for p in roots[0] if "snapshot" in p.name])


class ChannelLogTest(unittest.TestCase):
    def feed(self, log: ChannelLog, clock: list[float], *points: tuple[float, float | None]) -> dict:
        for t, value in points:
            clock[0] = t
            log.add([{"device": "m", "channel": "p", "value": value, "unit": "W"}])
        return log.export()[0]

    def test_energy_and_trend(self) -> None:
        noon = time.mktime((2026, 1, 15, 12, 0, 0, 0, 0, -1))
        clock = [noon]
        with mock.patch("time.time", lambda: clock[0]):
            row = self.feed(ChannelLog(), clock, *[(noon + 60 * i, 6000.0) for i in range(11)])
            self.assertAlmostEqual(row["today_kwh"], 1.0)
            self.assertEqual(row["trend"], [6000] * 10)
            # Nothing is counted across a failure or a long hole.
            row = self.feed(ChannelLog(), clock, (noon, 6000.0), (noon + 60, None), (noon + 120, 6000.0),
                            (noon + 9000, 6000.0))
            self.assertEqual(row["today_kwh"], 0)
            row = self.feed(ChannelLog(), clock, (noon, 1000.0), (noon + 60, float("nan")), (noon + 120, 0.0))
            self.assertEqual(row["today_kwh"], 0)

    def test_declared_channels(self) -> None:
        """A limit in W is not a power: no energy, no trend."""
        log = ChannelLog({"m": {"max": Channel("W", "Limite", "other", "+ charge"), "p": Channel("W", "P", "power")}})
        log.add([{"device": "m", "channel": c, "value": 1.0, "unit": u}
                 for c, u in (("max", "W"), ("p", "W"), ("t", "°C"))])
        rows = {r["channel"]: r for r in log.export()}
        self.assertEqual((rows["max"]["label"], rows["max"]["kind"], rows["max"]["sign"]), ("Limite", "other", "+ charge"))
        self.assertNotIn("trend", rows["max"])
        self.assertIn("trend", rows["p"])
        self.assertEqual((rows["t"]["label"], rows["t"]["kind"]), ("", "temperature"))

    def test_a_new_day_starts_at_zero(self) -> None:
        midnight = time.mktime((2026, 1, 16, 0, 0, 0, 0, 0, -1))
        clock = [midnight - 3600]
        with mock.patch("time.time", lambda: clock[0]):
            log = ChannelLog()
            self.feed(log, clock, (midnight - 1200, 3000.0), (midnight - 60, 3000.0))
            self.assertLess(log.energy_since, midnight)
            row = self.feed(log, clock, (midnight + 60, 3000.0), (midnight + 1260, 3000.0))
            self.assertEqual(log.energy_since, midnight)
            self.assertAlmostEqual(row["today_kwh"], 1.1)       # 2 min over midnight + 20 min


class FastRequestTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = request_path(Path(tmp.name) / "run/snapshot.json")
        self.got: list[dict] = []
        self.requests = FastRequests(self.path, self.got.append)
        with mock.patch.object(threading.Thread, "start"):
            self.requests.start()

    def write(self, text: str, age: float = 0) -> None:
        self.path.write_text(text)
        stamp = time.time() - age
        os.utime(self.path, (stamp, stamp))

    def test_requests(self) -> None:
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o664)
        self.requests.check()
        self.assertEqual(self.got, [])                          # the file as created asks nothing
        self.write('{"seconds": 30}')
        self.requests.check()
        self.requests.check()
        self.assertEqual(self.got, [{"seconds": 30}])           # once per request
        for text, age in (('{"seconds": 30}', 300), ("", 0), ("{", 1), ("[1]", 2), ("\xff\xfe", 3)):
            self.write(text, age)
            self.requests.check()
        self.assertEqual(len(self.got), 1)
        self.path.unlink()
        self.requests.check()

    def test_effect_on_the_collector(self) -> None:
        """30 s of full cycles at the pace asked, within the bounds of « Mode rapide »."""
        for realtime, reads in ((True, 2 + 10), (False, 2)):
            with self.subTest(realtime=realtime):
                sc = fake.Scenario("meter", until=115, realtime=realtime)
                cols = []
                init = collector_mod.Collector.__init__

                def keep(col, config):
                    init(col, config)
                    cols.append(col)
                sc.at(20, lambda site: cols[0]._on_fast_request({"interval_s": 1, "seconds": 30}))
                with mock.patch.object(collector_mod.Collector, "__init__", keep):
                    _, events = play(sc)
                self.assertAlmostEqual(events.count('"read", "meter"'), reads, delta=1 if realtime else 0)


class StopTest(unittest.TestCase):
    def test_sigterm_ends_the_sleep(self) -> None:
        """The loop sleeps up to a cycle (60 s here): a stop must not wait for it."""
        old = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)}
        self.addCleanup(lambda: [signal.signal(s, h) for s, h in old.items()])
        site = fake.Site()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(collector_mod, "create_driver", lambda dev: fake.FakeDriver(dev, site)), \
                mock.patch.object(collector_mod, "MqttTransport", lambda *a, **k: fake.FakeMqtt(site)):
            col = collector_mod.Collector(fake.make_config(fake.Scenario("meter", until=0), Path(tmp)))
            timer = threading.Timer(0.5, os.kill, (os.getpid(), signal.SIGTERM))
            timer.start()
            started = time.monotonic()
            col.run()
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()
