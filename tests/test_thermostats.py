#!/usr/bin/env python3
"""T-THERMO: the room thermostats, scenarios on a fake clock (ROADMAP E3).

Run: PYTHONPATH=src python3 -m unittest tests.test_thermostats -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smartcampus_ems.thermostats import Thermostats, describe, parse_thermostats  # noqa: E402

ROOM = {"id": "living", "label": "Séjour", "sensor": "base/am1", "switch": "base/i1"}
MIN = 60


class Scenario(unittest.TestCase):
    """One reading a minute, unless told otherwise."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "data" / "thermostats.yaml"
        self.now = 1000.0
        self.build()

    def build(self, room: dict = ROOM, **settings) -> None:
        self.t = Thermostats(parse_thermostats({"rooms": [room], **settings}, {"base"}), self.path)

    def step(self, temperature, present=1, after: float = MIN) -> tuple:
        """(open, setpoint, reason) after a reading."""
        self.now += after
        readings = [{"device": "base", "channel": "am1", "value": temperature},
                    {"device": "base", "channel": "i1", "value": present}]
        out = {r["channel"]: r["value"] for r in self.t.update(readings, self.now)}
        room = self.t.block()["rooms"]["living"]
        self.assertEqual((out["living_open"], out["living_setpoint"]), (int(room["open"]), room["setpoint"]))
        return room["open"], room["setpoint"], room["reason"]

    def steps(self, minutes: int, temperature, present=1) -> tuple:
        for _ in range(minutes):
            last = self.step(temperature, present)
        return last


class RegulationTest(Scenario):
    def test_hysteresis(self) -> None:
        self.assertEqual(self.step(19.7), (True, 20.0, "comfort"))      # exactly at the lower edge
        self.assertEqual(self.steps(30, 20.2)[0], True)                 # stays open inside the band
        self.assertEqual(self.step(20.3)[0], False)                     # exactly at the upper edge
        self.assertEqual(self.steps(30, 19.8)[0], False)                # stays closed inside the band
        self.assertEqual(self.step(19.7)[0], True)

    def test_first_decision_inside_the_band(self) -> None:
        self.assertEqual(self.step(19.9)[0], True)
        self.build()
        self.assertEqual(self.step(20.1)[0], False)

    def test_minimum_times(self) -> None:
        self.step(19)
        self.assertEqual(self.steps(9, 21), (True, 20.0, "waiting"))
        self.assertEqual(self.step(21), (False, 20.0, "comfort"))       # ten minutes after opening
        self.assertEqual(self.steps(9, 19), (False, 20.0, "waiting"))
        self.assertEqual(self.step(19)[0], True)

    def test_a_faster_cycle_changes_nothing(self) -> None:
        self.step(19)
        for _ in range(119):
            self.assertEqual(self.step(21, after=5)[0], True)
        self.assertEqual(self.step(21, after=5)[0], False)

    def test_presence_switch(self) -> None:
        self.assertEqual(self.step(17, present=0), (False, 16.0, "reduced"))
        self.assertEqual(self.steps(10, 17, present=1), (True, 20.0, "comfort"))
        self.assertEqual(self.steps(10, 17, present=0), (False, 16.0, "reduced"))

    def test_a_switch_that_cannot_be_read_counts_as_open(self) -> None:
        self.step(18, present=1)
        self.assertEqual(self.steps(5, 18, present=None)[1], 20.0)      # for five minutes, the last one
        self.assertEqual(self.step(18, present=None)[1], 16.0)

    def test_a_room_without_switch_is_always_occupied(self) -> None:
        self.build({k: v for k, v in ROOM.items() if k != "switch"})
        self.assertEqual(self.step(18), (True, 20.0, "comfort"))


class FaultTest(Scenario):
    def test_a_lost_sensor_opens_the_room(self) -> None:
        self.assertEqual(self.step(22)[0], False)
        for value in (None, 187.0, -41.0, None, 80.0):                  # what an open input gives
            self.assertEqual(self.step(value), (False, 20.0, "comfort"))
        self.assertEqual(self.step(None), (True, 20.0, "no_sensor"))
        self.assertEqual(self.t.alerts()[0]["status"], "active")
        self.assertIn("Séjour", self.t.alerts()[0]["message"])

    def test_and_closes_again_after_its_minimum_time(self) -> None:
        self.assertEqual(self.step(None)[2], "no_sensor")               # never seen since the start
        self.assertEqual(self.step(22), (True, 20.0, "waiting"))
        self.assertEqual(self.steps(9, 22)[0], False)
        self.assertEqual(self.t.alerts()[0]["status"], "ok")

    def test_the_channel_disappears(self) -> None:
        self.step(22)
        self.now += 6 * MIN
        self.t.update([], self.now)
        self.assertEqual(self.t.block()["rooms"]["living"]["reason"], "no_sensor")


