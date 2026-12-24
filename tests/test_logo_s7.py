#!/usr/bin/env python3
"""T-LOGO: the LOGO! driver on a fake LOGO! that answers over TCP.

Run: PYTHONPATH=src python3 -m unittest tests.test_logo_s7 -v
"""

from __future__ import annotations

import logging
import struct
import sys
import unittest
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "src")]

from fake_logo import FakeLogo  # noqa: E402

from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers.logo_s7 import LogoS7Driver  # noqa: E402
from smartcampus_ems.s7 import S7Error  # noqa: E402


class LogoDriverTest(unittest.TestCase):
    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.logo = FakeLogo()
        self.addCleanup(self.logo.close)

    def driver(self, **options) -> LogoS7Driver:
        options.setdefault("rtd", [1, 2, 3])
        return LogoS7Driver(DeviceConfig(dkey="logo", type="logo_s7", enabled=True, ip="127.0.0.1",
                                         port=self.logo.port, timeout_s=1, options=options))

    def test_nothing_connected_is_reachable_and_every_channel_is_empty(self) -> None:
        driver = self.driver()
        self.assertEqual(driver.read(), [("am1", None, "°C"), ("am2", None, "°C"), ("am3", None, "°C")])
        self.assertTrue(driver.reachable())

    def test_undeclared_sensor_appears_by_itself(self) -> None:
        driver = self.driver(rtd=[2])
        logging.disable(logging.NOTSET)
        self.logo.set_sensor(2, -3.5)
        with self.assertLogs("smartcampus_ems.drivers.logo_s7", "INFO") as logs:
            self.assertEqual(driver.read(), [("am2", -3.5, "°C")])
            driver.read()
        self.assertEqual(len(logs.output), 1)       # announced once
        self.logo.set_sensor(2, None)
        self.assertEqual(driver.read(), [("am2", None, "°C")])

    def test_what_real_bases_answered(self) -> None:
        """Read on 2026-12-24 (AI1-AI8, then AM1-AM8): one Pt1000 on AI1, and a base
        whose first inputs are not RTD ones."""
        for rtd, ai, am, expected in (
            (range(1, 9), (243, 0, 0, 0, 0, 0, 0, 0), (108, *[-500] * 7), [10.8] + [None] * 7),
            ((7, 8), (0, 0, 5, 4, 5, 5, 0, 0), (0, 0, -144, -145, -144, -144, -500, -500), [None, None]),
        ):
            struct.pack_into(">8h", self.logo.memory, 1032, *ai)
            struct.pack_into(">8h", self.logo.memory, 1118, *am)
            self.assertEqual([value for _, value, _ in self.driver(rtd=list(rtd)).read()], expected)

    def test_channel_outside_the_rtd_list_is_ignored(self) -> None:
        self.logo.set_sensor(5, 20.0)
        self.assertEqual(self.driver(rtd=[1]).read(), [("am1", None, "°C")])

    def test_declared_sensor_offset_and_out_of_range(self) -> None:
        driver = self.driver(rtd=[1], sensors={"am1": {"label": "Ballon", "offset": -0.4}})
        self.logo.set_sensor(1, 35.0)
        self.assertEqual(driver.read(), [("am1", 34.6, "°C")])
        self.logo.set_sensor(1, None)
        self.assertEqual(driver.read(), [("am1", None, "°C")])
        self.assertTrue(driver.reachable())

    def test_unreachable_base(self) -> None:
        driver = self.driver(rtd=[1, 2], sensors={"am1": None})
        self.logo.close()
        self.assertEqual(driver.read(), [("am1", None, "°C"), ("am2", None, "°C")])
        self.assertFalse(driver.reachable())

    def test_digital_inputs(self) -> None:
        self.logo.memory[1025] = 0b10
        self.assertEqual(self.driver(rtd=[], inputs={"i1": None, "i10": None}).read(),
                         [("i1", 0, ""), ("i10", 1, "")])

    def test_channels_are_declared_with_the_labels_of_the_registry(self) -> None:
        driver = self.driver(rtd=[1, 2], sensors={"am1": {"label": "Ballon"}},
                             inputs={"i1": {"label": "Présence RDC"}, "i2": None}, outputs=[3])
        self.logo.set_sensor(1, 35.0)
        self.logo.set_sensor(2, 20.0)
        declared = driver.channels()
        self.assertEqual({k: (c.label, c.kind) for k, c in declared.items()},
                         {"am1": ("Ballon", "temperature"), "am2": ("AM2 (non déclarée)", "temperature"),
                          "i1": ("Présence RDC", "state"), "i2": ("Entrée I2", "state"),
                          "q3": ("Relais Q3", "state")})
        self.assertEqual({(name, unit) for name, _, unit in driver.read()},
                         {(name, c.unit) for name, c in declared.items()})

    def test_read_only_without_outputs(self) -> None:
        driver = self.driver()
        driver.read()
        self.assertEqual(driver.controls(), {})
        self.assertFalse(driver.supports("restore"))
        for command in ("q1_on", "restore"):
            with self.assertRaises(ValueError):
                driver.execute(command, {"control": "q1"})
        self.assertEqual(self.logo.writes, [])

    def test_outputs_at_rest_once_then_driven(self) -> None:
        self.logo.memory[1064] = 0b1011
        driver = self.driver(rtd=[], outputs=[1, 3])
        self.assertEqual(driver.read(), [("q1", 0, ""), ("q3", 0, "")])
        self.assertEqual(self.logo.memory[1064], 0b1010)   # Q2 and Q4 are not ours: untouched
        driver.execute("q3_on", {})
        self.assertEqual(self.logo.memory[1064], 0b1110)
        writes = len(self.logo.writes)
        driver.execute("q3_on", {})
        driver.read()
        self.assertEqual(len(self.logo.writes), writes)    # nothing to change: nothing written
        with self.assertRaises(ValueError):
            driver.execute("q2_on", {})
        driver.execute("restore", {"control": "q3"})
        self.assertEqual(self.logo.memory[1064], 0b1010)

    def test_output_driven_by_the_program_is_an_error(self) -> None:
        self.logo.frozen_outputs = True
        with self.assertRaises(S7Error):
            self.driver(outputs=[1]).execute("q1_on", {})

    def test_heartbeat(self) -> None:
        """Toggled, after the relays are at rest; no order can reach it."""
        self.logo.memory[1064] = 0b1
        driver = self.driver(rtd=[], outputs=[1], heartbeat=7)
        self.assertTrue(driver.beats)
        with self.assertRaisesRegex(S7Error, "at rest"):
            driver.beat()
        self.assertEqual(driver.read(), [("q1", 0, "")])
        seen = []
        for _ in range(3):
            driver.beat()
            seen.append(self.logo.memory[1064])
        self.assertEqual(seen, [0b1000000, 0, 0b1000000])
        self.assertEqual(list(driver.controls()), ["q1"])
        with self.assertRaises(ValueError):
            driver.execute("q7_on", {})
        self.logo.frozen_outputs = True
        with self.assertRaises(S7Error):
            driver.beat()
        self.assertFalse(self.driver().beats)

    def test_configuration_errors(self) -> None:
        for bad in ({"heartbeat": 21}, {"heartbeat": True}, {"heartbeat": "q7"}, {"heartbeat": 7, "outputs": [7]},
                    {"sensors": {"am5": None}}, {"sensors": {"t1": None}}, {"outputs": [21]}, {"rtd": [9]}):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.driver(**bad)


if __name__ == "__main__":
    unittest.main()
