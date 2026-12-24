#!/usr/bin/env python3
"""Contract every device driver must respect (T-DRV, ROADMAP R0 step 3).

Runs for every type in DRIVER_TYPES: a new driver is covered as soon as it is
registered, and must then get a sample configuration in SAMPLES below.

Run: PYTHONPATH=src python3 -m unittest tests.test_driver_contract -v
"""

from __future__ import annotations

import logging
import re
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))

import requests  # noqa: E402

from smartcampus_ems import modbus  # noqa: E402
from smartcampus_ems.channels import KINDS  # noqa: E402
from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers import DRIVER_TYPES, create_driver, register  # noqa: E402

CHANNEL_KEY = re.compile(r"[a-z0-9_]+\Z")
IP, OTHER_IP = "192.0.2.10", "192.0.2.11"          # documentation addresses (RFC 5737)

# Per type: the variants whose controls or reads differ. "{creds}" and
# "{cache}" are replaced by paths in a temporary directory.
_ENIRIS = {"site_node_id": "test-node", "controller_ip": IP,
           "credentials_file": "{creds}", "session_cache": "{cache}"}
SAMPLES: dict[str, list[dict]] = {
    "sma_tripower": [{}],
    "eem_ma371": [{}],
    "modbus_map": [{"map": "eem_ma371"}],
    "sigen_hybrid": [{}, {"realtime": True},
                     {"options": {"ess_setpoint": "limit", "ess_discharge_mode": 5}}],
    "ambibox": [{}],
    "eniris_api": [{"eniris": _ENIRIS}],
    "eniris_local": [{"eniris": _ENIRIS}],
    "solaredge": [{}, {"options": {"limit_register": 62810}}],
    "logo_s7": [{"options": {"rtd": [1, 2]}},
                {"options": {"rtd": [1], "sensors": {"am1": None}, "inputs": {"i1": None}, "outputs": [3]}}],
}

# Drivers whose address comes from their own block, not from MAC resolution.
FIXED_ENDPOINT = {"eniris_api", "eniris_local"}