class SeasonTest(Scenario):
    def test_away_is_frost_protection_whatever_the_switch(self) -> None:
        self.t.settings.change({"season": "away"})
        self.assertEqual(self.step(12), (False, 8.0, "away"))
        self.assertEqual(self.steps(10, 7.5), (True, 8.0, "away"))

    def test_summer_closes_everything_at_once(self) -> None:
        self.assertEqual(self.step(18)[0], True)
        self.t.settings.change({"season": "summer"})
        self.assertEqual(self.step(18), (False, None, "summer"))
        self.assertEqual(self.step(None), (False, None, "summer"))
        self.assertEqual(self.t.alerts()[0]["status"], "ok")

    def test_a_setting_acts_between_two_cycles(self) -> None:
        self.step(17, present=0)
        self.t.settings.change({"room": "living", "reduced": 18})
        self.t.decide(self.now + 11 * MIN - 1)
        self.assertEqual(self.t.block()["rooms"]["living"]["setpoint"], 18.0)


class WindowTest(Scenario):
    WINDOW = {"drop": 1.0, "within_s": 300, "closed_s": 1200}

    def test_a_fast_fall_closes_for_twenty_minutes(self) -> None:
        self.build(window=self.WINDOW)
        self.steps(12, 19.5)
        self.assertEqual(self.step(18.4), (False, 20.0, "window"))
        self.assertEqual(self.steps(19, 18.4), (False, 20.0, "window"))
        self.assertEqual(self.step(18.4), (True, 20.0, "comfort"))

    def test_a_second_fall_starts_the_pause_again(self) -> None:
        self.build(window=self.WINDOW)
        self.steps(12, 19.5)
        self.step(18.4)
        self.assertEqual(self.steps(20, 17), (False, 20.0, "window"))
        self.assertEqual(self.step(17), (True, 20.0, "comfort"))

    def test_but_never_down_to_frost(self) -> None:
        self.build(window=self.WINDOW)
        self.steps(12, 9.5, present=0)
        self.assertEqual(self.steps(10, 7.9, present=0)[0], True)

    def test_a_slow_fall_is_not_a_window(self) -> None:
        self.build(window=self.WINDOW)
        for tenth in range(40):
            self.assertNotEqual(self.step(20 - tenth / 10)[2], "window")

    def test_off_unless_written(self) -> None:
        self.steps(12, 19.5)
        self.assertEqual(self.step(17)[2], "comfort")


class SimulatedRoomTest(unittest.TestCase):
    def test_a_day(self) -> None:
        """It warms up to the setpoint, stays in the band, and rests at night."""
        rooms = [{"id": "attic", "label": "Grenier", "simulated": {"start": 17, "outside": 5, "occupied": [7, 22]}}]
        with tempfile.TemporaryDirectory() as tmp:
            t = Thermostats(parse_thermostats({"rooms": rooms}, set()), Path(tmp) / "t.yaml")
            day, changes, last = {}, 0, None
            for minute in range(24 * 60):
                out = {r["channel"]: r["value"] for r in t.update([], 60.0 * minute, minute / 60)}
                day[minute] = out
                changes += last is not None and out["attic_open"] != last
                last = out["attic_open"]
        self.assertEqual((day[0]["attic_present"], day[0]["attic_setpoint"]), (0, 16.0))
        self.assertEqual((day[12 * 60]["attic_present"], day[12 * 60]["attic_setpoint"]), (1, 20.0))
        for minute in range(12 * 60, 22 * 60):
            self.assertTrue(19.6 <= day[minute]["attic_temperature"] <= 20.4, (minute, day[minute]))
        self.assertLess(day[24 * 60 - 1]["attic_temperature"], 20)
        self.assertLess(changes, 24)
        self.assertEqual(set(day[0]), set(t.channels()))

    def test_nothing_measured_is_mixed_in(self) -> None:
        for extra in ({"sensor": "base/am1"}, {"switch": "base/i1"}):
            with self.subTest(extra), self.assertRaisesRegex(ValueError, "either simulated or measured"):
                parse_thermostats({"rooms": [{"id": "attic", "simulated": {}, **extra}]}, {"base"})
        for bad in (True, {"occupied": 7}, {"occupied": [7, 25]}, {"start": "17"}, {"tau": 1}):
            with self.subTest(bad), self.assertRaises(ValueError):
                parse_thermostats({"rooms": [{"id": "attic", "simulated": bad}]}, set())


