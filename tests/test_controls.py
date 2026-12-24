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
import tempfile
import unittest
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

EMS_ROOT = Path(__file__).resolve().parents[1]
CAMPUS = EMS_ROOT / "tests" / "fixtures" / "sites" / "campus" / "config"      # two real installations
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems.command_handler import CommandRefused, _parse_value  # noqa: E402
from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers import create_driver  # noqa: E402
from smartcampus_ems.drivers.base import Driver  # noqa: E402
from smartcampus_ems.override import OverrideManager  # noqa: E402
from smartcampus_ems.setpoint_hold import SetpointHolder  # noqa: E402
from smartcampus_ems.strategy.api import StrategyContext  # noqa: E402
from smartcampus_ems.strategy.model import StrategyError  # noqa: E402
from smartcampus_ems.strategy.registry import build_control_index, describe_index  # noqa: E402

GOLDEN = EMS_ROOT / "tests" / "golden" / "controls.json"


def site_controls(site: str) -> dict[str, Any]:
    """What the strategy and the pages' palette get for one site."""
    raw = yaml.safe_load((CAMPUS / f"devices.{site}.yaml").read_text(encoding="utf-8"))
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
        now = json.loads(recorded())
        for site in now.values():
            for control in site["index"].values():
                self.assertEqual(control.pop("kind"), "power")      # the only thing added
        self.assertEqual(now, json.loads(GOLDEN.read_text(encoding="utf-8")))


class Boiler(Driver):
    """One control of each kind."""

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self.sent: list[tuple[str, dict[str, Any]]] = []

    def read(self):
        return []

    def controls(self):
        return {
            "pump": {"kind": "switch", "modes": {"on": ("pump_on", None), "off": ("pump_off", None)}},
            "room": {"kind": "temperature", "modes": {"temperature": ("set_temperature", "temperature_c")}},
            "program": {"kind": "mode", "modes": {"eco": ("program_eco", None), "off": ("program_off", None)}},
            "heater": {"label": "Résistance", "modes": {"charge": ("heat", "power_w")}},
        }

    def control_commands(self):
        return {"restore"} | {c for spec in self.controls().values() for c, _ in spec["modes"].values()}

    def execute(self, command, params):
        self.sent.append((command, params))
        return "ok"


BLOCK = yaml.safe_load("""
items:
  - { id: pump, kind: switch, label: Circulateur }
  - { id: room, kind: temperature, temperature: { min: -5, max: 25.5, step: 0.5 }, measure: { channel: t } }
  - { id: program, kind: mode, modes: [{ mode: eco, label: Éco }, { mode: off, label: Arrêt }] }
  - { id: heater, power: { min: 0, max: 3000, unit: W, charge_mode: charge } }
""")


def boiler(control: dict[str, Any] = BLOCK) -> Boiler:
    return Boiler(DeviceConfig(dkey="boiler", type="x", enabled=True, ip="192.0.2.1", control=control))


class NewKinds(unittest.TestCase):
    def index(self, control: dict[str, Any] = BLOCK) -> dict[str, Any]:
        driver = boiler(control)
        built = build_control_index([driver.device], {"boiler": driver.controls()})
        return {cid: info for (_, cid), info in built.items()}

    def test_the_blocks_parse(self) -> None:
        index = self.index()
        self.assertEqual({cid: (i.kind, i.unit, i.min, i.max) for cid, i in index.items()},
                         {"pump": ("switch", "", 0, 0), "room": ("temperature", "°C", -5, 25.5),
                          "program": ("mode", "", 0, 0), "heater": ("power", "W", 0, 3000)})
        described = describe_index({i.key: i for i in index.values()})
        self.assertEqual({d["control"]: d.get("kind") for d in described},
                         {"pump": "switch", "room": "temperature", "program": "mode", "heater": None})

    def test_a_block_that_contradicts_the_driver_is_left_out(self) -> None:
        for item in ({"id": "room", "power": {"min": 0, "max": 30, "charge_mode": "temperature"}},
                     {"id": "room", "kind": "temperature"}, {"id": "pump", "kind": "mode"}):
            with self.subTest(item), self.assertLogs("smartcampus_ems", "WARNING") as logs:
                self.assertEqual(self.index({"items": [item]}), {})
                self.assertIn("boiler/", logs.output[0])

    def test_a_site_with_no_block_still_drives_the_device_from_the_script(self) -> None:
        self.assertEqual({cid: i.kind for cid, i in self.index({}).items()},
                         {"pump": "switch", "room": "temperature", "program": "mode", "heater": "power"})

    def ems(self) -> StrategyContext:
        return StrategyContext(site="s", now=datetime(2026, 1, 15), readings={"boiler": {"t": 19.4}},
                               controls={i.key: i for i in self.index().values()}, pilot={})

    def test_what_a_script_can_ask(self) -> None:
        ems = self.ems()
        for call, control, want in (
                (lambda c: c.on(), "pump", ("pump_on", {})),
                (lambda c: c.off(), "pump", ("pump_off", {})),
                (lambda c: c.set_mode("eco"), "program", ("program_eco", {})),
                (lambda c: c.set_temperature(20.5), "room", ("set_temperature", {"temperature_c": 20.5})),
                (lambda c: c.set_temperature(-2.25), "room", ("set_temperature", {"temperature_c": -2.25})),
                (lambda c: c.set_temperature(99), "room", ("set_temperature", {"temperature_c": 25.5})),
                (lambda c: c.charge(1500.6), "heater", ("heat", {"power_w": 1501}))):
            with self.subTest(want=want):
                handle = ems.control("boiler", control)
                call(handle)
                self.assertEqual(handle.requested.resolve(handle._info), want)
        self.assertEqual(ems.control("boiler", "room").measured, 19.4)
        self.assertEqual(ems.logs, [("warning", "boiler/room: temperature 99.0 °C hors bornes → 25.5 °C")])
        ems.control("boiler", "pump").release()
        self.assertNotIn(("boiler", "pump"), ems.requests)

    def test_what_a_script_cannot_ask(self) -> None:
        ems = self.ems()
        for call, control in ((lambda c: c.on(), "room"), (lambda c: c.set_temperature(20), "pump"),
                              (lambda c: c.set_mode("turbo"), "program"), (lambda c: c.charge(5), "room"),
                              (lambda c: c.set_temperature("warm"), "room"),
                              # these two would be clamped to the maximum
                              (lambda c: c.set_temperature(float("nan")), "room"),
                              (lambda c: c.charge(float("nan")), "heater")):
            with self.subTest(control=control), self.assertRaises(StrategyError):
                call(ems.control("boiler", control))

    def test_values_of_a_web_command(self) -> None:
        spec = boiler().controls()
        for control, mode, raw, want in (("room", "temperature", 20.5, 20.5), ("room", "temperature", "-3", -3.0),
                                         ("room", "temperature", 20.456, 20.46), ("heater", "charge", 1500, 1500),
                                         ("pump", "on", None, None), ("program", "off", None, None)):
            with self.subTest(control=control, raw=raw):
                got = _parse_value("boiler", control, mode, {"value": raw}, spec)
                self.assertEqual((got, type(got)), (want, type(want)))
        for control, mode, raw in (("room", "temperature", None), ("room", "temperature", float("nan")),
                                   ("room", "temperature", "warm"), ("heater", "charge", -1),
                                   ("heater", "charge", float("inf")), ("pump", "charge", 1)):
            with self.subTest(control=control, raw=raw), self.assertRaises(CommandRefused):
                _parse_value("boiler", control, mode, {"value": raw}, spec)


