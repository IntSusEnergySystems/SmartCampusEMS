#!/usr/bin/env python3
"""Real-time mode (``realtime:`` in config.yaml, docs/realtime.md).

Two promises are tested here:

* **Off means off.** With the switch off, the Sigen driver issues exactly the
  per-register reads it always did, command feedback still waits for its
  PUBACK, and a ``burst`` request changes nothing.
* **On is faster, not different.** Block reads decode to the very same values,
  a refused span or a dead unit degrade gracefully, and a burst reads only the
  ``burst: true`` devices, for a bounded window, without alerts or aggregates.

Run: python3 -m unittest discover -s EMS/tests -v
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

EMS_ROOT = Path(__file__).resolve().parents[1]

# Stub paho-mqtt before importing the collector (local runs without the lib).
for name in ("paho", "paho.mqtt", "paho.mqtt.client"):
    if name not in sys.modules:
        mod = types.ModuleType(name)
        if name == "paho.mqtt.client":
            mod.Client = object
            mod.MQTT_ERR_SUCCESS = 0
        sys.modules[name] = mod
sys.path.insert(0, str(EMS_ROOT / "src"))

import paho.mqtt.client as _paho  # noqa: E402

if not hasattr(_paho, "MQTT_ERR_SUCCESS"):
    _paho.MQTT_ERR_SUCCESS = 0

from smartcampus_ems import collector as collector_mod  # noqa: E402
from smartcampus_ems import modbus  # noqa: E402
from smartcampus_ems.collector import Collector  # noqa: E402
from smartcampus_ems.config import (  # noqa: E402
    AppConfig,
    DeviceConfig,
    MqttConfig,
    SpoolConfig,
    load_config,
)
from smartcampus_ems.drivers.base import Driver  # noqa: E402
from smartcampus_ems.drivers.sigen_hybrid import SigenHybridDriver  # noqa: E402
from smartcampus_ems.transport.mqtt_transport import MqttTransport  # noqa: E402

# The channel list of a B52 DC charger (EMS/config/devices.b52.yaml).
B52_DC_CHANNELS = [
    "dc_output_power", "dc_current", "vehicle_voltage", "vehicle_soc",
    "session_energy_wh", "session_duration_s", "ac_power", "running_state",
    "dc_rated_charge_w", "dc_rated_discharge_w",
]

# A charging session as the registers show it (raw values, protocol V2.9).
REGISTERS = {
    31500: 7475,            # vehicle voltage ×10
    31501: 127,             # current ×10
    31502: 0, 31503: 9567,  # output power S32, kW ×1000
    31504: 630,             # vehicle SoC ×10
    31505: 0, 31506: 1234,  # session energy U32, kWh ×100
    31507: 0, 31508: 1800,  # session duration U32, s
    31523: 0, 31524: 25000,  # rated charge, W
    31525: 0, 31526: 25000,  # rated discharge, W
    30578: 1,                # running state
    30587: 0, 30588: 9995,   # AC power S32
}


def _dc_device(*, realtime: bool) -> DeviceConfig:
    return DeviceConfig(
        dkey="sigen_b52_dc_154", type="sigen_hybrid", enabled=True,
        ip="10.0.0.150", unit_id=4, site="b52", channels=list(B52_DC_CHANNELS),
        realtime=realtime,
    )


class FakeRegisters:
    """Stands in for modbus.read_ro: serves REGISTERS, records every request."""

    def __init__(self, *, refuse: set[int] | None = None, dead: bool = False) -> None:
        self.calls: list[tuple[int, int, dict]] = []
        self.refuse = refuse or set()
        self.dead = dead

    def __call__(self, ip, uid, addr, count, **kw):
        self.calls.append((addr, count, kw))
        if self.dead:
            raise modbus.ModbusError(f"exchange failed {ip}:502 uid={uid} @ {addr}: timed out")
        if addr in self.refuse and count > 2:
            raise modbus.ModbusExceptionResponse(f"Modbus exception 2 @ {addr}", 2)
        return tuple(REGISTERS.get(addr + i, 0) for i in range(count))


class SigenBlockReadTest(unittest.TestCase):
    def read(self, driver, fake):
        with patch("smartcampus_ems.modbus.read_ro", fake):
            return driver.read()

    def test_off_reads_register_by_register_as_before(self):
        fake = FakeRegisters()
        self.read(SigenHybridDriver(_dc_device(realtime=False)), fake)
        self.assertEqual(
            [(a, n) for a, n, _ in fake.calls],
            [(31502, 2), (31501, 1), (31500, 1), (31504, 1), (31505, 2), (31507, 2),
             (31523, 2), (31525, 2), (30587, 2), (30578, 1)],
        )
        # Not even a timeout argument: the call is the pre-switch call.
        self.assertTrue(all(kw == {"port": 502} for _, _, kw in fake.calls))

    def test_on_reads_spans_and_decodes_the_same_values(self):
        before = self.read(SigenHybridDriver(_dc_device(realtime=False)), FakeRegisters())
        fake = FakeRegisters()
        driver = SigenHybridDriver(_dc_device(realtime=True))
        after = self.read(driver, fake)
        self.assertEqual(after, before)
        self.assertEqual([(a, n) for a, n, _ in fake.calls], [(31500, 9), (30578, 11), (31523, 4)])
        # The nameplate is not re-read on the next cycle (hourly).
        fake.calls.clear()
        self.assertEqual(self.read(driver, fake), before)
        self.assertEqual([(a, n) for a, n, _ in fake.calls], [(31500, 9), (30578, 11)])

    def test_a_refused_span_falls_back_to_single_registers_for_good(self):
        before = self.read(SigenHybridDriver(_dc_device(realtime=False)), FakeRegisters())
        fake = FakeRegisters(refuse={31500})
        driver = SigenHybridDriver(_dc_device(realtime=True))
        self.assertEqual(self.read(driver, fake), before)
        fake.calls.clear()
        self.assertEqual(self.read(driver, fake), before)
        self.assertNotIn((31500, 9), [(a, n) for a, n, _ in fake.calls])

    def test_a_dead_unit_costs_one_timeout_not_ten(self):
        fake = FakeRegisters(dead=True)
        readings = self.read(SigenHybridDriver(_dc_device(realtime=True)), fake)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(sorted(ch for ch, _, _ in readings), sorted(B52_DC_CHANNELS))
        self.assertTrue(all(v is None for _, v, _ in readings))

    def test_writes_and_restores_never_see_a_stale_span(self):
        driver = SigenHybridDriver(_dc_device(realtime=True))
        self.read(driver, FakeRegisters())
        self.assertIsNone(driver._cache)


class FeedbackPublishTest(unittest.TestCase):
    def transport(self, *, realtime: bool):
        t = MqttTransport.__new__(MqttTransport)
        t._lock = threading.Lock()
        t._connected = True
        t._feedback_topic = "smartcampus/b52/command/feedback"
        t._realtime = realtime
        info = types.SimpleNamespace(rc=0, waits=[])
        info.wait_for_publish = lambda timeout=None: info.waits.append(timeout)
        t._client = types.SimpleNamespace(publish=lambda *a, **k: info)
        return t, info

    def test_off_still_waits_for_the_puback(self):
        t, info = self.transport(realtime=False)
        self.assertTrue(t.publish_feedback({"id": 1, "status": "done"}))
        self.assertEqual(info.waits, [10])

    def test_on_hands_the_feedback_over_without_waiting(self):
        t, info = self.transport(realtime=True)
        self.assertTrue(t.publish_feedback({"id": 1, "status": "done"}))
        self.assertEqual(info.waits, [])


class FakeDriver(Driver):
    def __init__(self, device):
        super().__init__(device)
        self.reads = 0
        self.executed = []

    def read(self):
        self.reads += 1
        return [("p", 1000.0, "W")]

    def controls(self):
        return {"ev": {"modes": {"charge": ("ev_charge", "power_w")}}}

    def control_commands(self):
        return {"ev_charge", "restore"}

    def execute(self, command, params):
        self.executed.append(command)
        return "ok"


class FakeMqtt:
    def __init__(self, site, cfg, **kwargs):
        self.telemetry = []
        self.setpoints = []
        self.feedback = []

    def subscribe_commands(self, cb):
        pass

    def publish_telemetry(self, payload):
        self.telemetry.append(payload)
        return True

    def publish_setpoint(self, payload):
        self.setpoints.append(payload)
        return True

    def publish_feedback(self, payload):
        self.feedback.append(payload)
        return True


class BurstTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir()
        (self.root / "config").mkdir()
        override = "dc_fast:\n  ev:\n    mode: none\n    expires_at:\n    note: \"\"\n"
        (self.root / "config" / "override.sample.test.yaml").write_text(override, encoding="utf-8")
        (self.root / "data" / "override.yaml").write_text(override, encoding="utf-8")
        self._real = (collector_mod.create_driver, collector_mod.MqttTransport)
        collector_mod.create_driver = lambda dev: FakeDriver(dev)
        collector_mod.MqttTransport = FakeMqtt

    def tearDown(self):
        collector_mod.create_driver, collector_mod.MqttTransport = self._real
        self.tmp.cleanup()

    def collector(self, *, realtime: bool) -> Collector:
        ev = {"items": [{"id": "ev", "power": {"min": 0, "max": 25000, "charge_mode": "charge"}}]}
        devices = [
            DeviceConfig(dkey="dc_fast", type="fake", enabled=True, ip="127.0.0.1",
                         burst=True, realtime=realtime, control=ev),
            DeviceConfig(dkey="meter", type="fake", enabled=True, ip="127.0.0.1",
                         realtime=realtime),
        ]
        col = Collector(AppConfig(
            site="test", poll_interval_s=60, setpoint_refresh_s=30, devices=devices,
            mqtt=MqttConfig(host="localhost"),
            spool=SpoolConfig(path=str(self.root / "data" / "spool.sqlite")),
            override_path=self.root / "data" / "override.yaml",
            alerts_path=self.root / "data" / "alerts.yaml",
            config_path=self.root / "config" / "config.yaml",
            realtime=realtime, root=self.root,
        ))
        self.addCleanup(col._spool.close)
        return col

    def feedback(self):
        sink = []
        return sink, lambda status, result: sink.append((status, result))

    def test_off_a_burst_request_changes_nothing(self):
        col = self.collector(realtime=False)
        sink, fb = self.feedback()
        col._on_ems_command("burst", {"seconds": 120}, fb)
        self.assertEqual(sink[0][0], "failed")          # exactly the pre-switch answer
        self.assertIsNone(col._burst_wait_s())

    def test_on_a_burst_reads_only_the_burst_devices(self):
        col = self.collector(realtime=True)
        sink, fb = self.feedback()
        col._on_ems_command("burst", {"seconds": 120, "reason": "ocpp StartTransaction"}, fb)
        self.assertEqual(sink[0][0], "done")
        self.assertEqual(col._burst_wait_s(), 0.0)

        col._burst_tick()
        fast, meter = col._driver_map["dc_fast"], col._driver_map["meter"]
        self.assertEqual((fast.reads, meter.reads), (1, 0))
        payload = col._mqtt.telemetry[-1]
        self.assertEqual({r["device"] for r in payload["readings"]}, {"dc_fast"})
        self.assertNotIn("alerts", payload)            # alerts stay the full cycle's job

        col._burst_tick()                               # not due again before 10 s
        self.assertEqual(fast.reads, 1)
        self.assertGreater(col._burst_wait_s(), 9.0)

    def test_on_a_command_on_a_burst_device_opens_the_window(self):
        col = self.collector(realtime=True)
        col._on_command({"id": 7, "device": "dc_fast", "command": "charge",
                         "params": {"control": "ev", "value": 5000}})
        self.assertEqual(col._mqtt.feedback[-1]["status"], "done")
        self.assertIsNotNone(col._burst_wait_s())

    def test_the_window_is_bounded(self):
        col = self.collector(realtime=True)
        sink, fb = self.feedback()
        col._on_ems_command("burst", {"seconds": 99999}, fb)
        self.assertLessEqual(col._burst_until - collector_mod.time.monotonic(), 600.0)
        col._burst_until = 0.0
        self.assertIsNone(col._burst_wait_s())


class ConfigTest(unittest.TestCase):
    def test_switch_and_flag_are_read_and_default_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config" / "devices.t.yaml").write_text(
                "devices:\n"
                "  - {dkey: a, type: sigen_hybrid, ip: 1.2.3.4, burst: true}\n"
                "  - {dkey: b, type: sigen_hybrid, ip: 1.2.3.5}\n",
                encoding="utf-8",
            )
            cfg_path = root / "config" / "config.yaml"
            with patch.dict(os.environ, {"SMARTCAMPUS_EMS_ROOT": str(root)}):
                cfg_path.write_text("site: t\n", encoding="utf-8")
                cfg = load_config(cfg_path)
                self.assertFalse(cfg.realtime)
                self.assertFalse(any(d.realtime for d in cfg.devices))
                self.assertEqual([d.burst for d in cfg.devices], [True, False])

                cfg_path.write_text("site: t\nrealtime: true\n", encoding="utf-8")
                cfg = load_config(cfg_path)
                self.assertTrue(cfg.realtime)
                self.assertTrue(all(d.realtime for d in cfg.devices))


if __name__ == "__main__":
    unittest.main()