class SettingsTest(Scenario):
    def test_kept_across_a_restart(self) -> None:
        self.t.settings.change({"room": "living", "comfort": 21.5, "reduced": 17})
        self.t.settings.change({"season": "away"})
        self.build()
        self.t.decide(self.now)
        block = self.t.block()
        self.assertEqual((block["season"], block["rooms"]["living"]["comfort"], block["rooms"]["living"]["reduced"]),
                         ("away", 21.5, 17.0))

    def test_refused_and_nothing_changes(self) -> None:
        for params in ({}, {"room": "living"}, {"season": "away", "room": "living"}, {"room": "living", "valve": 1},
                       {"room": "attic", "comfort": 20}, {"season": "winter"}, {"season": ["away"]}, {"room": "living", "comfort": 30},
                       {"room": "living", "comfort": "20"}, {"room": "living", "reduced": 21},
                       {"room": "living", "frost": 0}, {"room": "living", "comfort": float("nan")}):
            with self.subTest(params), self.assertRaises(ValueError):
                self.t.settings.change(params)
        self.assertFalse(self.path.exists())

    def test_a_broken_file_changes_nothing(self) -> None:
        self.t.settings.change({"room": "living", "comfort": 21})
        self.t.decide(self.now)
        for i, text in enumerate(("rooms: [", "season: winter\n", "rooms: {living: {comfort: 99}}\n", "- 1\n", "rooms: 3\n")):
            self.path.write_text(text, encoding="utf-8")
            os.utime(self.path, (i, i))
            with self.subTest(text), self.assertLogs("smartcampus_ems.thermostats", "WARNING"):
                self.t.decide(self.now)
            self.assertEqual(self.t.block()["rooms"]["living"]["comfort"], 21.0)


class DescribeTest(Scenario):
    def test_what_a_page_receives(self) -> None:
        self.step(18.5)
        cfg = parse_thermostats({"rooms": [ROOM]}, {"base"})
        latest = {("base", "am1"): (18.5, 1700000000), ("base", "i1"): (1, 1700000000)}
        room = describe(cfg, self.t.block(), latest)["rooms"][0]
        self.assertEqual({k: room[k] for k in ("temperature", "present", "open", "setpoint", "simulated", "comfort")},
                         {"temperature": 18.5, "present": 1, "open": True, "setpoint": 20.0, "simulated": False, "comfort": 20.0})
        before = describe(cfg, {}, {})                          # the EMS has not run yet
        self.assertEqual((before["season"], before["rooms"][0]["temperature"], before["dry_run"]), (None, None, True))


class ConfigTest(unittest.TestCase):
    def test_absent(self) -> None:
        self.assertIsNone(parse_thermostats(None, set()))
        off = Thermostats(None, Path("nowhere"))
        self.assertEqual((off.enabled, off.update([]), off.block(), off.alerts(), off.channels()), (False, [], None, [], {}))

    def test_an_output_is_refused(self) -> None:
        """Dry run: this version must not look as if it could drive a valve."""
        for key in ("valve", "output", "control"):
            with self.subTest(key), self.assertRaisesRegex(ValueError, "drives no output"):
                parse_thermostats({"rooms": [{**ROOM, key: "base/q1"}]}, {"base"})

    def test_mistakes(self) -> None:
        for raw in ([], {}, {"rooms": "x"}, {"rooms": ["x"]}, {"rooms": [{**ROOM, "id": "Living room"}]},
                    {"rooms": [ROOM, ROOM]}, {"rooms": [{**ROOM, "sensor": "am1"}]}, {"rooms": [{**ROOM, "sensor": "x/am1"}]},
                    {"rooms": [{**ROOM, "switch": "x/i1"}]}, {"rooms": [{**ROOM, "colour": 1}]},
                    {"rooms": [ROOM], "hysteresis": 0}, {"rooms": [ROOM], "min_on_s": "10"}, {"rooms": [ROOM], "minimum": 1},
                    {"rooms": [ROOM], "valid": [50, -10]}, {"rooms": [ROOM], "window": {"within_s": 60}}):
            with self.subTest(raw), self.assertRaises(ValueError):
                parse_thermostats(raw, {"base"})


if __name__ == "__main__":
    unittest.main()
