#!/usr/bin/env python3
"""Collector-level integration tests for the strategy layer.

These exercise the real :class:`Collector` — driver creation, the poll cycle,
the command handler and the setpoint mirror — with the network parts replaced
by fakes. They are the tests that would catch a wiring mistake between the
strategy modules and the EMS loop.

Run: python3 -m unittest discover -s EMS/tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems import collector as collector_mod  # noqa: E402
from smartcampus_ems.collector import Collector  # noqa: E402
from smartcampus_ems.config import (  # noqa: E402
    AppConfig,
    DeviceConfig,
    MqttConfig,
    SpoolConfig,
    StrategyConfig,
)
from smartcampus_ems.drivers.base import Driver  # noqa: E402

SCRIPT_CHARGE = """
def step(ems):
    ems.log("cycle")
    ems.control("bat_test", "battery").charge(1500)
"""


class FakeBatteryDriver(Driver):
    """One device, one control, a battery-like pair of channels."""

    def __init__(self, device):
        super().__init__(device)
        self.executed = []
        self.soc = 50.0

    def read(self):
        return [("battery_power", -100.0, "W"), ("battery_soc", self.soc, "%")]

    def controls(self):
        return {
            "battery": {"modes": {
                "charge": ("battery_charge", "power_w"),
                "discharge": ("battery_discharge", "power_w"),
            }}
        }

    def control_commands(self):
        return {"battery_charge", "battery_discharge", "restore"}

    def execute(self, command, params):
        self.executed.append((command, dict(params)))
        return "ok"


class FakeMqtt:
    def __init__(self, site, cfg, **kwargs):
        self.telemetry = []
        self.setpoints = []
        self.feedback = []
        self.catalogues = []
        self._cb = None

    def subscribe_commands(self, cb):
        self._cb = cb

    def connect(self):
        pass

    def disconnect(self):
        pass

    def publish_telemetry(self, payload):
        self.telemetry.append(payload)
        return True

    def publish_setpoint(self, payload):
        self.setpoints.append(payload)
        return True

    def publish_catalogue(self, payload):
        self.catalogues.append(payload)
        return True

    def publish_feedback(self, payload):
        self.feedback.append(payload)
        return True

    @property
    def connected(self):
        return True


class CollectorStrategyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir()
        (self.root / "config").mkdir()
        # Per-site template name, as the collector resolves it
        # (config/override.sample.<site>.yaml).
        (self.root / "config" / "override.sample.test.yaml").write_text(
            "bat_test:\n  battery:\n    mode: none\n    expires_at:\n    note: \"\"\n",
            encoding="utf-8",
        )
        (self.root / "data" / "override.yaml").write_text(
            "bat_test:\n  battery:\n    mode: none\n    expires_at:\n    note: \"\"\n",
            encoding="utf-8",
        )
        self._real_create = collector_mod.create_driver
        self._real_mqtt = collector_mod.MqttTransport
        collector_mod.create_driver = lambda dev: FakeBatteryDriver(dev)
        collector_mod.MqttTransport = FakeMqtt

    def tearDown(self):
        collector_mod.create_driver = self._real_create
        collector_mod.MqttTransport = self._real_mqtt
        self.tmp.cleanup()

    def make_config(self, *, strategy_enabled: bool, telemetry_interval=None) -> AppConfig:
        device = DeviceConfig(
            dkey="bat_test", type="fake", enabled=True, ip="127.0.0.1",
            label="Batterie de test",
            control={"items": [{
                "id": "battery",
                "label": "Batterie",
                "power": {"min": -5000, "max": 5000, "step": 100, "unit": "W",
                          "charge_mode": "charge", "discharge_mode": "discharge"},
                "measure": {"channel": "battery_power"},
                "soc": {"channel": "battery_soc", "min": 0, "max": 100},
            }]},
        )
        return AppConfig(
            site="test",
            poll_interval_s=60,
            setpoint_refresh_s=30,
            devices=[device],
            mqtt=MqttConfig(host="localhost"),
            spool=SpoolConfig(path=str(self.root / "data" / "spool.sqlite")),
            override_path=self.root / "data" / "override.yaml",
            alerts_path=self.root / "data" / "alerts.yaml",
            config_path=self.root / "config" / "config.yaml",
            strategy=StrategyConfig(
                enabled=strategy_enabled,
                path=self.root / "data" / "strategy.test.py",
                pilot_path=self.root / "data" / "pilot.yaml",
                timeout_s=2,
            ),
            telemetry_interval_s=telemetry_interval,
            root=self.root,
        )

    # ------------------------------------------------------------------ off

    def test_disabled_strategy_leaves_the_loop_untouched(self):
        col = Collector(self.make_config(strategy_enabled=False))
        self.assertIsNone(col._strategy)
        self.assertIsNone(col._pilot)
        col._poll_once()
        self.assertEqual(len(col._mqtt.telemetry), 1)          # published as before
        for payload in col._mqtt.setpoints:
            self.assertNotIn("_strategy", payload["setpoints"])
        self.assertFalse((self.root / "data" / "pilot.yaml").exists())
        col._spool.close()

    def test_the_catalogue_is_published_once_per_start(self):
        col = Collector(self.make_config(strategy_enabled=False))
        col._poll_once()
        col._poll_once()
        self.assertEqual([list(c["devices"]) for c in col._mqtt.catalogues], [["bat_test"]])
        col._spool.close()

    # ------------------------------------------------------------------- on

    def build_running(self):
        col = Collector(self.make_config(strategy_enabled=True))
        col._strategy.install(SCRIPT_CHARGE)
        return col

    def test_pilot_command_switches_a_control_and_the_script_then_drives_it(self):
        col = self.build_running()
        driver = col._driver_map["bat_test"]

        # 1. auto not granted yet → the request is dropped with a conflict
        col._poll_once()
        self.assertEqual(col._script_requests[("bat_test", "battery")].value, 1500)
        self.assertTrue(col._override.conflicts)
        self.assertNotIn(("battery_charge", {"power_w": 1500}), driver.executed)

        # 2. the operator hands the control over through the command queue
        col._on_command({"id": 1, "device": "bat_test", "command": "pilot",
                         "params": {"control": "battery", "pilot": "auto"}})
        self.assertEqual(col._mqtt.feedback[-1]["status"], "done")
        self.assertEqual(col._pilot.get("bat_test", "battery"), "auto")

        # 3. next cycle the setpoint is really written to the device
        col._poll_once()
        self.assertIn(("battery_charge", {"power_w": 1500}), driver.executed)
        self.assertFalse(col._override.conflicts)
        mirror = col._mqtt.setpoints[-1]["setpoints"]
        self.assertEqual(mirror["bat_test"]["battery"]["source"], "script")
        self.assertEqual(mirror["_strategy"]["state"], "ok")
        self.assertEqual(mirror["_strategy"]["auto_count"], 1)
        col._spool.close()

    def test_manual_override_beats_the_script(self):
        col = self.build_running()
        col._on_command({"id": 1, "device": "bat_test", "command": "pilot",
                         "params": {"control": "battery", "pilot": "manual"}})
        col._on_command({"id": 2, "device": "bat_test", "command": "discharge",
                         "params": {"control": "battery", "value": 800}})
        col._poll_once()
        driver = col._driver_map["bat_test"]
        self.assertIn(("battery_discharge", {"power_w": 800}), driver.executed)
        self.assertNotIn(("battery_charge", {"power_w": 1500}), driver.executed)
        self.assertTrue(col._override.conflicts)
        col._spool.close()

    def test_script_put_and_get_round_trip(self):
        col = self.build_running()
        body = "def step(ems):\n    ems.log('v2')\n"
        col._on_command({"id": 3, "device": "_ems", "command": "script_put",
                         "params": {"body": body}})
        self.assertEqual(col._mqtt.feedback[-1]["status"], "done")
        self.assertIn("v2", (self.root / "data" / "strategy.test.py").read_text())

        col._on_command({"id": 4, "device": "_ems", "command": "script_get", "params": {}})
        payload = json.loads(col._mqtt.feedback[-1]["result"])
        self.assertEqual(payload["body"], body)
        col._spool.close()

    def test_script_put_rejects_a_syntax_error_without_installing_it(self):
        col = self.build_running()
        col._on_command({"id": 5, "device": "_ems", "command": "script_put",
                         "params": {"body": "def step(ems)\n    pass\n"}})
        fb = col._mqtt.feedback[-1]
        self.assertEqual(fb["status"], "failed")
        self.assertIn("syntaxe", fb["result"])
        self.assertIn("ems.control", (self.root / "data" / "strategy.test.py").read_text())
        col._spool.close()

    def test_script_status_returns_the_component_list(self):
        col = self.build_running()
        col._on_command({"id": 6, "device": "_ems", "command": "script_status", "params": {}})
        status = json.loads(col._mqtt.feedback[-1]["result"])
        self.assertEqual(status["controls"][0]["device"], "bat_test")
        self.assertEqual(status["controls"][0]["modes"], ["charge", "discharge"])
        col._spool.close()

    def test_script_commands_are_refused_when_the_feature_is_off(self):
        col = Collector(self.make_config(strategy_enabled=False))
        col._on_command({"id": 7, "device": "_ems", "command": "script_get", "params": {}})
        self.assertEqual(col._mqtt.feedback[-1]["status"], "failed")
        col._spool.close()

    def test_fast_cycle_does_not_multiply_telemetry_publishes(self):
        """Decoupled cadence: 4 polls at a 60 s telemetry interval publish once."""
        col = Collector(self.make_config(strategy_enabled=True, telemetry_interval=60))
        col._strategy.install("def step(ems):\n    ems.set_interval(2)\n")
        for _ in range(4):
            col._poll_once()
        self.assertEqual(len(col._mqtt.telemetry), 1)
        self.assertEqual(col._interval, 2.0)      # the script got its fast cycle
        col._spool.close()

    def test_interval_reverts_when_the_script_stops_asking(self):
        col = Collector(self.make_config(strategy_enabled=True))
        col._strategy.install("def step(ems):\n    ems.set_interval(2)\n")
        col._poll_once()
        self.assertEqual(col._interval, 2.0)
        col._strategy.install("def step(ems):\n    pass\n")
        col._poll_once()
        self.assertEqual(col._interval, 60.0)
        col._spool.close()

    def test_setpoint_change_forces_an_immediate_publish(self):
        """A slow telemetry cadence must not hide the moment the strategy
        actually moved a setpoint — the plots would show a step out of
        nowhere at the next publish."""
        col = Collector(self.make_config(strategy_enabled=True, telemetry_interval=3600))
        col._strategy.install("def step(ems):\n    pass\n")
        col._pilot.set("bat_test", "battery", "auto")
        col._poll_once()
        self.assertEqual(len(col._mqtt.telemetry), 1)
        col._poll_once()                                  # nothing moved → quiet
        self.assertEqual(len(col._mqtt.telemetry), 1)
        col._strategy.install(SCRIPT_CHARGE)              # a setpoint appears
        col._poll_once()
        self.assertEqual(len(col._mqtt.telemetry), 2)
        col._poll_once()                                  # steady again → quiet
        self.assertEqual(len(col._mqtt.telemetry), 2)
        col._spool.close()

    def test_alert_change_forces_an_immediate_publish(self):
        col = Collector(self.make_config(strategy_enabled=True, telemetry_interval=3600))
        col._strategy.install(SCRIPT_CHARGE)
        col._poll_once()
        self.assertEqual(len(col._mqtt.telemetry), 1)
        col._poll_once()                                  # nothing changed → quiet
        self.assertEqual(len(col._mqtt.telemetry), 1)
        col._strategy.install("def step(ems):\n    raise RuntimeError('x')\n")
        col._poll_once()                                  # strategy alert appears
        self.assertEqual(len(col._mqtt.telemetry), 2)
        col._spool.close()

    def test_suspended_strategy_releases_the_hardware(self):
        col = Collector(self.make_config(strategy_enabled=True))
        col._strategy.install(SCRIPT_CHARGE)
        col._pilot.set("bat_test", "battery", "auto")
        col._poll_once()
        driver = col._driver_map["bat_test"]
        self.assertIn(("battery_charge", {"power_w": 1500}), driver.executed)
        col._strategy.install("def step(ems):\n    raise RuntimeError('x')\n")
        driver.executed.clear()
        for _ in range(4):                                # exceed max_errors
            col._poll_once()
        self.assertTrue(col._strategy.suspended)
        self.assertIn(("restore", {"control": "battery"}), driver.executed)
        col._spool.close()

    def test_override_reads_on_fresh_boot_monotonic_clock(self):
        from unittest.mock import patch
        col = self.build_running()
        with patch("smartcampus_ems.override.time.monotonic", return_value=5.0):
            col._on_command({"id": 1, "device": "bat_test", "command": "discharge",
                             "params": {"control": "battery", "value": 800}})
            col._poll_once()
        driver = col._driver_map["bat_test"]
        self.assertIn(("battery_discharge", {"power_w": 800}), driver.executed)
        col._spool.close()


if __name__ == "__main__":
    unittest.main()
