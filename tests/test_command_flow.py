#!/usr/bin/env python3
"""End-to-end command-flow test: web payload → _on_command → override patch →
sync → SetpointHolder → driver Modbus writes (mocked).

Mocks paho-mqtt (not needed for the logic under test) and the Modbus writes;
asserts the exact register sequences per control, the exclusive-release rule
on the SMA, and the ambiguity rejection of bare mode words on multi-control
devices. Run: python3 -m unittest discover -s EMS/tests -v
"""

from __future__ import annotations

import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

EMS_ROOT = Path(__file__).resolve().parents[1]
CAMPUS = EMS_ROOT / "tests" / "fixtures" / "sites" / "campus" / "config"      # two real installations

# Stub paho-mqtt before importing the collector (local runs without the lib).
for name in ("paho", "paho.mqtt", "paho.mqtt.client"):
    if name not in sys.modules:
        mod = types.ModuleType(name)
        if name == "paho.mqtt.client":
            mod.Client = object
            mod.MQTT_ERR_SUCCESS = 0
        sys.modules[name] = mod

# Stub requests too (the collector imports it for the day-ahead feed); the
# other test modules already do this, so a bare workstation can run the suite.
if "requests" not in sys.modules:
    _rq = types.ModuleType("requests")
    _rq.Session = object
    _rq.RequestException = Exception
    _rq.exceptions = types.ModuleType("requests.exceptions")
    _rq.exceptions.RequestException = Exception
    sys.modules["requests"] = _rq
    sys.modules["requests.exceptions"] = _rq.exceptions

sys.path.insert(0, str(EMS_ROOT / "src"))

import smartcampus_ems.modbus  # noqa: E402
from smartcampus_ems.collector import Collector  # noqa: E402
from smartcampus_ems.config import DeviceConfig  # noqa: E402
from smartcampus_ems.drivers.sigen_hybrid import (  # noqa: E402
    SigenHybridDriver,
)
from smartcampus_ems.drivers.sma_tripower import SmaTripowerDriver  # noqa: E402
from smartcampus_ems.drivers.solaredge import SolarEdgeDriver  # noqa: E402
from smartcampus_ems.override import OverrideManager  # noqa: E402
from smartcampus_ems.setpoint_hold import SetpointHolder  # noqa: E402

SAMPLE = CAMPUS / "override.sample.b49.yaml"
SAMPLE_B52 = CAMPUS / "override.sample.b52.yaml"


