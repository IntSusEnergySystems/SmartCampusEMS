#!/usr/bin/env python3
"""A SolarEdge follower that misses one request must not cost us the reading.

The two SE66K followers have no Ethernet of their own: they answer through the
leader's RS485 bus, and they drop roughly 9 % of requests. Measured on site
2026-10-05, the drops are *isolated* — never two in a row out of 90 samples —
and a follower that does answer does so in ~0.2 s, while one that does not
answer never does, not even given 15 s. So the cure is another attempt, not a
longer wait: without it, ~18 % of daylight readings were lost and
`eniris_b52.pv` silently under-reported by ~11 kW (docs/B52_solaredge_modbus.md).

Run: python3 -m unittest discover -s EMS/tests
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

EMS_ROOT = Path(__file__).resolve().parents[1]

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

from smartcampus_ems import modbus  # noqa: E402
from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers.solaredge import SolarEdgeDriver  # noqa: E402


def _good_payload() -> tuple[int, ...]:
    """A minimal SunSpec block: the SunS marker then enough registers."""
    regs = [0x5375, 0x6E53] + [0] * 106
    return tuple(regs)


def _device() -> DeviceConfig:
    return DeviceConfig(
        dkey="solaredge_b52_inv_2", type="solaredge", enabled=True,
        ip="10.0.0.41", port=1502, unit_id=2, site="b52", timeout_s=1,
    )


class TestSolarEdgeRetry(unittest.TestCase):
    def test_one_dropped_request_is_retried(self) -> None:
        """Fail once, then answer: the reading must survive."""
        calls = []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise modbus.ModbusError("timed out")
            return _good_payload()

        d = SolarEdgeDriver(_device())
        with patch("smartcampus_ems.modbus.read_holding", flaky):
            out = d.read()
        self.assertGreater(len(calls), 1, "no retry: the driver gave up after one drop")
        self.assertTrue(d.reachable(), "device reported unreachable despite answering")
        self.assertTrue(any(v is not None for _, v, _ in out),
                        "all channels null despite a good answer on the retry")

    def test_a_silent_follower_gives_up(self) -> None:
        """Never answering must still end, bounded, with nulls."""
        calls = []

        def dead(*a, **k):
            calls.append(1)
            raise modbus.ModbusError("timed out")

        d = SolarEdgeDriver(_device())
        with patch("smartcampus_ems.modbus.read_holding", dead):
            out = d.read()
        self.assertLessEqual(len(calls), 4, "unbounded retries would stall the poll cycle")
        self.assertFalse(d.reachable())
        self.assertTrue(all(v is None for _, v, _ in out))

    def test_a_healthy_read_costs_exactly_one_request(self) -> None:
        """No extra traffic on the shared RS485 bus when all is well."""
        calls = []

        def ok(*a, **k):
            calls.append(1)
            return _good_payload()

        d = SolarEdgeDriver(_device())
        with patch("smartcampus_ems.modbus.read_holding", ok):
            d.read()
        self.assertEqual(len(calls), 1, "a healthy follower was polled more than once")


if __name__ == "__main__":
    unittest.main()