class DriverContract(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.creds = Path(tmp.name) / "creds.yaml"
        self.creds.write_text("username: someone\npassword: x\n", encoding="utf-8")
        self.cache = Path(tmp.name) / "session.txt"
        # No test here may reach the network, whatever the driver does.
        self.net_socket = self.block(socket, "create_connection", OSError("no network in tests"))
        self.net_http = self.block(requests.Session, "request",
                                   requests.ConnectionError("no network in tests"))
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def block(self, owner, name: str, exc: Exception) -> mock.Mock:
        patcher = mock.patch.object(owner, name, side_effect=exc)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def each_driver(self, check) -> None:
        """Call check(type name, driver) for every type and variant."""
        for name in DRIVER_TYPES:
            for i, extra in enumerate(SAMPLES[name]):
                extra = dict(extra)
                if "eniris" in extra:
                    extra["eniris"] = {
                        k: v.format(creds=self.creds, cache=self.cache)
                        for k, v in extra["eniris"].items()}
                dev = DeviceConfig(dkey=f"test_{name}", type=name, enabled=True, ip=IP, **extra)
                with self.subTest(driver=name, variant=i):
                    check(name, create_driver(dev))

    def test_every_type_has_a_sample(self):
        self.assertEqual(set(SAMPLES), set(DRIVER_TYPES))

    def test_the_known_types_are_registered(self):
        self.assertEqual(set(DRIVER_TYPES), {
            "sma_tripower", "eem_ma371", "sigen_hybrid", "ambibox",
            "eniris_api", "eniris_local", "solaredge", "modbus_map", "logo_s7"})

    def test_an_unknown_type_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Unknown device type"):
            create_driver(DeviceConfig(dkey="x", type="no_such_type", enabled=True, ip=IP))

    def test_a_type_name_is_registered_once(self):
        with self.assertRaisesRegex(ValueError, "already registered by SmaTripowerDriver"):
            register("sma_tripower")(type("Other", (), {}))
        self.assertEqual(DRIVER_TYPES["sma_tripower"].__name__, "SmaTripowerDriver")

    def test_the_constructor_does_no_io(self):
        def check(name, driver):
            self.net_socket.assert_not_called()
            self.net_http.assert_not_called()
        self.each_driver(check)

    def test_read_returns_readings_even_when_the_device_is_unreachable(self):
        """Never an exception: the poll cycle would publish nothing at all for
        the device and the pages would keep showing old values as live."""
        def check(name, driver):
            readings = driver.read()
            self.assertTrue(self.net_socket.called or self.net_http.called,
                            "read() did not try to reach the device")
            self.assertIsInstance(readings, list)
            if name not in FIXED_ENDPOINT:      # the Eniris drivers return [] instead
                self.assertTrue(readings)
            self.check_readings(readings)
            for channel, value, _unit in readings:
                self.assertIsNone(value, channel)
            self.net_socket.reset_mock()
            self.net_http.reset_mock()
        self.each_driver(check)

    def test_read_shape_with_a_device_that_answers(self):
        def answer(ip, uid, addr, count, **_kw):
            return (0,) * count
        with mock.patch.multiple(modbus, read_holding=answer, read_input=answer,
                                 read_ro=answer, read_rw=answer):
            def check(name, driver):
                if name not in FIXED_ENDPOINT:
                    readings = driver.read()
                    self.assertTrue(readings)
                    self.check_readings(readings)
            self.each_driver(check)

    def test_channel_declarations(self):
        """T-CAT: complete, and short enough for the ems_channels columns."""
        def check(name, driver):
            declared = driver.channels()
            self.assertTrue(declared)
            for key, spec in declared.items():
                self.assertRegex(key, CHANNEL_KEY)
                self.assertIn(spec.kind, KINDS, key)
                self.assertTrue(spec.label, key)
                self.assertLessEqual(len(spec.label), 120, key)
                self.assertLessEqual(len(spec.unit), 16, key)
                self.assertLessEqual(len(spec.sign), 32, key)
                if spec.kind == "power":
                    self.assertEqual(spec.unit, "W", key)
        self.each_driver(check)

    def test_every_channel_read_is_declared_and_the_reverse(self):
        """With an unreachable device: every driver still lists its channels."""
        def check(name, driver):
            if name in FIXED_ENDPOINT:
                return
            self.assertEqual({c: unit for c, _, unit in driver.read()},
                             {c: spec.unit for c, spec in driver.channels().items()})
        self.each_driver(check)

    def check_readings(self, readings) -> None:
        for reading in readings:
            self.assertIsInstance(reading, tuple)
            channel, value, unit = reading
            self.assertRegex(channel, CHANNEL_KEY)
            self.assertTrue(value is None or (
                isinstance(value, (int, float)) and not isinstance(value, bool)), reading)
            self.assertIsInstance(unit, str)
        keys = [r[0] for r in readings]
        self.assertEqual(len(keys), len(set(keys)), "duplicate channel")

    def test_every_mode_maps_to_a_supported_command(self):
        def check(name, driver):
            commands = driver.control_commands()
            controls = driver.controls()
            for control, spec in controls.items():
                self.assertTrue(spec["modes"], control)
                for mode, (command, param) in spec["modes"].items():
                    self.assertIn(command, commands, f"{control}/{mode}")
                    self.assertTrue(driver.supports(command), f"{control}/{mode}")
                    self.assertTrue(param is None or isinstance(param, str))
            self.assertFalse(driver.supports("no_such_command"))
            if controls:
                self.assertIn("restore", commands, "a control nobody can release")
        self.each_driver(check)

    def test_update_endpoint_returns_a_bool(self):
        def check(name, driver):
            moved = driver.bus.update_endpoint(OTHER_IP)
            self.assertIsInstance(moved, bool)
            self.assertEqual(moved, name not in FIXED_ENDPOINT)
            if moved:
                self.assertEqual(driver.device.ip, OTHER_IP)
            self.assertIs(driver.bus.update_endpoint(OTHER_IP), False, "same address again")
        self.each_driver(check)


class EnirisLocalAnswers(unittest.TestCase):
    def test_a_page_that_is_not_json_is_a_missing_reading(self):
        """The controller answers its login page in HTML when a session ends."""
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as secret:
            secret.write("username: u\npassword: p\n")
            secret.flush()
            driver = create_driver(DeviceConfig(
                dkey="controller", type="eniris_local", enabled=True, ip="192.0.2.9",
                eniris={"controller_ip": "192.0.2.9", "credentials_file": secret.name}))
        answer = requests.Response()
        answer.status_code = 200
        answer._content = b"<html>login</html>"
        with self.assertLogs("smartcampus_ems", "WARNING") as logs:
            self.assertIsNone(driver._json(answer))
        self.assertIn("controller: non-JSON", logs.output[0])


if __name__ == "__main__":
    unittest.main()
