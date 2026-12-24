#!/usr/bin/env python3
"""The catalogue a collector publishes (T-CAT, ROADMAP R3c). How the bridge
stores it: test_bridge_sql.py.

Run: PYTHONPATH=src python3 -m unittest tests.test_catalogue -v
"""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
# Stub paho-mqtt before importing the collector (local runs without the lib).
for name in ("paho", "paho.mqtt", "paho.mqtt.client"):
    sys.modules.setdefault(name, types.ModuleType(name))
if not hasattr(sys.modules["paho.mqtt.client"], "MQTT_ERR_SUCCESS"):
    sys.modules["paho.mqtt.client"].MQTT_ERR_SUCCESS = 0
    sys.modules["paho.mqtt.client"].Client = object
sys.path.insert(0, str(ROOT / "src"))

from smartcampus_ems.catalogue import build_catalogue  # noqa: E402
from smartcampus_ems.config import load_config  # noqa: E402
from smartcampus_ems.drivers import create_driver  # noqa: E402
from smartcampus_ems.publisher import PublisherMixin  # noqa: E402
from smartcampus_ems.signals import DayAheadService, HouseholdProfileService  # noqa: E402
from smartcampus_ems.thermostats import Thermostats  # noqa: E402

REGISTRY = {
    "devices": [
        {"dkey": "meter", "type": "eem_ma371", "ip": "192.0.2.1", "role": "grid", "channels": ["p", "import_wh"]},
        {"dkey": "inv", "type": "sma_tripower", "ip": "192.0.2.2", "label": "Onduleur",
         "role": ["pv", "battery"], "parent": "meter"},
        {"dkey": "off", "type": "eem_ma371", "ip": "192.0.2.3", "enabled": False},
        {"dkey": "broken", "type": "eem_ma371", "ip": "192.0.2.4", "role": "circuit"},
        {"dkey": "site", "type": "eniris_local", "ip": "0.0.0.0",
         "eniris": {"controller_ip": "192.0.2.5"}},
    ],
    "aggregates": [
        {"target_device": "sum", "target_channel": "house", "unit": "W", "label": "Maison", "role": "house",
         "sources": [{"device": "meter", "channel": "p"}]},
        {"target_device": "site", "target_channel": "grid", "unit": "W", "label": "Autre nom",
         "sources": [{"device": "meter", "channel": "p"}]},
        {"target_device": "site", "target_channel": "charger_dc", "unit": "W",
         "sources": [{"device": "meter", "channel": "p"}]},
    ],
}
SIGNALS = (DayAheadService(enabled=True, publish_device="signals"),
           HouseholdProfileService(enabled=True, publish_device="signals", channel="house_w"))


def site(registry: dict):
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        config.mkdir()
        (config / "config.yaml").write_text("site: x\n")
        (config / "devices.x.yaml").write_text(yaml.safe_dump(registry), encoding="utf-8")
        (config / "eniris.yaml").write_text("username: u\npassword: p\n")
        with mock.patch.dict(os.environ, {"SMARTCAMPUS_EMS_ROOT": tmp}):
            cfg = load_config()
            for device in cfg.devices:
                if device.eniris:
                    device.eniris["credentials_file"] = str(config / "eniris.yaml")
            # "broken": its driver did not start.
            return cfg, {d.dkey: create_driver(d) for d in cfg.devices if d.enabled and d.dkey != "broken"}


class CatalogueTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cat = build_catalogue(*site(REGISTRY), SIGNALS)
        self.devices = self.cat["devices"]

    def test_devices(self) -> None:
        self.assertEqual(sorted(self.devices), ["inv", "meter", "signals", "site", "sum"])
        inv = self.devices["inv"]
        self.assertEqual({k: inv[k] for k in ("type", "label", "ip", "parent")},
                         {"type": "sma_tripower", "label": "Onduleur", "ip": "192.0.2.2", "parent": "meter"})
        self.assertEqual([(r["role"], r["channel"], r["sign"]) for r in inv["roles"]],
                         [("pv", "dc_power", 1), ("battery", "battery_power", 1)])
        # What the registry does not say is null, never the empty string.
        self.assertIsNone(self.devices["meter"]["label"])
        self.assertIsNone(self.devices["site"]["ip"])

    def test_channels(self) -> None:
        self.assertEqual(sorted(self.devices["meter"]["channels"]), ["import_wh", "p"])
        self.assertEqual(self.devices["inv"]["channels"]["battery_power"]["kind"], "power")
        self.assertTrue(self.devices["inv"]["channels"]["battery_power"]["sign"])
        self.assertEqual(sorted(self.devices["signals"]["channels"]),
                         sorted([*DayAheadService.CHANNELS, "house_w"]))

    def test_aggregates(self) -> None:
        self.assertEqual(self.devices["sum"]["type"], "ems_aggregate")
        self.assertEqual(self.devices["sum"]["channels"]["house"],
                         {"unit": "W", "label": "Maison", "kind": "power", "sign": None})
        self.assertEqual([r["role"] for r in self.devices["sum"]["roles"]], ["house"])
        # Written into a real device: the driver's description wins.
        self.assertEqual(self.devices["site"]["type"], "eniris_local")
        self.assertEqual(self.devices["site"]["channels"]["grid"]["label"], "Échange réseau")
        self.assertIsNone(self.devices["site"]["channels"]["charger_dc"]["label"])

    def test_the_hash_follows_the_content(self) -> None:
        self.assertEqual(self.cat, build_catalogue(*site(REGISTRY), SIGNALS))
        changed = json.loads(json.dumps(REGISTRY))
        changed["devices"][1]["label"] = "Autre"
        self.assertNotEqual(self.cat["hash"], build_catalogue(*site(changed), SIGNALS)["hash"])

    def test_signals_declare_what_they_publish(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        for service in SIGNALS:
            self.assertEqual({c: unit for c, _, unit in service.telemetry()},
                             {c: spec.unit for c, spec in service.channels().items()})


class PublishTest(unittest.TestCase):
    def collector(self, transport) -> PublisherMixin:
        c = PublisherMixin()
        c.config, c._driver_map = site(REGISTRY)
        c._dayahead, c._household = SIGNALS
        c._thermostats = Thermostats(None, Path("unused"))
        c._mqtt = transport
        return c

    def test_sent_once_and_again_until_accepted(self) -> None:
        answers, sent = [False, True, True], []
        c = self.collector(types.SimpleNamespace(
            publish_catalogue=lambda payload: sent.append(payload) or answers[len(sent) - 1]))
        for _ in range(4):
            c._publish_catalogue()
        self.assertEqual(len(sent), 2)
        json.dumps(sent[0])

    def test_a_site_transport_without_catalogue(self) -> None:
        self.collector(types.SimpleNamespace())._publish_catalogue()

    def test_an_error_is_logged_once_and_the_cycle_goes_on(self) -> None:
        def broken(_payload):
            raise RuntimeError
        c = self.collector(types.SimpleNamespace(publish_catalogue=broken))
        with self.assertLogs(level="ERROR") as logs:
            c._publish_catalogue()
            c._publish_catalogue()
        self.assertEqual(len(logs.output), 1)


if __name__ == "__main__":
    unittest.main()
