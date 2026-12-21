#!/usr/bin/env python3
"""B49 house residual: each source enters with what it exchanges with the house.

building_demand = eem_b49.p + sma_b49.ac_power + sigen_b49.ac_power
                  + ambibox_b49.ac_power

Every term is an AC exchange with the house bus, + = feeding the house,
− = drawing from it. Two terms were wrong until 2026-10-22:

- ambiBOX: its ac_power is already signed (− charge, + discharge) and the
  registry subtracted it again — charging a car RAISED the house.
- SigenStor: the registry subtracted dc_output_power, what the DC charger
  hands the car. Part of it comes from the SigenStor's own battery, not the
  house, so the house went negative (−4 kW while the car took 12 kW).

The figures are real minutes from ems_readings (W, rounded). Runs the real
registry through the real collector.apply_aggregates.
Run: python3 -m unittest discover -s EMS/tests -v
"""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]

# Stub paho-mqtt and requests before importing the collector (local runs
# without the libs) — same as the other test modules.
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

import yaml  # noqa: E402

from smartcampus_ems.collector import apply_aggregates  # noqa: E402
from smartcampus_ems.config import AggregateConfig, AggregateSource  # noqa: E402


def _b49_aggregates() -> list[AggregateConfig]:
    """devices.b49.yaml `aggregates:`, built the way config.load_config does."""
    raw = yaml.safe_load((EMS_ROOT / "config" / "devices.b49.yaml").read_text(encoding="utf-8"))
    return [
        AggregateConfig(
            target_device=str(a["target_device"]),
            target_channel=str(a["target_channel"]),
            sources=[
                AggregateSource(
                    device=str(s["device"]),
                    channel=str(s["channel"]),
                    sign=int(s.get("sign", 1)),
                    required=bool(s.get("required", False)),
                )
                for s in (a.get("sources") or [])
            ],
            compute=str(a.get("compute", "sum")),
            unit=str(a.get("unit", "")),
        )
        for a in (raw.get("aggregates") or [])
    ]


def _house(grid: float, sma_ac: float, sigen_ac: float, sigen_dc_out: float,
           ambibox_ac: float) -> float | None:
    readings = [
        {"device": "eem_b49", "channel": "p", "value": grid},
        {"device": "sma_b49", "channel": "ac_power", "value": sma_ac},
        {"device": "sigen_b49", "channel": "ac_power", "value": sigen_ac},
        {"device": "sigen_b49", "channel": "dc_output_power", "value": sigen_dc_out},
        {"device": "ambibox_b49", "channel": "ac_power", "value": ambibox_ac},
    ]
    out = apply_aggregates(readings, _b49_aggregates())
    vals = [r["value"] for r in out
            if r["device"] == "ems_b49" and r["channel"] == "building_demand"]
    return vals[-1] if vals else None


class B49HouseResidualTest(unittest.TestCase):
    def test_ambibox_charging_a_car_leaves_the_house_alone(self):
        # 2026-10-16 13:30 UTC, ambiBOX charging at 10.5 kW. Stored: 22 256 W.
        self.assertAlmostEqual(_house(10_583, 1_141, 4, 0, -10_532), 1_196)

    def test_ambibox_discharging_a_car_leaves_the_house_alone(self):
        # 2026-10-20 13:17 UTC, ambiBOX discharging 7.9 kW (V2G), 8.3 kW
        # exported. Stored: −15 672 W.
        self.assertAlmostEqual(_house(-8_300, 557, 1, 0, 7_929), 187)

    def test_sigen_counts_what_it_draws_from_the_house_not_what_the_car_gets(self):
        # 2026-10-20 13:05 UTC: the car took 12.0 kW, 7.9 kW of it from the
        # house, the rest from the SigenStor battery. Stored: −4 016 W.
        self.assertAlmostEqual(_house(7_467, 558, -7_928, 12_041, 0), 97)

    def test_idle_house_unchanged(self):
        # 2026-10-20 13:03 UTC, nothing charging: the house is the SMA output.
        self.assertAlmostEqual(_house(0, 533, -1, 0, 0), 532)

    def test_every_term_is_an_ac_exchange_added_as_signed(self):
        agg = next(a for a in _b49_aggregates() if a.target_channel == "building_demand")
        self.assertEqual({(s.device, s.channel): s.sign for s in agg.sources}, {
            ("eem_b49", "p"): 1,
            ("sma_b49", "ac_power"): 1,
            ("sigen_b49", "ac_power"): 1,
            ("ambibox_b49", "ac_power"): 1,
        })


if __name__ == "__main__":
    unittest.main()
