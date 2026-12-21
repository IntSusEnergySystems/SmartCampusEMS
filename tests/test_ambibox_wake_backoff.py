#!/usr/bin/env python3
"""The Ambibox driver no longer wakes a paused session every 2 s.

2026-12-03, ID. Buzz V2G test: a 1 kW discharge was held to keep the session
alive. The car paused every 2–5 min; the hold re-ran every 2 s and each run
sent wake_up while the cached session state still read Paused. After 26 min of
that cycling the wallbox went to Error (replug required) — the « rapid session
cycling » of docs/V2G_charging.md §6. The driver now wakes at most once a
minute and three times per 15 min for the same command; a new command or a
release starts afresh; an explicit wake_up order is never held back.

Run: python3 -m unittest discover -s EMS/tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems import modbus  # noqa: E402
from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers import ambibox  # noqa: E402
from smartcampus_ems.drivers.ambibox import AmbiboxDriver  # noqa: E402

PAUSED, CHARGE_LOOP = 7, 5
WAKE_ADDR = 3000 + 2


class WakeBackoff(unittest.TestCase):
    def setUp(self) -> None:
        self.drv = AmbiboxDriver(DeviceConfig(dkey="ambibox_b49", type="ambibox",
                                              enabled=True, ip="10.0.0.154"))
        self.drv._session_state = PAUSED
        self.clock = 1000.0
        self.writes: list[tuple[int, tuple[int, ...]]] = []
        self.patchers = [
            patch.object(modbus, "write_multiple",
                         lambda ip, uid, addr, words, **kw: self.writes.append((addr, tuple(words)))),
            patch.object(ambibox.time, "monotonic", lambda: self.clock),
        ]
        for p in self.patchers:
            p.start()

    def tearDown(self) -> None:
        for p in self.patchers:
            p.stop()

    def wakes(self) -> int:
        return sum(1 for addr, _w in self.writes if addr == WAKE_ADDR)

    def hold(self, command: str, seconds: float, power_w: int = 1000) -> None:
        """The setpoint hold: execute every 2 s for `seconds`."""
        end = self.clock + seconds
        while self.clock < end:
            self.drv.execute(command, {"power_w": power_w})
            self.clock += 2.0

    def test_a_paused_session_is_woken_once_a_minute_at_most(self) -> None:
        self.hold("discharge", 59.0)
        self.assertEqual(self.wakes(), 1)          # was 30: one every 2 s
        self.hold("discharge", 2.0)
        self.assertEqual(self.wakes(), 2)

    def test_three_wakes_per_quarter_hour_then_it_waits(self) -> None:
        with self.assertLogs("smartcampus_ems.drivers.ambibox", level="WARNING") as cm:
            self.hold("discharge", 600.0)           # 10 min paused under a held order
        self.assertEqual(self.wakes(), 3)
        self.assertEqual(len([r for r in cm.output if "not waking it" in r]), 1)
        self.hold("discharge", 298.0)               # 14 min 58 s since the first wake
        self.assertEqual(self.wakes(), 3)
        self.hold("discharge", 4.0)                 # 15 min: the first one leaves the window
        self.assertEqual(self.wakes(), 4)

    def test_a_running_session_is_never_woken(self) -> None:
        self.drv._session_state = CHARGE_LOOP
        self.hold("discharge", 120.0, power_w=10000)
        self.assertEqual(self.wakes(), 0)

    def test_a_new_command_wakes_at_once(self) -> None:
        """Release → wait → discharge block: the 03/12 15:30 restart."""
        self.hold("discharge", 600.0)
        self.assertEqual(self.wakes(), 3)
        self.drv.execute("charge", {"power_w": 10000})
        self.assertEqual(self.wakes(), 4)

    def test_a_release_starts_afresh(self) -> None:
        self.hold("discharge", 600.0)
        self.drv.execute("restore", {})
        self.drv.execute("discharge", {"power_w": 10000})
        self.assertEqual(self.wakes(), 4)

    def test_an_explicit_wake_order_is_never_held_back(self) -> None:
        self.hold("discharge", 600.0)
        self.drv.execute("wake_up", {})
        self.drv.execute("wake_up", {})
        self.assertEqual(self.wakes(), 5)

    def test_the_setpoint_itself_is_rewritten_on_every_run(self) -> None:
        self.hold("discharge", 20.0)
        targets = [w for addr, w in self.writes if addr == 3000]
        self.assertEqual(len(targets), 10)


if __name__ == "__main__":
    unittest.main()