class CommandFlowTest(unittest.TestCase):
    def setUp(self):
        self.writes = []
        self.feedback = []

        def w_u32(ip, uid, addr, value, **kw):
            self.writes.append(("u32", uid, addr, value))

        def w_single(ip, uid, addr, value, **kw):
            self.writes.append(("s", uid, addr, value))

        def w_s32(ip, uid, addr, value, **kw):
            self.writes.append(("s32", uid, addr, value))

        self.patchers = [
            patch.object(smartcampus_ems.modbus, "write_u32", w_u32),
            patch.object(smartcampus_ems.modbus, "write_single", w_single),
            patch.object(smartcampus_ems.modbus, "write_sigen_s32", w_s32),
            patch.object(
                SigenHybridDriver, "_read_ro", lambda self, a, n, **kw: (0, 2500)
            ),
        ]
        for p in self.patchers:
            p.start()

        devices = [
            DeviceConfig(dkey="sma_b49", type="sma_tripower", enabled=True,
                         ip="10.0.0.41", unit_id=3),
            DeviceConfig(dkey="sigen_b49", type="sigen_hybrid", enabled=True,
                         ip="10.0.0.152", unit_id=1),
        ]

        class FakeCollector(Collector):
            """Just the pieces _on_command / _apply_override touch."""

            def __init__(self, feedback_sink):
                self.config = types.SimpleNamespace(
                    site="b49", devices=devices, setpoint_refresh_s=0
                )
                self._driver_map = {
                    d.dkey: dr
                    for d, dr in zip(devices, (SmaTripowerDriver(devices[0]),
                                               SigenHybridDriver(devices[1])))
                }
                ovf = Path(tempfile.mkdtemp()) / "override.yaml"
                ovf.write_text(SAMPLE.read_text(encoding="utf-8"))
                self._override = OverrideManager(
                    ovf, 0, sample_path=SAMPLE
                )
                self._setpoint_hold = SetpointHolder(0)
                self._soc_channels = {
                    ("sma_b49", "battery"): "battery_soc",
                    ("sigen_b49", "ess"): "ess_soc",
                    ("sigen_b49", "ev"): "vehicle_soc",
                }
                self._wake = threading.Event()
                self._mqtt = types.SimpleNamespace(
                    publish_feedback=lambda p: feedback_sink.append(
                        (p["status"], p["result"])
                    ),
                    publish_setpoint=lambda p: True,
                )

        self.collector = FakeCollector(self.feedback)

    def tearDown(self):
        for p in self.patchers:
            p.stop()

    def cycle(self):
        self.collector._override.sync(
            self.collector._driver_map, self.collector._setpoint_hold
        )
        self.collector._setpoint_hold.refresh_due(self.collector._driver_map)

    def test_full_flow(self):
        c = self.collector
        c._on_command({"id": 1, "device": "sigen_b49", "command": "charge",
                       "params": {"control": "ess", "value": 2000,
                                  "target_soc": 90}})
        self.cycle()
        c._on_command({"id": 2, "device": "sigen_b49", "command": "charge",
                       "params": {"control": "ev", "value": 5000}})
        self.cycle()
        c._on_command({"id": 3, "device": "sigen_b49", "command": "charge",
                       "params": {"value": 1000}})  # ambiguous → rejected
        c._on_command({"id": 4, "device": "sma_b49", "command": "charge",
                       "params": {"control": "battery", "value": 1000}})
        self.cycle()
        c._on_command({"id": 5, "device": "sma_b49", "command": "limit",
                       "params": {"value": 60}})  # exclusive: releases battery
        self.cycle()

        statuses = [f[0] for f in self.feedback]
        self.assertEqual(statuses, ["done", "done", "failed", "done", "done"])
        self.assertIn("ambiguous", self.feedback[2][1])

        snap = c._override.sync(c._driver_map, c._setpoint_hold)
        self.assertEqual(set(snap["sigen_b49"]), {"ess", "ev"})
        self.assertEqual(set(snap["sma_b49"]), {"pv"})

        sig = [w for w in self.writes if w[1] != 3]
        sma = [w for w in self.writes if w[1] == 3]
        # ESS charge: remote EMS on, mode 3, target +2 kW (plant uid 247)
        self.assertIn(("s", 247, 40029, 1), sig)
        self.assertIn(("s", 247, 40031, 3), sig)
        self.assertIn(("s32", 247, 40001, 2000), sig)
        # EV charge cap: session start (uid 1) + max charge limit
        self.assertIn(("s", 1, 41000, 0), sig)
        self.assertIn(("s32", 1, 41002, 5000), sig)
        # SMA battery charge (v2, 31/08): REAL grid charge — external mode
        # with a NEGATIVE setpoint; BatChaMaxW at its natural 7500 (the
        # magnitude is not honoured on this unit: no grid meter, bench
        # 2026-08-31 — docs/B49_strategy_review_2026-08.md §4.4)
        self.assertIn(("u32", 3, 40795, 7500), sma)
        self.assertIn(("u32", 3, 40210, 1079), sma)
        self.assertIn(("u32", 3, 40149, -1000), sma)  # negative = grid charge
        # exclusive release: per-control battery restore zeroes the external
        # setpoint FIRST (stops any residual charge/discharge), then resets
        # the charge cap, then the PV limit writes manual %
        self.assertIn(("u32", 3, 40149, 0), sma)
        self.assertIn(("u32", 3, 40795, 7500), sma)
        self.assertIn(("u32", 3, 40210, 1078), sma)
        self.assertIn(("u32", 3, 40214, 60), sma)
        # restore ordering: setpoint zeroed, then WMod released, then PV limit
        self.assertLess(
            sma.index(("u32", 3, 40149, 0)),
            sma.index(("u32", 3, 40210, 1078)),
        )
        self.assertLess(
            sma.index(("u32", 3, 40210, 1078)),
            sma.index(("u32", 3, 40214, 60)),
        )

    def test_clear_requires_control_on_multicontrol_device(self):
        c = self.collector
        c._on_command({"id": 1, "device": "sma_b49", "command": "none",
                       "params": {}})
        self.assertEqual(self.feedback[0][0], "failed")
        self.assertIn("several controls", self.feedback[0][1])
        # with an explicit control it works
        c._on_command({"id": 2, "device": "sma_b49", "command": "none",
                       "params": {"control": "pv"}})
        self.assertEqual(self.feedback[1][0], "done")

    def test_unknown_control_rejected(self):
        self.collector._on_command({"id": 1, "device": "sma_b49",
                                    "command": "charge",
                                    "params": {"control": "ess", "value": 1}})
        self.assertEqual(self.feedback[0][0], "failed")
        self.assertIn("no control", self.feedback[0][1])

    def test_zero_pauses_the_dc_charger_both_ways(self):
        """2026-11-09: a 0 on the B49 DC charger went out as a release and the
        car went on at 9.5 kW. With `zero: hold` the page sends charge 0: both
        limits at 0, and no 41000 start — that would open a session only to cap
        it at nothing, bypassing the badge, every ~30 s."""
        c = self.collector
        c._on_command({"id": 1, "device": "sigen_b49", "command": "charge",
                       "params": {"control": "ev", "value": 0}})
        self.cycle()
        self.assertEqual(self.feedback[0][0], "done")
        ev = [w for w in self.writes if w[2] in (41000, 41002, 41004)]
        self.assertEqual(ev, [("s32", 1, 41002, 0), ("s32", 1, 41004, 0)])
        snap = c._override.sync(c._driver_map, c._setpoint_hold)
        self.assertIn("ev", snap["sigen_b49"])

    def test_pause_then_release_restores_rated_once(self):
        c = self.collector
        c._on_command({"id": 1, "device": "sigen_b49", "command": "charge",
                       "params": {"control": "ev", "value": 0}})
        self.cycle()
        self.writes.clear()
        c._on_command({"id": 2, "device": "sigen_b49", "command": "none",
                       "params": {"control": "ev"}})
        self.cycle()
        self.cycle()
        self.assertEqual(self.writes, [("s32", 1, 41002, 2500), ("s32", 1, 41004, 2500)])

    def test_release_restores_rated_even_with_nothing_held(self):
        """README §9.22: a DC limit outlives the process that wrote it (Pi
        restart) or comes from outside the EMS (DC 2 at 20 kW, 2026-10-09). An
        explicit release must raise it anyway — once, not every cycle."""
        c = self.collector
        c._on_command({"id": 1, "device": "sigen_b49", "command": "none",
                       "params": {"control": "ev"}})
        self.cycle()
        self.cycle()
        self.assertEqual(self.feedback[0][0], "done")
        self.assertEqual(self.writes, [("s32", 1, 41002, 2500), ("s32", 1, 41004, 2500)])

    def test_release_with_nothing_held_touches_only_opted_in_controls(self):
        """An idle SMA battery released by hand must not write the resting
        WMod over an active PV limit; the Sigen ESS release stays as it was."""
        c = self.collector
        c._on_command({"id": 1, "device": "sma_b49", "command": "none",
                       "params": {"control": "battery"}})
        c._on_command({"id": 2, "device": "sigen_b49", "command": "none",
                       "params": {"control": "ess"}})
        self.cycle()
        self.assertEqual([f[0] for f in self.feedback], ["done", "done"])
        self.assertEqual(self.writes, [])


