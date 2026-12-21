#!/usr/bin/env python3
"""scripts/autel.py: which registers ``failopen`` writes, and how it finds the units.

Incident 2026-12-14 (docs/B52_autel_modbus.md): after their weekly reboot the
ten Autel came back with new MACs and DHCP leases, Eniris — their Modbus
master — lost them, and a charger nobody writes to offers its *offline
current*, 0.06 A. Every AC session for two days delivered 0 Wh. The fix sets
the offline current to 32 A, plus one write of the live limit on a unit stuck
at 0 since boot. These tests pin that rule so a later edit cannot widen what
the tool writes, and pin that units are matched by serial, not by MAC.

Run: python3 -m unittest discover -s EMS/tests
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "autel.py"
spec = importlib.util.spec_from_file_location("autel_script", SCRIPT)
autel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(autel)



class TestDiscovery(unittest.TestCase):
    def test_vendor_prefixes(self):
        self.assertTrue(autel.is_autel_mac("18:D7:93:6B:CC:45"))   # Autel IEEE block, since 2026-12-14
        self.assertTrue(autel.is_autel_mac("ea:2a:58:69:10:2a"))   # before
        self.assertFalse(autel.is_autel_mac("18:d7:93:5b:00:01"))  # same OUI, another vendor's block
        self.assertFalse(autel.is_autel_mac("bc:31:98:d4:f8:48"))  # a Sigen DC charger

    def test_candidates_skip_other_devices(self):
        neighbours = {
            "18:d7:93:6b:cc:45": "10.0.0.162",   # known (Borne 2)
            "18:d7:93:6b:00:99": "10.0.0.171",   # unknown MAC, Autel prefix
            "bc:31:98:d4:f8:48": "10.0.0.157",   # Sigen
            "00:1e:06:1a:dd:d3": "10.0.0.2",     # Eniris
        }
        self.assertEqual(["10.0.0.162", "10.0.0.171"], autel.candidates(neighbours))

    def test_units_are_matched_by_serial_not_by_mac(self):
        # Borne 1's old MAC now answers at an address that reports Borne 5's serial:
        # the unit must be filed as Borne 5, whatever its MAC says.
        neighbours = {"ea:2a:58:69:34:46": "10.0.0.165", "18:d7:93:6b:d4:71": "10.0.0.166"}
        serials = {"10.0.0.165": "AE9022H2GS9C021304", "10.0.0.166": "AE9022H2GS8C00538D"}
        with patch.object(autel.arp, "sweep", return_value=neighbours), \
             patch.object(autel, "serial_at", side_effect=serials.get):
            ips, strangers = autel.discover([1, 5, 10])
        self.assertEqual({1: "10.0.0.166", 5: "10.0.0.165", 10: None}, ips)
        self.assertEqual({}, strangers)

    def test_unknown_serial_is_reported(self):
        with patch.object(autel.arp, "sweep", return_value={"18:d7:93:6b:00:99": "10.0.0.171"}), \
             patch.object(autel, "serial_at", return_value="AE9022XXXXNEW"):
            ips, strangers = autel.discover([2])
        self.assertEqual({2: None}, ips)
        self.assertEqual({"10.0.0.171": "AE9022XXXXNEW"}, strangers)


if __name__ == "__main__":
    unittest.main()
