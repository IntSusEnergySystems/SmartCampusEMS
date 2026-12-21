#!/usr/bin/env python3
"""B52 building residual: the AC chargers are SUBTRACTED, like the DC ones.

building_demand = grid + pv − battery − charger_dc − charger_ac. The TGBT
meters (grid) already include the Autel AC chargers, so a car charging on an
AC unit must raise the meters and leave the building where it was. The
registry once carried the charger_ac term without ``sign: -1``: every minute
of AC charging on 2026-10-14 (337 of 337) matched grid + pv − battery −
charger_dc **+** charger_ac, i.e. the building rose by twice the AC power.

Runs the real registry through the real collector.apply_aggregates.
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


def _b52_aggregates() -> list[AggregateConfig]:
    """devices.b52.yaml `aggregates:`, built the way config.load_config does."""
    raw = yaml.safe_load((EMS_ROOT / "config" / "devices.b52.yaml").read_text(encoding="utf-8"))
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


def _building(readings: list[dict]) -> float | None:
    out = apply_aggregates(readings, _b52_aggregates())
    vals = [r["value"] for r in out
            if r["device"] == "eniris_b52" and r["channel"] == "building_demand"]
    return vals[-1] if vals else None


def _r(device: str, channel: str, value: float) -> dict:
    return {"device": device, "channel": channel, "value": value}


# 2026-10-14 08:00 UTC, rounded: grid 295 661 W (TGBT main + branch), PV 19 870 W,
# battery idle, DC idle, AC 14 445 W. The building that minute was 301 086 W;
# 329 975 W was stored.
def _readings_20261014(charger_ac: float | None) -> list[dict]:
    rows = [
        _r("eem_b52_main", "p", 290_000.0),
        _r("eem_b52_branch", "p", 5_661.0),
        _r("solaredge_b52_inv_1", "ac_power", 6_000.0),
        _r("solaredge_b52_inv_2", "ac_power", 6_870.0),
        _r("solaredge_b52_inv_3", "ac_power", 7_000.0),
        _r("sigen_b52_stack", "ess_power", 0.0),
    ] + [_r(f"sigen_b52_dc_{n}", "dc_output_power", 0.0) for n in range(152, 157)]
    if charger_ac is not None:
        rows.append(_r("eniris_b52", "charger_ac", charger_ac))
    return rows


class B52BuildingResidualTest(unittest.TestCase):
    def test_ac_charging_is_subtracted_like_dc(self):
        self.assertAlmostEqual(_building(_readings_20261014(14_445.0)), 301_086.0)

    def test_every_charger_term_is_subtracted(self):
        agg = next(a for a in _b52_aggregates() if a.target_channel == "building_demand")
        signs = {s.channel: s.sign for s in agg.sources}
        self.assertEqual(signs, {"grid": 1, "pv": 1, "battery": -1,
                                 "charger_dc": -1, "charger_ac": -1})

    def test_missing_ac_still_publishes_the_building(self):
        # Eniris down (since 2026-10-15): charger_ac absent, the building is
        # still computed from the required terms — it then includes the AC
        # chargers, which is why charger_ac needs a source of its own.
        self.assertAlmostEqual(_building(_readings_20261014(None)), 315_531.0)


if __name__ == "__main__":
    unittest.main()
