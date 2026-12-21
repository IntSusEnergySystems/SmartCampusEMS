#!/usr/bin/env python3
"""The Ambibox driver says when a held setpoint meets a direct-charge session.

2026-11-26: a discharge of 7 000 W was ordered from the B49 overview while the
car sat in a *direct-charge* session (its charging mode was not
bidirectional: no ISO 15118 limits). The wallbox stored target_power = +7000 and ignored it; the car kept
charging at 10,4 kW and the EMS journal only said « Override applied ». The
driver now logs one warning per such session — and none while the session is
still negotiating (Setup / CableChk read the same zeros) or bidirectional.

Run: python3 -m unittest discover -s EMS/tests
"""

from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems import modbus  # noqa: E402
from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers.ambibox import AmbiboxDriver  # noqa: E402


def _put(regs: list[int], off: int, raw: bytes) -> None:
    hi, lo = struct.unpack(">HH", raw)
    regs[off], regs[off + 1] = lo, hi          # CDAB: low word first


def _input(state: int, *, ev: int = 1, ev_max_charge: int = 0, ev_max_discharge: int = 0,
           max_discharge: int = 0, ac: int = -10400) -> tuple[int, ...]:
    regs = [0] * 104
    _put(regs, 12, struct.pack(">f", 227.0))   # voltage L1 → word-order detection
    _put(regs, 22, struct.pack(">f", 50.0))    # frequency
    _put(regs, 18, struct.pack(">i", ac))
    _put(regs, 54, struct.pack(">f", 43.0))
    _put(regs, 64, struct.pack(">i", 9900))
    _put(regs, 68, struct.pack(">i", max_discharge))
    _put(regs, 82, struct.pack(">I", state))
    _put(regs, 84, struct.pack(">I", ev))
    _put(regs, 92, struct.pack(">i", ev_max_charge))
    _put(regs, 94, struct.pack(">i", ev_max_discharge))
    return tuple(regs)


def _hold(target: int) -> tuple[int, ...]:
    lo_hi = modbus.pack_i32_word_order(target, "cdab")
    return (*lo_hi, 0, 0)


class DirectSessionWarning(unittest.TestCase):
    def setUp(self) -> None:
        self.drv = AmbiboxDriver(DeviceConfig(dkey="ambibox_b49", type="ambibox",
                                              enabled=True, ip="10.0.0.154"))

    def _read(self, inp: tuple[int, ...], target: int) -> list[str]:
        with patch.object(modbus, "read_input", return_value=inp), \
             patch.object(modbus, "read_holding", return_value=_hold(target)), \
             self.assertLogs("smartcampus_ems.drivers.ambibox", level="INFO") as cm:
            import logging
            logging.getLogger("smartcampus_ems.drivers.ambibox").info("probe")
            self.drv.read()
        return [r for r in cm.output if "direct-charge" in r]

    def test_held_setpoint_in_direct_session_warns_once(self) -> None:
        self.assertEqual(len(self._read(_input(5), 7000)), 1)
        self.assertEqual(self._read(_input(5), 7000), [])          # once per session

    def test_new_session_rearms_the_warning(self) -> None:
        self._read(_input(5), 7000)
        self._read(_input(0), 7000)                                 # replugged: Setup
        self.assertEqual(len(self._read(_input(5), 7000)), 1)

    def test_no_warning_while_negotiating(self) -> None:
        self.assertEqual(self._read(_input(3), 7000), [])           # CableChk zeros

    def test_no_warning_in_a_bidirectional_session(self) -> None:
        bpt = _input(5, ev_max_charge=-19200, ev_max_discharge=28100,
                     max_discharge=10000, ac=6943)
        self.assertEqual(self._read(bpt, 7000), [])

    def test_no_warning_without_a_setpoint(self) -> None:
        self.assertEqual(self._read(_input(5), 0), [])              # plain charge, nothing asked


if __name__ == "__main__":
    unittest.main()
