#!/usr/bin/env python3
"""T-MAP: register maps (ROADMAP R4).

`eem_ma371` against the real recordings is in tests/test_driver_replay.py. Here:
every map of the repository is sound and has a recording, and a second meter needs
nothing but its map and its recorded read (tests/fixtures/maps/).

Run: PYTHONPATH=src python3 -m unittest tests.test_modbus_map -v
"""

from __future__ import annotations

import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EMS_ROOT / "src"), str(EMS_ROOT / "tests")]

from test_driver_replay import FIXTURES, load, tool  # noqa: E402

from smartcampus_ems import modbus  # noqa: E402
from smartcampus_ems.channels import IMPORT  # noqa: E402
from smartcampus_ems.config import DeviceConfig, load_config  # noqa: E402
from smartcampus_ems.drivers import create_driver, modbus_map  # noqa: E402

DEMO = EMS_ROOT / "tests" / "fixtures" / "maps"


def meter(**settings) -> DeviceConfig:
    return DeviceConfig(**{"dkey": "m", "type": "modbus_map", "enabled": True, "ip": "192.0.2.1", **settings})


class RepositoryMaps(unittest.TestCase):
    def test_every_map_loads_and_has_a_recording(self) -> None:
        recorded = {load(path)["device"].get("map") or path.parent.name for path in FIXTURES}
        names = {path.stem for path in modbus_map.MAPS.glob("*.yaml")}
        self.assertIn("eem_ma371", names)
        for name in names:
            with self.subTest(map=name):
                modbus_map.load_map(name)
                self.assertIn(name, recorded, "no recorded read in tests/fixtures/registers/")

    def test_the_type_of_the_sites_is_its_map(self) -> None:
        for path in (p for p in FIXTURES if p.parent.name == "eem_ma371"):
            with self.subTest(fixture=path.name):
                fixture = load(path)
                tool.check({**fixture, "driver": "modbus_map",
                            "device": {**fixture["device"], "map": "eem_ma371"}})


class ASecondMeter(unittest.TestCase):
    """A meter model the code has never heard of."""

    def setUp(self) -> None:
        self.enterContext(mock.patch.object(modbus_map, "MAPS", DEMO))
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.recording = json.loads((DEMO / "demo_meter.json").read_text(encoding="utf-8"))

    def test_the_recorded_read_is_decoded(self) -> None:
        tool.check(self.recording)

    def test_it_describes_itself(self) -> None:
        driver = create_driver(meter(map="demo_meter"))
        self.assertEqual(driver.channels()["p"].sign, IMPORT)
        self.assertEqual(driver.ROLE_CHANNELS, {"*": ("p", 1)})

    def test_a_block_that_fails_leaves_the_other(self) -> None:
        self.recording["calls"][0] = {"fn": "read_input", "unit": 3, "addr": 100, "count": 6, "exception": 2}
        self.recording["readings"][:4] = [[key, None, unit] for key, _, unit in self.recording["readings"][:4]]
        tool.check(self.recording)

    def test_a_short_answer_is_a_missing_value(self) -> None:
        with mock.patch.multiple(modbus, read_input=lambda *_a, **_k: (2300, 0), read_holding=lambda *_a, **_k: ()):
            values = {key: value for key, value, _ in create_driver(meter(map="demo_meter")).read()}
        self.assertEqual(values, {"u1": 230.0, "p": None, "temp": None, "pf": None, "import_wh": None})

    def test_the_site_file_chooses_map_channels_and_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config").mkdir()
            (Path(tmp) / "config" / "config.yaml").write_text("site: s\n", encoding="utf-8")
            (Path(tmp) / "config" / "devices.s.yaml").write_text(
                "devices:\n  - {dkey: m, type: modbus_map, map: demo_meter, ip: 192.0.2.1, "
                "channels: [p], timeout_s: 9}\n", encoding="utf-8")
            with mock.patch.dict("os.environ", SMARTCAMPUS_EMS_ROOT=tmp):
                device = load_config().devices[0]
        seen = []

        def answer(_ip, _unit, _addr, count, **kw):
            seen.append(kw["timeout"])
            return (0,) * count

        with mock.patch.multiple(modbus, read_input=answer, read_holding=answer):
            self.assertEqual(create_driver(device).read(), [("p", 0, "W")])
        self.assertEqual(seen, [9.0, 9.0])


class Mistakes(unittest.TestCase):
    """Each is refused at start, with a message that says where."""

    def refused(self, message: str, change) -> None:
        raw = yaml.safe_load((DEMO / "demo_meter.yaml").read_text(encoding="utf-8"))
        change(raw)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(modbus_map, "MAPS", Path(tmp)):
            (Path(tmp) / "bad.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
            with self.subTest(message), self.assertRaisesRegex(ValueError, "^register map bad: .*" + message):
                create_driver(meter(map="bad"))

    def test_mistakes_in_a_map(self) -> None:
        def channel(**changes):
            return lambda raw: raw["channels"][1].update(changes)

        self.refused("channel p is outside its block", channel(offset=5))
        self.refused("channel p is outside its block", channel(offset=-1))
        self.refused("channel p: unknown type 'u8'", channel(type="u8"))
        self.refused("channel p: unknown block 'x'", channel(block="x"))
        self.refused("channel p: unknown kind 'x'", channel(kind="x"))
        self.refused("channel u1 is given twice", channel(key="u1"))
        self.refused("unexpected keyword argument 'gain'", channel(gain=2))
        self.refused("'sideways'", channel(sign="sideways"))
        self.refused("'unit' is missing", lambda raw: raw["channels"][0].pop("unit"))
        self.refused("block power: fc must be", lambda raw: raw["blocks"]["power"].update(fc="coil"))
        self.refused("block power: address", lambda raw: raw["blocks"]["power"].update(count=126))
        self.refused(r"role \*: must be", lambda raw: raw["roles"].update({"*": ["u1", 1]}))
        self.refused("'blocks' is missing", lambda raw: raw.pop("blocks"))

    def test_an_unknown_map(self) -> None:
        for name in (None, "nope", "../drivers/base", "../maps/eem_ma371"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, r"no register map .*known: .*eem_ma371"):
                create_driver(meter(map=name))


if __name__ == "__main__":
    unittest.main()
