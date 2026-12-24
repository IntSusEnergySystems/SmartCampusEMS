#!/usr/bin/env python3
"""Replay recorded device exchanges through the drivers (T-REPLAY, ROADMAP R0).

Each file of tests/fixtures/registers/<type>/ holds the requests one real
driver.read() made and what the device answered, captured by
tools/capture_registers.py. The driver must make the same requests and decode
the same readings (floats within 1e-9).

Run: PYTHONPATH=src python3 -m unittest tests.test_driver_replay -v
"""

from __future__ import annotations

import copy
import importlib.util
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))

import requests  # noqa: E402

from smartcampus_ems import modbus  # noqa: E402
from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers import DRIVER_TYPES  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "capture_registers", EMS_ROOT / "tools" / "capture_registers.py")
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)

FIXTURES = sorted((EMS_ROOT / "tests" / "fixtures" / "registers").glob("*/*.json"))
NOT_IN_USE = {"eniris_api",           # cloud driver: no site uses it, no fixture
              "modbus_map",           # one fixture per map: tests/test_modbus_map.py
              "logo_s7"}              # not Modbus: tests/test_logo_s7.py


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


class ReplayTest(unittest.TestCase):
    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_every_recorded_read_is_reproduced(self):
        for path in FIXTURES:
            with self.subTest(fixture=path.name):
                tool.check(load(path))

    def test_every_recorded_channel_is_declared_with_its_unit(self):
        """T-CAT, against what the real devices answered."""
        for path in FIXTURES:
            fixture = load(path)
            declared = DRIVER_TYPES[fixture["driver"]].CHANNELS
            for channel, _, unit in fixture["readings"]:
                with self.subTest(fixture=path.name, channel=channel):
                    self.assertEqual(declared[channel].unit, unit)

    def test_every_driver_in_use_has_a_fixture(self):
        self.assertEqual({p.parent.name for p in FIXTURES}, set(DRIVER_TYPES) - NOT_IN_USE)

    def test_fixtures_hold_no_address_or_identity(self):
        for path in FIXTURES:
            with self.subTest(fixture=path.name):
                fixture = load(path)
                self.assertEqual(fixture["driver"], path.parent.name)
                self.assertLessEqual(set(fixture["device"]), {*tool.KEPT_SETTINGS, "fields"})
                before = copy.deepcopy(fixture["calls"])
                tool._scrub(fixture["driver"], fixture["device"].get("fields", {}), fixture["calls"])
                self.assertEqual(fixture["calls"], before, "not scrubbed")


class CaptureToolTest(unittest.TestCase):
    """The tool runs against live devices: it must not be able to write."""

    METER = {"driver": "eem_ma371", "dkey": "m", "device": {"channels": ["f"]},
             "calls": [{"fn": "read_holding", "unit": 1, "addr": 0x8000, "count": 24,
                        "regs": [0] * 24},
                       {"fn": "read_holding", "unit": 1, "addr": 0x8100, "count": 10,
                        "regs": [0] * 10}],
             "readings": [["f", 0.0, "Hz"]]}

    def test_every_modbus_write_is_refused_during_a_capture(self):
        self.assertGreaterEqual(set(tool.WRITE_FUNCTIONS),
                                {"write_single", "write_multiple", "write_u32", "write_sigen_s32"})
        with tool._recording([]):
            for name in tool.WRITE_FUNCTIONS:
                with self.assertRaisesRegex(RuntimeError, "read-only"):
                    getattr(modbus, name)("192.0.2.10", 1, 40000, 0)

    def test_only_http_get_is_allowed_during_a_capture(self):
        with tool._recording([]):
            for method in ("post", "put", "delete", "patch"):
                with self.assertRaisesRegex(RuntimeError, "read-only"):
                    getattr(requests.Session(), method)("http://192.0.2.10/login/")

    def test_the_modbus_functions_are_restored(self):
        before = {n: getattr(modbus, n) for n in tool.READ_FUNCTIONS + tool.WRITE_FUNCTIONS}
        with tool._recording([]):
            pass
        self.assertEqual(before, {n: getattr(modbus, n) for n in before})

    def test_an_address_the_device_has_left_is_not_used(self):
        device = DeviceConfig(dkey="m", type="eem_ma371", enabled=True, ip="192.0.2.1",
                              mac="02:00:00:00:00:AA")
        header = "IP address HW type Flags HW address Mask Device\n"
        stale = "192.0.2.5 0x1 0x0 02:00:00:00:00:aa * eth0\n"
        current = "192.0.2.6 0x1 0x2 02:00:00:00:00:aa * eth0\n"
        with tempfile.TemporaryDirectory() as tmp:
            table = Path(tmp) / "arp"
            for text, want in ((stale + current, "192.0.2.6"), (stale, "192.0.2.1")):
                table.write_text(header + text, encoding="utf-8")
                self.assertEqual(tool._address(device, table), want)

    def test_a_different_request_fails(self):
        tool.check(self.METER)
        moved = copy.deepcopy(self.METER)
        moved["calls"][0]["addr"] += 1
        with self.assertRaisesRegex(tool.ReplayError, "not in the fixture"):
            tool.check(moved)

    def test_a_request_no_longer_made_fails(self):
        extra = copy.deepcopy(self.METER)
        extra["calls"].append({"fn": "read_ro", "unit": 1, "addr": 1, "count": 1, "regs": [1]})
        with self.assertRaisesRegex(tool.ReplayError, "never requested"):
            tool.check(extra)

    def test_a_different_value_or_unit_fails(self):
        for reading in (["f", 1e-6, "Hz"], ["f", None, "Hz"], ["f", 0.0, "V"], ["g", 0.0, "Hz"]):
            wrong = {**self.METER, "readings": [reading]}
            with self.subTest(reading=reading), self.assertRaises(tool.ReplayError):
                tool.check(wrong)


if __name__ == "__main__":
    unittest.main()
