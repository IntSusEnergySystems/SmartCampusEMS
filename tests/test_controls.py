#!/usr/bin/env python3
"""T-CTRL: the kinds of controls (ROADMAP R5).

The `control:` blocks of B49 and B52 give the controls recorded in
tests/golden/controls.json before the kinds existed. After an INTENDED change only:

    PYTHONPATH=src python3 tests/test_controls.py --record

Run: PYTHONPATH=src python3 -m unittest tests.test_controls -v
"""

from __future__ import annotations

import json
import logging
import sys
import unittest
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers import create_driver  # noqa: E402
from smartcampus_ems.strategy.registry import build_control_index, describe_index  # noqa: E402

GOLDEN = EMS_ROOT / "tests" / "golden" / "controls.json"


def site_controls(site: str) -> dict[str, Any]:
    """What the strategy and the pages' palette get for one site."""
    raw = yaml.safe_load((EMS_ROOT / "config" / f"devices.{site}.yaml").read_text(encoding="utf-8"))
    devices = [DeviceConfig(dkey=d["dkey"], type=d["type"], enabled=True, ip="192.0.2.1",
                            label=d.get("label") or "", control=d["control"], options=d.get("options") or {})
               for d in raw["devices"] if d.get("control")]
    index = build_control_index(devices, {d.dkey: create_driver(d).controls() for d in devices})
    return {"index": {info.describe(): asdict(info) for info in index.values()},
            "described": describe_index(index)}


def recorded() -> str:
    return json.dumps({s: site_controls(s) for s in ("b49", "b52")},
                      ensure_ascii=False, indent=1, sort_keys=True) + "\n"


class ExistingControls(unittest.TestCase):
    maxDiff = None

    def test_the_blocks_of_the_sites_give_the_same_controls(self) -> None:
        self.assertEqual(json.loads(recorded()), json.loads(GOLDEN.read_text(encoding="utf-8")))


if __name__ == "__main__":
    if sys.argv[1:] == ["--record"]:
        logging.disable(logging.CRITICAL)
        GOLDEN.write_text(recorded(), encoding="utf-8")
        print("recorded", GOLDEN)
    else:
        unittest.main()
