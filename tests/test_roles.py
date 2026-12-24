#!/usr/bin/env python3
"""Roles in the site registry (T-CAT, ROADMAP R3b).

Run: PYTHONPATH=src python3 -m unittest tests.test_roles -v
"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from smartcampus_ems.config import DeviceConfig, load_config  # noqa: E402
from smartcampus_ems.drivers import DRIVER_TYPES  # noqa: E402
from smartcampus_ems.roles import ROLES, role_table  # noqa: E402


def load(registry: dict | str):
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        config.mkdir()
        (config / "config.yaml").write_text("site: x\n")
        text = registry if isinstance(registry, str) else yaml.safe_dump(registry)
        (config / "devices.x.yaml").write_text(text, encoding="utf-8")
        with mock.patch.dict(os.environ, {"SMARTCAMPUS_EMS_ROOT": tmp}):
            return load_config()


def meter(dkey: str, **extra) -> dict:
    return {"dkey": dkey, "type": "eem_ma371", "ip": "192.0.2.1", **extra}


def total(channel: str, role: str) -> dict:
    return {"target_device": "sum", "target_channel": channel, "role": role,
            "sources": [{"device": "a", "channel": "p"}]}


class RegistryTest(unittest.TestCase):
    def test_accepted(self) -> None:
        cfg = load({"devices": [meter("a", role="grid"), meter("b", role=["pv", "battery"], parent="a"), meter("c")],
                    "aggregates": [dict(total("t", "house"), label="Maison")]})
        self.assertEqual([d.roles for d in cfg.devices], [("grid",), ("pv", "battery"), ()])
        self.assertEqual(cfg.devices[1].parent, "a")
        self.assertEqual((cfg.aggregates[0].role, cfg.aggregates[0].label), ("house", "Maison"))

    def test_refused(self) -> None:
        for registry, message in (
            ({"devices": [meter("a", role="gird")]}, "a: unknown role 'gird'"),
            ({"devices": [meter("a", role=["pv", "pv"])]}, "given twice"),
            ({"devices": [meter("a")], "aggregates": [total("t", "nope")]}, "aggregate t: unknown role"),
            ({"devices": [meter("a", role="circuit", parent="z")]}, "parent 'z' does not exist"),
            ({"devices": [meter("a"), meter("b", role="circuit", parent="a")]}, "has no role"),
            ({"devices": [meter("a", role="circuit", parent="b"), meter("b", role="circuit", parent="a")]}, "circle"),
            ({"devices": [meter("a", role="circuit", parent="a")]}, "circle"),
            ({"devices": [meter("a", role="grid"), meter("b", role="grid")]}, "one grid, not 2: a, b"),
            ({"devices": [meter("a", role="grid")], "aggregates": [total("t", "grid")]}, "one grid, not 2: a, sum.t"),
        ):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                load(registry)

    def test_a_disabled_spare_grid_meter_is_fine(self) -> None:
        load({"devices": [meter("a", role="grid"), meter("b", role="grid", enabled=False)]})


class TableTest(unittest.TestCase):
    def drivers(self, cfg) -> dict:
        # The class is enough: no credentials file, no address.
        return {d.dkey: DRIVER_TYPES[d.type] for d in cfg.devices if d.enabled}

    def test_every_driver_serves_its_roles_with_a_declared_power(self) -> None:
        for name, cls in DRIVER_TYPES.items():
            if name == "modbus_map":
                continue            # its roles are in the map, checked when it is read
            if name == "logo_s7":
                continue            # temperatures and relays: it measures no power
            self.assertTrue(cls.ROLE_CHANNELS, name)
            for role, (channel, sign) in cls.ROLE_CHANNELS.items():
                with self.subTest(driver=name, role=role):
                    self.assertIn(role, (*ROLES, "*"))
                    self.assertEqual(cls.CHANNELS[channel].kind, "power")
                    self.assertIn(sign, (1, -1))

    def test_a_meter_in_front_of_pv(self) -> None:
        cfg = load({"devices": [meter("a", role="pv", label="Toit"), meter("b", role="heatpump")]})
        a, b = role_table(cfg, self.drivers(cfg))
        self.assertEqual((a["channel"], a["sign"], a["label"]), ("p", -1, "Toit"))
        self.assertEqual((b["sign"], b["label"]), (1, "b"))

    def test_a_role_the_driver_cannot_hold(self) -> None:
        cfg = load({"devices": [{"dkey": "s", "type": "solaredge", "role": ["pv", "battery"]}]})
        with self.assertLogs("smartcampus_ems.roles", logging.WARNING) as logs:
            self.assertEqual([r["role"] for r in role_table(cfg, self.drivers(cfg))], ["pv"])
        self.assertIn("s: a solaredge cannot hold the role 'battery'", logs.output[0])

    def test_reference_sites(self) -> None:
        for site, wanted in (("b49", {"grid": 1, "pv": 1, "battery": 2, "ev": 2, "house": 1}),
                             ("b52", {"grid": 1, "pv": 3, "battery": 1, "ev": 6, "house": 1})):
            with self.subTest(site), self.assertNoLogs("smartcampus_ems.roles", logging.WARNING):
                cfg = load((ROOT / f"tests/fixtures/sites/campus/config/devices.{site}.yaml").read_text(encoding="utf-8"))
                table = role_table(cfg, self.drivers(cfg))
                roles = [r["role"] for r in table]
                self.assertEqual({r: roles.count(r) for r in roles}, wanted)
                # The channel is really read: `channels:` may restrict a device.
                devices: dict[str, DeviceConfig] = {d.dkey: d for d in cfg.devices}
                for row in table:
                    only = getattr(devices.get(row["device"]), "channels", "all")
                    self.assertTrue(only == "all" or row["channel"] in only, row)


if __name__ == "__main__":
    unittest.main()
