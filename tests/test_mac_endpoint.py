#!/usr/bin/env python3
"""Every Modbus-over-IP driver must follow a MAC->IP re-resolve.

A `mac:` in the device config is only half the mechanism: the collector
resolves it by ARP, then calls `driver.update_endpoint(ip)`. Drivers that do
not override the base method silently return False and keep polling the stale
address — the config *looks* protected but is not. That is what blacked out
the four B52 DC chargers on 2026-09-30 (docs/B52_local_network.md), so the
contract is asserted here for the whole family at once.

Run: python3 -m unittest discover -s EMS/tests
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

EMS_ROOT = Path(__file__).resolve().parents[1]

# Stub the libs the driver package imports but this test does not exercise,
# so it runs on a bare workstation (same trick as test_command_flow.py).
for name in ("paho", "paho.mqtt", "paho.mqtt.client"):
    if name not in sys.modules:
        mod = types.ModuleType(name)
        if name == "paho.mqtt.client":
            mod.Client = object
            mod.MQTT_ERR_SUCCESS = 0
        sys.modules[name] = mod

if "requests" not in sys.modules:
    _rq = types.ModuleType("requests")
    _rq.Session = object
    _rq.RequestException = Exception
    _rq.exceptions = types.ModuleType("requests.exceptions")
    _rq.exceptions.RequestException = Exception
    sys.modules["requests"] = _rq
    sys.modules["requests.exceptions"] = _rq.exceptions

sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers.eem_ma371 import EemMa371Driver  # noqa: E402
from smartcampus_ems.drivers.sigen_hybrid import SigenHybridDriver  # noqa: E402
from smartcampus_ems.drivers.sma_tripower import SmaTripowerDriver  # noqa: E402
from smartcampus_ems.drivers.solaredge import SolarEdgeDriver  # noqa: E402

OLD_IP, NEW_IP = "10.0.0.11", "10.0.0.99"

# Every driver that talks Modbus TCP to an address the collector may re-resolve.
DRIVERS = [
    ("eem_ma371", EemMa371Driver),
    ("sma_tripower", SmaTripowerDriver),
    ("sigen_hybrid", SigenHybridDriver),
    ("solaredge", SolarEdgeDriver),
]


def _device(dtype: str) -> DeviceConfig:
    return DeviceConfig(
        dkey=f"{dtype}_test", type=dtype, enabled=True,
        ip=OLD_IP, port=502, unit_id=1, site="b52",
        mac="cc:cc:ea:93:69:be",
    )


class TestMacEndpoint(unittest.TestCase):
    def test_update_endpoint_reports_the_change(self) -> None:
        for dtype, cls in DRIVERS:
            with self.subTest(driver=dtype):
                d = cls(_device(dtype))
                self.assertTrue(
                    d.update_endpoint(NEW_IP),
                    f"{dtype}: update_endpoint() returned False — a DHCP move "
                    f"would leave it polling {OLD_IP} for ever",
                )
                self.assertEqual(d.device.ip, NEW_IP)

    def test_same_ip_is_not_a_change(self) -> None:
        for dtype, cls in DRIVERS:
            with self.subTest(driver=dtype):
                d = cls(_device(dtype))
                self.assertFalse(d.update_endpoint(OLD_IP))

    def test_empty_ip_is_ignored(self) -> None:
        for dtype, cls in DRIVERS:
            with self.subTest(driver=dtype):
                d = cls(_device(dtype))
                self.assertFalse(d.update_endpoint(""))
                self.assertEqual(d.device.ip, OLD_IP)

    def test_reads_actually_go_to_the_new_address(self) -> None:
        """The endpoint must move for real, not just on `device.ip`."""
        for dtype, cls in DRIVERS:
            with self.subTest(driver=dtype):
                d = cls(_device(dtype))
                d.update_endpoint(NEW_IP)
                seen: list[str] = []

                def spy(ip, *a, **k):
                    seen.append(ip)
                    raise __import__(
                        "smartcampus_ems.modbus", fromlist=["ModbusError"]
                    ).ModbusError("stop here")

                # Every read helper a driver may reach for - miss one and the
                # test escapes to the real network and hangs on timeouts.
                with patch("smartcampus_ems.modbus.read_holding", spy), \
                     patch("smartcampus_ems.modbus.read_input", spy), \
                     patch("smartcampus_ems.modbus.read_ro", spy), \
                     patch("smartcampus_ems.modbus.read_rw", spy):
                    try:
                        d.read()
                    except Exception:
                        pass
                self.assertTrue(seen, f"{dtype}: no Modbus read was attempted")
                self.assertEqual(
                    set(seen), {NEW_IP},
                    f"{dtype}: still reading {set(seen) - {NEW_IP}}",
                )


if __name__ == "__main__":
    unittest.main()
