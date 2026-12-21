#!/usr/bin/env python3
"""The overview pages' Pi side: household profile, live burst, quiet value retunes.

- signals/household.py: the weekday-aligned calendar mapping, the file loader,
  the published channel, and "a broken file is no value, not a crash";
- collector live burst (`_ems`/`burst` + ``full``): the full cycle shortens,
  a `_live` block rides the setpoint mirror, telemetry keeps its cadence,
  ``stop`` ends it, and it is refused with the real-time switch off;
- the forced telemetry publish reacts to a control engaging / changing mode,
  not to a value retune (a self-consumption strategy retunes every cycle).

Run: python3 -m unittest discover -s EMS/tests -v
"""

from __future__ import annotations

import gzip
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from smartcampus_ems.signals.household import (  # noqa: E402
    HouseholdProfileService,
    build_service,
    load_profile,
    profile_index,
)
from test_strategy_collector import CollectorStrategyTest as _Base  # noqa: E402


class _Harness(unittest.TestCase):
    """The collector harness (fake driver + fake MQTT) without its tests."""
    setUp = _Base.setUp
    tearDown = _Base.tearDown
    make_config = _Base.make_config

PROFILE = EMS_ROOT / "config" / "profiles" / "household_fr2007_2750kwh.csv.gz"


class ProfileIndexTest(unittest.TestCase):
    def test_same_weekday_within_three_days(self):
        # 2026-11-25 is a Wednesday, day-of-year 329 (0-based 328).
        when = datetime(2026, 11, 25, 7, 30)
        idx = profile_index(when, 365, weekday0=0)          # 2007 starts on a Monday
        day, minute = divmod(idx, 1440)
        self.assertEqual(minute, 7 * 60 + 30)
        self.assertLessEqual(abs(day - 328), 3)
        self.assertEqual((day + 0) % 7, when.weekday())

    def test_year_edges_stay_inside_the_profile(self):
        for when in (datetime(2026, 1, 1, 0, 0), datetime(2028, 12, 31, 23, 59),
                     datetime(2027, 1, 3, 12, 0), datetime(2026, 12, 30, 12, 0)):
            day = profile_index(when, 365) // 1440
            self.assertTrue(0 <= day < 365, when)
            self.assertEqual(day % 7, when.weekday(), when)