class OverrideFile(unittest.TestCase):
    """The operator's file, written by the pages and by hand."""

    def setUp(self) -> None:
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "override.yaml"
        self.path.write_text("other: {mode: none}\n", encoding="utf-8")
        self.manager = OverrideManager(self.path, 0)
        self.driver = boiler()

    def patch(self, control: str, mode: str, value: float | None = None) -> None:
        self.manager.apply_patch("boiler", mode, value, "", "note", control=control,
                                 controls=list(self.driver.controls()))

    def applied(self) -> dict[str, Any]:
        holder = SetpointHolder(30)
        snapshot = self.manager.sync({"boiler": self.driver}, holder)
        holder.refresh_due({"boiler": self.driver})
        return {cid: (e["mode"], e["params"]) for cid, e in snapshot.get("boiler", {}).items()}

    def test_a_round_trip(self) -> None:
        self.patch("room", "temperature", 20.5)
        self.patch("pump", "off")
        self.patch("program", "off")
        self.patch("heater", "charge", 1500)        # rewrites the entries of the others
        want = {"room": ("temperature", {"temperature_c": 20.5}), "pump": ("off", {}),
                "program": ("off", {}), "heater": ("charge", {"power_w": 1500})}
        self.assertEqual(self.applied(), want)
        self.assertCountEqual(self.driver.sent, [
            ("set_temperature", {"temperature_c": 20.5}), ("pump_off", {}), ("program_off", {}),
            ("heat", {"power_w": 1500})])
        self.driver.sent.clear()
        self.assertEqual(self.applied(), want)
        self.patch("pump", "none")
        self.assertEqual(set(self.applied()), {"room", "program", "heater"})
        self.assertIn(("restore", {"control": "pump"}), self.driver.sent)

    def test_any_yaml_reader_finds_the_mode_words(self) -> None:
        self.patch("pump", "on")
        self.patch("heater", "charge", 1500)
        read = yaml.safe_load(self.path.read_text(encoding="utf-8"))["boiler"]
        self.assertEqual((read["pump"]["mode"], read["heater"]["mode"]), ("on", "charge"))
        self.assertIn("mode: charge\n", self.path.read_text(encoding="utf-8"))

    def test_written_by_hand_without_quotes(self) -> None:
        self.path.write_text("boiler:\n  pump:\n    mode: on\n  program:\n    mode: off\n"
                             "  room:\n    mode: temperature\n    value:19.5\n", encoding="utf-8")
        self.assertEqual(self.applied(), {"pump": ("on", {}), "program": ("off", {}),
                                          "room": ("temperature", {"temperature_c": 19.5})})
        self.patch("room", "none")                  # the entries kept as they were
        self.assertEqual(self.applied(), {"pump": ("on", {}), "program": ("off", {})})

    def test_a_flat_entry(self) -> None:
        self.path.write_text("boiler:\n  mode: on\n", encoding="utf-8")
        self.assertEqual(self.applied(), {"pump": ("on", {})})


if __name__ == "__main__":
    if sys.argv[1:] == ["--record"]:
        logging.disable(logging.CRITICAL)
        GOLDEN.write_text(recorded(), encoding="utf-8")
        print("recorded", GOLDEN)
    else:
        unittest.main()