class B52CommandFlowTest(unittest.TestCase):
    """Site B52: Sigenstack ESS via the Eniris-style limit registers, an EVDC
    charger controlled through the plant-gateway uid, and the opt-in SolarEdge
    PV limit (restore → 100 %)."""

    def setUp(self):
        self.writes = []
        self.feedback = []

        def w_u32(ip, uid, addr, value, **kw):
            self.writes.append(("u32", uid, addr, value))

        def w_single(ip, uid, addr, value, **kw):
            self.writes.append(("s", uid, addr, value))

        def w_s32(ip, uid, addr, value, **kw):
            self.writes.append(("s32", uid, addr, value))

        self.patchers = [
            patch.object(smartcampus_ems.modbus, "write_u32", w_u32),
            patch.object(smartcampus_ems.modbus, "write_single", w_single),
            patch.object(smartcampus_ems.modbus, "write_sigen_s32", w_s32),
        ]
        for p in self.patchers:
            p.start()

        cfgs = [
            DeviceConfig(dkey="sigen_b52_stack", type="sigen_hybrid", enabled=True,
                         ip="10.0.0.159", unit_id=1,
                         options={"ess_setpoint": "limit", "ess_discharge_mode": 5}),
            DeviceConfig(dkey="sigen_b52_dc_153", type="sigen_hybrid", enabled=True,
                         ip="10.0.0.159", unit_id=5),
            DeviceConfig(dkey="solaredge_b52_inv_1", type="solaredge", enabled=True,
                         ip="10.0.0.41", port=1502, unit_id=1,
                         options={"limit_register": 62810}),
        ]
        devices = [
            (cfgs[0], SigenHybridDriver(cfgs[0])),
            (cfgs[1], SigenHybridDriver(cfgs[1])),
            (cfgs[2], SolarEdgeDriver(cfgs[2])),
        ]

        class FakeCollector(Collector):
            """Just the pieces _on_command / _apply_override touch."""

            def __init__(self, feedback_sink):
                self.config = types.SimpleNamespace(
                    site="b52", devices=devices, setpoint_refresh_s=0
                )
                self._driver_map = {d.dkey: dr for d, dr in devices}
                ovf = Path(tempfile.mkdtemp()) / "override.yaml"
                ovf.write_text(SAMPLE_B52.read_text(encoding="utf-8"))
                self._override = OverrideManager(
                    ovf, 0, sample_path=SAMPLE_B52
                )
                self._setpoint_hold = SetpointHolder(0)
                self._soc_channels = {}
                self._wake = threading.Event()
                self._mqtt = types.SimpleNamespace(
                    publish_feedback=lambda p: feedback_sink.append(
                        (p["status"], p["result"])
                    ),
                    publish_setpoint=lambda p: True,
                )

        self.collector = FakeCollector(self.feedback)

    def tearDown(self):
        for p in self.patchers:
            p.stop()

    def cycle(self):
        self.collector._override.sync(
            self.collector._driver_map, self.collector._setpoint_hold
        )
        self.collector._setpoint_hold.refresh_due(self.collector._driver_map)

    def test_stack_ess_uses_limit_registers(self):
        c = self.collector
        c._on_command({"id": 1, "device": "sigen_b52_stack",
                       "command": "charge",
                       "params": {"control": "ess", "value": 2000}})
        self.cycle()
        c._on_command({"id": 2, "device": "sigen_b52_stack",
                       "command": "discharge",
                       "params": {"control": "ess", "value": 3000}})
        self.cycle()

        self.assertEqual([f[0] for f in self.feedback], ["done", "done"])
        # Eniris-style mapping (docs/B52_sigenstack.md §4.3): remote EMS on,
        # mode 3/5, ceiling via 40032/40034 — NOT the B49 40001 target.
        # Mode 5 here, from the registry (options.ess_discharge_mode): the
        # mode this plant discharges with — 15 kW orders gave −15,0 kW on
        # 2026-10-19. B49 keeps 6 (« ESS first »): on its firmware 5 produced
        # nothing (docs/B49_strategy_review_2026-08.md §4.1).
        self.assertIn(("s", 247, 40029, 1), self.writes)
        self.assertIn(("s", 247, 40031, 3), self.writes)
        self.assertIn(("s32", 247, 40032, 2000), self.writes)
        self.assertIn(("s", 247, 40031, 5), self.writes)
        self.assertNotIn(("s", 247, 40031, 6), self.writes)
        self.assertIn(("s32", 247, 40034, 3000), self.writes)
        self.assertNotIn(("s32", 247, 40001, 2000), self.writes)
        self.assertNotIn(("s32", 247, 40001, -3000), self.writes)

        snap = c._override.sync(c._driver_map, c._setpoint_hold)
        self.assertEqual(set(snap["sigen_b52_stack"]), {"ess"})

    def test_discharge_mode_defaults_to_six_and_registry_sets_five_on_b52(self):
        # Without the option (B49, or any plant not configured): mode 6 and
        # the exact message as before the option existed.
        bare = SigenHybridDriver(DeviceConfig(
            dkey="sigen_b49", type="sigen_hybrid", enabled=True, ip="10.0.0.152", unit_id=1))
        self.writes.clear()
        msg = bare.execute("ess_discharge", {"power_w": 3000})
        self.assertIn(("s", 247, 40031, 6), self.writes)
        self.assertIn(("s32", 247, 40001, -3000), self.writes)
        self.assertTrue(msg.startswith("ESS discharge mode (40031=6, ESS first) target 3.000 kW via 40001 — ⚠"))
        # The B52 registry pins 5 on the Sigenstack (a former hand edit on the Pi).
        import yaml
        reg = yaml.safe_load((CAMPUS / "devices.b52.yaml").read_text(encoding="utf-8"))
        stack = next(d for d in reg["devices"] if d["dkey"] == "sigen_b52_stack")
        self.assertEqual(stack["options"], {"ess_setpoint": "limit", "ess_discharge_mode": 5})
        drv = SigenHybridDriver(DeviceConfig(
            dkey="sigen_b52_stack", type="sigen_hybrid", enabled=True, ip="10.0.0.150",
            unit_id=1, options=dict(stack["options"])))
        self.writes.clear()
        msg = drv.execute("ess_discharge", {"power_w": 15000})
        self.assertEqual(self.writes, [("s", 247, 40029, 1), ("s", 247, 40031, 5),
                                       ("s32", 247, 40034, 15000)])
        self.assertEqual(msg, "ESS discharge mode (40031=5) ceiling 15.000 kW via 40034")

    def test_evdc_via_gateway_uid(self):
        c = self.collector
        c._on_command({"id": 1, "device": "sigen_b52_dc_153",
                       "command": "charge",
                       "params": {"control": "ev", "value": 11000}})
        self.cycle()
        self.assertEqual(self.feedback[0][0], "done")
        # Writes must go to the device's configured unit id (plant uid 5 on the
        # stack gateway), not the gateway's own uid 1.
        self.assertIn(("s", 5, 41000, 0), self.writes)
        self.assertIn(("s32", 5, 41002, 11000), self.writes)
        self.assertNotIn(("s", 1, 41000, 0), self.writes)

    def test_ev_limit_survives_a_session_that_is_already_open(self):
        """41000 means "start the session". When a badge has already opened one
        the charger refuses a second start with exception 4 — observed on B52
        DC 5 on 2026-10-07 with a car plugged in and charging. The limit is
        what the operator actually asked for, so a refused start must not
        abort it: before this, the exception propagated and 41002 was never
        reached, which is why no power limit ever took on those units."""
        driver = self.collector._driver_map["sigen_b52_dc_153"]

        def start_refused(ip, uid, addr, value, **kw):
            if addr == 41000:
                raise smartcampus_ems.modbus.ModbusError(
                    "Modbus write exception 4 @ 41000")
            self.writes.append(("s", uid, addr, value))

        with patch.object(smartcampus_ems.modbus, "write_single", start_refused):
            result = driver.execute("ev_charge", {"power_w": 11000})

        self.assertIn(("s32", 5, 41002, 11000), self.writes)
        self.assertIn("41000", result)

    def test_ev_limit_is_written_before_the_session_starts(self):
        """Order matters on an idle charger: set the ceiling first, or the
        session can begin at full power for the moment between the two writes."""
        driver = self.collector._driver_map["sigen_b52_dc_153"]
        driver.execute("ev_charge", {"power_w": 11000})
        orden = [w for w in self.writes if w[2] in (41000, 41002)]
        self.assertEqual(orden, [("s32", 5, 41002, 11000), ("s", 5, 41000, 0)])

    def test_hold_refresh_rewrites_the_limit_but_never_restarts_the_session(self):
        """The hold re-sends a DC order every ~30 s. Until 2026-12-11 each
        re-send also wrote 41000=0, so a session ended with the badge (car
        still plugged in) could be reopened without one. The limit is
        rewritten on every refresh; the start goes out once per order."""
        c = self.collector
        c._on_command({"id": 1, "device": "sigen_b52_dc_153", "command": "charge",
                       "params": {"control": "ev", "value": 10000}})
        for _ in range(4):                      # first application + 3 refreshes
            self.cycle()
        starts = [w for w in self.writes if w[2] == 41000]
        limits = [w for w in self.writes if w[2] == 41002]
        self.assertEqual(starts, [("s", 5, 41000, 0)])
        self.assertEqual(len(limits), 4)
        self.assertTrue(all(w[3] == 10000 for w in limits))

        # a new value is the same order going on: no second start
        c._on_command({"id": 2, "device": "sigen_b52_dc_153", "command": "charge",
                       "params": {"control": "ev", "value": 7000}})
        self.cycle()
        self.assertEqual(len([w for w in self.writes if w[2] == 41000]), 1)
        self.assertIn(("s32", 5, 41002, 7000), self.writes)

    def test_a_release_or_a_pause_rearms_the_session_start(self):
        driver = self.collector._driver_map["sigen_b52_dc_153"]
        driver.execute("ev_charge", {"power_w": 10000})
        driver.execute("ev_charge", {"power_w": 10000})
        driver.execute("ev_charge", {"power_w": 0})          # pause: both limits 0
        driver.execute("ev_charge", {"power_w": 10000})
        with patch.object(driver, "_ev_rated_w", return_value=(25000, 25000)):
            driver.execute("restore", {"control": "ev"})
        driver.execute("ev_charge", {"power_w": 10000})
        self.assertEqual(len([w for w in self.writes if w[2] == 41000]), 3)

    def test_a_refused_start_is_not_retried_on_every_refresh(self):
        """A badge session already open answers exception 4: asked once, the
        refusal is logged once, not every 30 s for the whole session."""
        driver = self.collector._driver_map["sigen_b52_dc_153"]
        tries = []

        def start_refused(ip, uid, addr, value, **kw):
            if addr == 41000:
                tries.append(value)
                raise smartcampus_ems.modbus.ModbusError("exception 4")
            self.writes.append(("s", uid, addr, value))

        with patch.object(smartcampus_ems.modbus, "write_single", start_refused):
            first = driver.execute("ev_charge", {"power_w": 11000})
            again = driver.execute("ev_charge", {"power_w": 11000})
        self.assertEqual(tries, [0])
        self.assertIn("41000 refused", first)
        self.assertEqual(again, "DC charge: max 11000 W (41002)")

    def test_ev_discharge_limit_survives_a_refused_start_too(self):
        driver = self.collector._driver_map["sigen_b52_dc_153"]

        def start_refused(ip, uid, addr, value, **kw):
            if addr == 41000:
                raise smartcampus_ems.modbus.ModbusError("exception 4")
            self.writes.append(("s", uid, addr, value))

        with patch.object(smartcampus_ems.modbus, "write_single", start_refused):
            driver.execute("ev_discharge", {"power_w": 9000})

        self.assertIn(("s32", 5, 41004, 9000), self.writes)

    def test_solaredge_pv_limit_and_restore(self):
        c = self.collector
        c._on_command({"id": 1, "device": "solaredge_b52_inv_1",
                       "command": "limit",
                       "params": {"control": "pv", "value": 60}})
        self.cycle()
        self.assertEqual(self.feedback[0][0], "done")
        self.assertIn(("s", 1, 62810, 60), self.writes)

        # restore → limit released back to 100 % (no curtailment)
        c._on_command({"id": 2, "device": "solaredge_b52_inv_1",
                       "command": "none",
                       "params": {"control": "pv"}})
        self.cycle()
        self.assertEqual(self.feedback[1][0], "done")
        self.assertIn(("s", 1, 62810, 100), self.writes)
        snap = c._override.sync(c._driver_map, c._setpoint_hold)
        self.assertNotIn("solaredge_b52_inv_1", snap)

    def test_b49_mode_words_still_work_on_b52_driver(self):
        # The default (non-limit) Sigen path is unchanged for B49: same driver,
        # no options → 40001 fixed target. Guards the per-device option split.
        dev = DeviceConfig(dkey="sigen_b49", type="sigen_hybrid", enabled=True,
                           ip="10.0.0.152", unit_id=1)
        driver = SigenHybridDriver(dev)
        with patch.object(SigenHybridDriver, "_read_ro",
                          lambda self, a, n, **kw: (0, 2500)):
            driver.execute("ess_charge", {"power_w": 2000})
        self.assertIn(("s", 247, 40031, 3), self.writes)
        self.assertIn(("s32", 247, 40001, 2000), self.writes)
        self.assertNotIn(("s32", 247, 40032, 2000), self.writes)


if __name__ == "__main__":
    unittest.main()