class ProfileFileTest(unittest.TestCase):
    def test_shipped_profile_is_one_year_of_minutes_near_2750_kwh(self):
        values = load_profile(PROFILE)
        self.assertEqual(len(values), 365 * 1440)
        kwh = sum(values) / 60000.0
        self.assertAlmostEqual(kwh, 2750, delta=5)
        self.assertGreater(min(values), 0)
        self.assertLess(max(values), 5000)

    def test_service_publishes_the_current_minute(self):
        svc = build_service({"enabled": True, "file": str(PROFILE),
                             "publish_device": "signals_b49"}, EMS_ROOT)
        svc.start()
        when = datetime(2026, 11, 25, 19, 0)
        expected = load_profile(PROFILE)[profile_index(when, 365)]
        self.assertEqual(svc.value_at(when), float(expected))
        (channel, value, unit), = svc.telemetry(when)
        self.assertEqual((channel, unit), ("house_demand_w", "W"))
        self.assertEqual(value, float(expected))

    def test_broken_file_means_no_value_not_a_crash(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "p.csv.gz"
            with gzip.open(bad, "wt") as fh:
                fh.write("# header\n1\n2\n3\n")
            svc = HouseholdProfileService(enabled=True, path=bad, publish_device="s")
            svc.start()
            self.assertFalse(svc.available)
            self.assertIn("1440", svc.error)
            self.assertEqual(svc.telemetry(datetime(2026, 1, 1)), [("house_demand_w", None, "W")])

    def test_off_means_off(self):
        svc = build_service({"enabled": False, "file": str(PROFILE),
                             "publish_device": "signals_b49"}, EMS_ROOT)
        svc.start()
        self.assertEqual(svc.telemetry(), [])
        self.assertFalse(svc.available)


class LiveBurstTest(_Harness):
    """Reuses the collector harness (fake driver + fake MQTT)."""

    def _collector(self, *, realtime=True, telemetry_interval=60):
        from smartcampus_ems.collector import Collector
        cfg = self.make_config(strategy_enabled=True, telemetry_interval=telemetry_interval)
        cfg.realtime = realtime
        col = Collector(cfg)
        col._strategy.install("def step(ems):\n    pass\n")
        return col

    def _burst(self, col, **params):
        col._on_command({"id": 1, "device": "_ems", "command": "burst",
                         "params": dict({"full": True}, **params)})
        return col._mqtt.feedback[-1]

    def test_live_burst_shortens_the_cycle_and_mirrors_readings(self):
        col = self._collector()
        self.assertEqual(col._cycle_interval(), 60.0)
        fb = self._burst(col, seconds=120, interval_s=5, reason="overview")
        self.assertEqual(fb["status"], "done")
        self.assertEqual(col._cycle_interval(), 5.0)
        for _ in range(3):
            col._poll_once()
            col._apply_override()
        live = [p["setpoints"].get("_live") for p in col._mqtt.setpoints]
        live = [b for b in live if b]
        self.assertGreaterEqual(len(live), 3)                    # one per fast cycle
        self.assertEqual(live[-1]["values"]["bat_test"]["battery_soc"], 50.0)
        self.assertEqual(live[-1]["interval_s"], 5.0)
        self.assertEqual(len(col._mqtt.telemetry), 1)           # telemetry kept its cadence
        col._spool.close()

    def test_stop_ends_the_window_and_drops_the_block(self):
        col = self._collector()
        self._burst(col, seconds=120, interval_s=5)
        col._poll_once()
        fb = self._burst(col, stop=True)
        self.assertEqual(fb["status"], "done")
        self.assertEqual(col._cycle_interval(), 60.0)
        col._apply_override()
        self.assertNotIn("_live", col._mqtt.setpoints[-1]["setpoints"])
        col._spool.close()

    def test_bounds_are_enforced(self):
        col = self._collector()
        self._burst(col, seconds=99999, interval_s=0.1)
        self.assertEqual(col._live_interval, 3.0)
        self.assertLessEqual(col._live_until - __import__("time").monotonic(), 900.5)
        col._spool.close()

    def test_refused_with_the_realtime_switch_off(self):
        col = self._collector(realtime=False)
        fb = self._burst(col, seconds=60)
        self.assertEqual(fb["status"], "failed")
        self.assertEqual(col._cycle_interval(), 60.0)
        col._spool.close()


class QuietRetuneTest(_Harness):
    def test_value_retune_does_not_force_telemetry_but_rides_the_mirror(self):
        from smartcampus_ems.collector import Collector
        col = Collector(self.make_config(strategy_enabled=True, telemetry_interval=3600))
        col._pilot.set("bat_test", "battery", "auto")
        col._strategy.install("def step(ems):\n    ems.control('bat_test', 'battery').charge(1500)\n")
        col._poll_once()                                     # engages → first publish
        n = len(col._mqtt.telemetry)
        col._strategy.install("def step(ems):\n    ems.control('bat_test', 'battery').charge(1700)\n")
        col._poll_once()                                     # value retune only
        self.assertEqual(len(col._mqtt.telemetry), n)
        last = col._mqtt.setpoints[-1]["setpoints"]["bat_test"]["battery"]
        self.assertEqual(last["params"].get("power_w"), 1700)
        col._strategy.install("def step(ems):\n    ems.control('bat_test', 'battery').discharge(500)\n")
        col._poll_once()                                     # mode change → publish
        self.assertEqual(len(col._mqtt.telemetry), n + 1)
        col._spool.close()


del _Base   # its own tests are collected from their module, not twice

if __name__ == "__main__":
    unittest.main()
