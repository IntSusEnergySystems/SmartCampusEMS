#!/usr/bin/env python3
"""SMA 32-bit writes are big-endian: HIGH word in the first register.

Until 2026-11-26 modbus.write_u32 sent negative values low word first:
−300 W went out as (0xFED4, 0xFFFF), i.e. −19 595 265 W, and every SMA
charge setpoint ran at the battery's maximum — taken for months for an
inverter limitation ("direction-only control"). Measured after the fix: a
300 W charge order → +303…+322 W on the battery.

Run: python3 -m unittest discover -s EMS/tests
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from smartcampus_ems import modbus  # noqa: E402


class S32Encoding(unittest.TestCase):
    def test_negative_is_high_word_first(self):
        self.assertEqual(modbus.pack_s32_be(-300), (0xFFFF, 0xFED4))
        self.assertEqual(modbus.pack_s32_be(-5000), (0xFFFF, 0xEC78))

    def test_positive_unchanged(self):
        self.assertEqual(modbus.pack_s32_be(536), (0, 536))
        self.assertEqual(modbus.pack_s32_be(1079), (0, 1079))
        self.assertEqual(modbus.pack_s32_be(70000), (1, 70000 - 65536))

    def test_round_trip_with_the_reader(self):
        for v in (-5300, -300, -1, 0, 1, 300, 5000):
            self.assertEqual(modbus.s32_fix0(modbus.pack_s32_be(v)), v, v)

    def test_write_u32_sends_the_packed_words(self):
        with patch.object(modbus, "write_multiple") as wm:
            modbus.write_u32("10.0.0.41", 3, 40149, -300)
        self.assertEqual(wm.call_args.args[3], (0xFFFF, 0xFED4))


if __name__ == "__main__":
    unittest.main()
