#!/usr/bin/env python3
"""Unit tests for the multi-control override model (README §6b, docs/ems_control.md).

Run (Pi or workstation, no external deps beyond PyYAML):
    python3 -m unittest discover -s EMS/tests -v

Covers: nested per-control override entries, flat (legacy) entries, the
exclusive-controls rule (SMA battery/pv), per-control SoC stop, the
SetpointHolder (dkey, control) keys, sc.py block patching, and the
devices.b49.yaml registry (v2 items + v1 flat).
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

EMS_ROOT = Path(__file__).resolve().parents[1]
CAMPUS = EMS_ROOT / "tests" / "fixtures" / "sites" / "campus" / "config"      # two real installations
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems.config import control_items  # noqa: E402
from smartcampus_ems.override import (  # noqa: E402
    OverrideManager,
    format_control_block,
    patch_override_text,
)
from smartcampus_ems.setpoint_hold import SetpointHolder  # noqa: E402
import yaml  # noqa: E402

SAMPLE = CAMPUS / "override.sample.b49.yaml"

SMA_CONTROLS = {
    "battery": {"modes": {
        "charge": ("battery_charge", "power_w"),
        "discharge": ("battery_discharge", "power_w"),
    }},
    "pv": {"modes": {"limit": ("power_limit", "percent")}},
}
SIGEN_CONTROLS = {
    "ess": {"modes": {
        "charge": ("ess_charge", "power_w"),
        "discharge": ("ess_discharge", "power_w"),
        "remote_ems": ("remote_ems_enable", None),
    }},
    "ev": {"modes": {
        "charge": ("ev_charge", "power_w"),
        "discharge": ("ev_discharge", "power_w"),
        "charger_on": ("charger_start", None),
        "charger_off": ("charger_stop", None),
    }},
}


class FakeDriver:
    """Minimal Driver stand-in exercising controls()/exclusive_controls()."""

    def __init__(self, controls, exclusive=False):
        self._controls = controls
        self._exclusive = exclusive
        self.executed = []

    def controls(self):
        return self._controls

    def exclusive_controls(self):
        return self._exclusive

    def supports(self, command):
        return command != "bogus"

    def execute(self, command, params):
        self.executed.append((command, params))
        return "ok"


def make_manager(tmpdir):
    ovf = Path(tmpdir) / "override.yaml"
    ovf.write_text(SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    return OverrideManager(ovf, refresh_s=0, sample_path=SAMPLE), ovf


class TestFormatBlocks(unittest.TestCase):
    def test_format_control_block(self):
        text = format_control_block("sma_b49", ["battery", "pv"], {
            "battery": {"mode": "charge", "value": 1000, "target_soc": 80,
                        "expires_at": "", "note": "n1"},
        })
        parsed = yaml.safe_load(text)
        self.assertEqual(parsed["sma_b49"]["battery"]["mode"], "charge")
        self.assertEqual(parsed["sma_b49"]["battery"]["value"], 1000)
        self.assertEqual(parsed["sma_b49"]["pv"]["mode"], "none")

    def test_patch_flat_keeps_other_blocks(self):
        text = "a_dev:\n  mode: none\n\nsma_b49:\n  mode: limit\n  value: 60\n"
        out = patch_override_text(text, "sma_b49", "limit", 40, "", "x")
        self.assertIn("a_dev:", out)
        self.assertIn("value: 40", out)


class TestOverrideManager(unittest.TestCase):
    def test_two_independent_controls_active_simultaneously(self):
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sigen = FakeDriver(SIGEN_CONTROLS)
        mgr.apply_patch("sigen_b49", "charge", 2000, "", "ess", 90,
                        control="ess", controls=["ess", "ev"])
        mgr.apply_patch("sigen_b49", "charge", 5000, "", "ev", None,
                        control="ev", controls=["ess", "ev"])
        snap = mgr.sync({"sigen_b49": sigen}, SetpointHolder(30))
        both = snap["sigen_b49"]
        self.assertEqual(both["ess"]["params"], {"power_w": 2000})
        self.assertEqual(both["ev"]["params"], {"power_w": 5000})

    def test_soc_stop_is_per_control(self):
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sigen = FakeDriver(SIGEN_CONTROLS)
        mgr.apply_patch("sigen_b49", "charge", 2000, "", "ess", 90,
                        control="ess", controls=["ess", "ev"])
        mgr.apply_patch("sigen_b49", "charge", 5000, "", "ev", 80,
                        control="ev", controls=["ess", "ev"])
        # ESS SoC reached 90 -> ess clears; EV SoC (40) far from 80 -> stays
        snap = mgr.sync({"sigen_b49": sigen}, SetpointHolder(30), soc={
            ("sigen_b49", "ess"): 91.0, ("sigen_b49", "ev"): 40.0,
        })
        self.assertNotIn("ess", snap["sigen_b49"])
        self.assertIn("ev", snap["sigen_b49"])
        # and the file now reads mode: none for ess only
        raw = yaml.safe_load(ovf.read_text())
        self.assertEqual(raw["sigen_b49"]["ess"]["mode"], "none")
        self.assertEqual(raw["sigen_b49"]["ev"]["mode"], "charge")

    def test_exclusive_patch_resets_sibling(self):
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sma = FakeDriver(SMA_CONTROLS, exclusive=True)
        mgr.apply_patch("sma_b49", "charge", 1000, "", "batt", None,
                        control="battery", controls=["battery", "pv"])
        snap = mgr.sync({"sma_b49": sma}, SetpointHolder(30))
        self.assertEqual(snap["sma_b49"]["battery"]["params"], {"power_w": 1000})
        # now apply the pv control with reset=["battery"]
        mgr.apply_patch("sma_b49", "limit", 60, "", "pv60", None,
                        control="pv", controls=["battery", "pv"],
                        reset=["battery"])
        snap = mgr.sync({"sma_b49": sma}, SetpointHolder(30))
        self.assertNotIn("battery", snap["sma_b49"])
        self.assertEqual(snap["sma_b49"]["pv"]["params"], {"percent": 60})
        # per-control restore executed for the released control
        self.assertIn(("restore", {"control": "battery"}), sma.executed)
        # per-control restore does NOT clobber the live control's registers:
        # battery restore only writes BatChaMaxW (checked by command identity)
        self.assertNotIn(("restore", {"control": "pv"}), sma.executed)

    def test_exclusive_handedit_defensive_guard(self):
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sma = FakeDriver(SMA_CONTROLS, exclusive=True)
        # a hand edit leaves BOTH controls active — the parser keeps the first
        ovf.write_text(
            "sma_b49:\n"
            "  battery:\n    mode: charge\n    value: 1000\n"
            "  pv:\n    mode: limit\n    value: 50\n"
        )
        snap = mgr.sync({"sma_b49": sma}, SetpointHolder(30))
        self.assertIn("battery", snap["sma_b49"])
        self.assertNotIn("pv", snap["sma_b49"])

    def test_note_with_colon_keeps_the_file_parseable(self):
        """An operator note is free text and often contains ':'.

        Unquoted, it broke YAML parsing for the WHOLE file, which drops every
        override on every device until someone rewrites it by hand.
        """
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sigen = FakeDriver(SIGEN_CONTROLS)
        note = 'test: negotiate from charge setpoint'
        mgr.apply_patch("sigen_b49", "charge", 2000, "", note, None,
                        control="ess", controls=["ess", "ev"])
        raw = yaml.safe_load(ovf.read_text())          # must not raise
        self.assertEqual(raw["sigen_b49"]["ess"]["note"], note)
        snap = mgr.sync({"sigen_b49": sigen}, SetpointHolder(30))
        self.assertEqual(snap["sigen_b49"]["ess"]["params"], {"power_w": 2000})

    def test_fresh_soc_is_kept_when_the_read_throttle_fires(self):
        """sync() is called far more often without a soc map than with one.

        The frequent no-soc calls (one per hold refresh, every 2 s for the
        Ambibox) keep resetting the read throttle, so the one call that does
        carry SoC is usually the one short-circuited. Returning early before
        storing it left the SoC stop condition on a stale/never-set value.
        """
        ovf = Path(tempfile.mkdtemp()) / "override.yaml"
        ovf.write_text(SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        mgr = OverrideManager(ovf, refresh_s=30, sample_path=SAMPLE)
        sigen = FakeDriver(SIGEN_CONTROLS)
        mgr.apply_patch("sigen_b49", "discharge", 2000, "", "d", 70,
                        control="ess", controls=["ess", "ev"])
        # First sync runs (throttle cold) and arms the 30 s window.
        mgr.sync({"sigen_b49": sigen}, SetpointHolder(30), soc=None)
        # Now the real SoC arrives while the throttle is still closed. It must
        # be recorded even though this call returns the cached snapshot.
        mgr.sync({"sigen_b49": sigen}, SetpointHolder(30),
                 soc={("sigen_b49", "ess"): 95.0})
        self.assertEqual(mgr._soc.get(("sigen_b49", "ess")), 95.0)

    def test_legacy_flat_entry_resolves_by_mode_word(self):
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sma = FakeDriver(SMA_CONTROLS, exclusive=True)
        ovf.write_text("sma_b49:\n  mode: limit\n  value: 50\n  note: hand\n")
        snap = mgr.sync({"sma_b49": sma}, SetpointHolder(30))
        self.assertEqual(snap["sma_b49"]["pv"]["params"], {"percent": 50})

    def test_unknown_control_and_mode_rejected(self):
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sigen = FakeDriver(SIGEN_CONTROLS)
        ovf.write_text(
            "sigen_b49:\n"
            "  bogus:\n    mode: charge\n    value: 1\n"
            "  ess:\n    mode: teleport\n    value: 1\n"
        )
        snap = mgr.sync({"sigen_b49": sigen}, SetpointHolder(30))
        self.assertEqual(snap, {})

    def test_valueless_mode(self):
        mgr, ovf = make_manager(tempfile.mkdtemp())
        sigen = FakeDriver(SIGEN_CONTROLS)
        mgr.apply_patch("sigen_b49", "charger_on", None, "", "go", None,
                        control="ev", controls=["ess", "ev"])
        snap = mgr.sync({"sigen_b49": sigen}, SetpointHolder(30))
        self.assertEqual(snap["sigen_b49"]["ev"]["command"], "charger_start")
        self.assertEqual(snap["sigen_b49"]["ev"]["params"], {})


class TestPatchKeepsTheOthers(unittest.TestCase):
    """A command on one device never touches the setpoint of another."""

    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "override.yaml"
        self.path.write_text(SAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
        self.manager = OverrideManager(self.path, 30, sample_path=SAMPLE)
        self.send("sma_b49", "battery", "charge", 1000)

    def send(self, device, control, mode, value=None):
        controls = {"sma_b49": SMA_CONTROLS, "ambibox_b49": {"": {}}, "new_b49": {"": {}}}[device]
        self.manager.apply_patch(device, mode, value, "", "web", control=control, controls=list(controls))

    def held(self):
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        return {d: e.get("battery", e).get("value") for d, e in raw.items() if e.get("battery", e).get("mode") == "charge"}

    def test_the_same_setpoint_sent_twice(self):
        for _ in range(2):
            self.send("ambibox_b49", "", "charge", 2000)
            self.assertEqual(self.held(), {"sma_b49": 1000, "ambibox_b49": 2000})

    def test_the_same_release_sent_twice(self):
        for _ in range(2):
            self.send("ambibox_b49", "", "none")
            self.assertEqual(self.held(), {"sma_b49": 1000})

    def test_a_block_deleted_by_hand(self):
        text = self.path.read_text(encoding="utf-8")
        start = text.index("ambibox_b49:\n")
        self.path.write_text(text[:start], encoding="utf-8")
        self.assertEqual(self.held(), {"sma_b49": 1000})
        self.send("ambibox_b49", "", "charge", 2000)
        self.assertEqual(self.held(), {"sma_b49": 1000, "ambibox_b49": 2000})

    def test_a_device_the_template_does_not_know(self):
        for _ in range(2):
            self.send("new_b49", "", "charge", 500)
            self.assertEqual(self.held(), {"sma_b49": 1000, "new_b49": 500})

    def test_an_unreadable_file_starts_again_from_the_template(self):
        for broken in ("", "sma_b49: [\n", "just words\n"):
            with self.subTest(broken):
                self.path.write_text(broken, encoding="utf-8")
                self.send("new_b49", "", "charge", 500)
                self.assertEqual(self.held(), {"new_b49": 500})
                self.assertIn("ambibox_b49:", self.path.read_text(encoding="utf-8"))


class TestSmaRestore(unittest.TestCase):
    """Releasing the SMA battery must take the inverter OUT of external mode.

    Regression (B49, 2026-08-26): `_restore("battery")` only reset BatChaMaxW,
    leaving WMod=1079 and the last external setpoint (40149/44425) in force —
    the inverter kept discharging at 4,2 kW minutes after the EMS had logged
    "Override cleared". Left overnight, a strategy that released the battery at
    the end of a price peak would have kept draining it into the cheap hours.
    """

    def setUp(self):
        from smartcampus_ems.config import DeviceConfig
        import smartcampus_ems.drivers.sma_tripower as sma_mod
        self.mod = sma_mod
        self.writes = []
        self._real = sma_mod.modbus.write_u32
        sma_mod.modbus.write_u32 = (
            lambda ip, uid, addr, val, port=502: self.writes.append((addr, val))
        )
        self.driver = sma_mod.SmaTripowerDriver(
            DeviceConfig(dkey="sma_b49", type="sma_tripower", enabled=True, ip="0.0.0.0")
        )

    def tearDown(self):
        self.mod.modbus.write_u32 = self._real

    def test_battery_restore_leaves_external_mode(self):
        self.driver.execute("restore", {"control": "battery"})
        written = dict(self.writes)
        self.assertEqual(written.get(40795), 7500)   # BatChaMaxW back to rated
        self.assertEqual(written.get(40210), 1078)   # WMod: external -> manual %
        self.assertEqual(written.get(40214), 100)    # and no curtailment

    def test_pv_restore_does_not_touch_the_battery_limit(self):
        self.driver.execute("restore", {"control": "pv"})
        written = dict(self.writes)
        self.assertEqual(written.get(40210), 1078)
        self.assertNotIn(40795, written)

    def test_discharge_then_restore_ends_in_the_resting_mode(self):
        self.driver.execute("battery_discharge", {"power_w": 5000})
        self.assertEqual(dict(self.writes).get(40210), 1079)   # external while held
        self.writes.clear()
        self.driver.execute("restore", {"control": "battery"})
        self.assertEqual(dict(self.writes).get(40210), 1078)   # resting after release


class TestSetpointHolder(unittest.TestCase):
    def test_per_control_holds(self):
        holder = SetpointHolder(30)
        holder.activate(("sigen_b49", "ess"), "ess_charge", {"power_w": 1000})
        holder.activate(("sigen_b49", "ev"), "ev_charge", {"power_w": 5000})
        self.assertEqual(len(holder._active), 2)
        holder.deactivate(("sigen_b49", "ess"))
        self.assertEqual(list(holder._active), [("sigen_b49", "ev")])


class TestRegistry(unittest.TestCase):
    """devices.b49.yaml must expose what the drivers actually implement."""

    @classmethod
    def setUpClass(cls):
        raw = yaml.safe_load(
            (CAMPUS / "devices.b49.yaml").read_text(encoding="utf-8")
        )
        cls.devices = {d["dkey"]: d for d in raw["devices"]}

    def test_sma_two_exclusive_items(self):
        items = control_items(self.devices["sma_b49"]["control"])
        ids = [i["id"] for i in items]
        self.assertEqual(ids, ["battery", "pv"])
        self.assertTrue(self.devices["sma_b49"]["control"]["exclusive"])
        battery = items[0]
        self.assertEqual(battery["power"]["min"], -7500)
        self.assertEqual(battery["soc"]["channel"], "battery_soc")
        self.assertEqual(items[1]["power"]["charge_mode"], "limit")
        self.assertEqual(items[1]["measure"]["channel"], "ac_power")

    def test_sigen_two_independent_items(self):
        items = control_items(self.devices["sigen_b49"]["control"])
        ids = [i["id"] for i in items]
        self.assertEqual(ids, ["ess", "ev"])
        self.assertNotIn("exclusive", self.devices["sigen_b49"]["control"])
        ess, ev = items
        self.assertEqual(ess["soc"]["channel"], "ess_soc")
        self.assertEqual(ev["soc"]["channel"], "vehicle_soc")
        self.assertEqual(ev["measure"]["channel"], "dc_output_power")
        ev_modes = {a["mode"] for a in ev["actions"]}
        self.assertEqual(ev_modes, {"charger_on", "charger_off"})
        self.assertIn("remote_ems", {a["mode"] for a in ess["actions"]})

    def test_ambibox_v1_flat_wrapped(self):
        items = control_items(self.devices["ambibox_b49"]["control"])
        self.assertEqual(len(items), 1)
        self.assertNotIn("id", items[0])
        self.assertEqual(items[0]["measure"]["scale"], -1)

    def test_sample_template_matches_drivers(self):
        raw = yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))
        self.assertEqual(
            sorted(raw["sma_b49"]), ["battery", "pv"],
            "SMA template block must be nested per control",
        )
        self.assertEqual(
            sorted(raw["sigen_b49"]), ["ess", "ev"],
            "Sigen template block must be nested per control",
        )
        self.assertIn("mode", raw["ambibox_b49"], "Ambibox stays flat (v1)")


class TestScPyPatch(unittest.TestCase):
    """sc.py patches the template text without SSH (pure string surgery)."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "sc", EMS_ROOT / "scripts" / "sc.py"
        )
        cls.sc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.sc)

    def test_nested_patch_hits_only_one_control(self):
        template = SAMPLE.read_text(encoding="utf-8")
        out = self.sc._patch_device(
            template, "sigen_b49", "charge", 2000, "", "test", 90,
            control="ess", nested=True,
        )
        raw = yaml.safe_load(out)
        self.assertEqual(raw["sigen_b49"]["ess"]["mode"], "charge")
        self.assertEqual(raw["sigen_b49"]["ess"]["value"], 2000)
        self.assertEqual(raw["sigen_b49"]["ess"]["target_soc"], 90)
        self.assertEqual(raw["sigen_b49"]["ev"]["mode"], "none")
        # other devices untouched
        self.assertEqual(raw["ambibox_b49"]["mode"], "none")

    def test_flat_patch_ambibox(self):
        template = SAMPLE.read_text(encoding="utf-8")
        out = self.sc._patch_device(
            template, "ambibox_b49", "discharge", 3000, "", "v2g",
            control="", nested=False,
        )
        raw = yaml.safe_load(out)
        self.assertEqual(raw["ambibox_b49"]["mode"], "discharge")
        self.assertEqual(raw["ambibox_b49"]["value"], 3000)

    def devices(self, site: str) -> dict:
        with mock.patch.dict(os.environ, SC_CONFIG=str(CAMPUS)):
            return self.sc.site_devices(site)

    def test_devices_come_from_the_registry(self):
        """Two installations: what sc.py had in tables of its own until 1.9.0."""
        self.assertEqual({k: list(d.controls) for k, d in self.devices("b49").items()},
                         {"sma_b49": ["battery", "pv"], "sigen_b49": ["ess", "ev"], "ambibox_b49": [""]})
        b52 = self.devices("b52")
        self.assertEqual(list(b52["sigen_b52_stack"].controls), ["ess"])
        for n in (152, 153, 154, 155, 156):
            self.assertLessEqual({"charge", "discharge", "charger_on", "charger_off"},
                                 b52[f"sigen_b52_dc_{n}"].controls["ev"])
        for n in (1, 2, 3):
            self.assertEqual(b52[f"solaredge_b52_inv_{n}"].controls, {"pv": {"limit"}})

    def test_default_device(self):
        for site, mode, wanted in (("b49", "charge", "sma_b49"), ("b49", "limit", "sma_b49"),
                                   ("b49", "charger_on", "sigen_b49"), ("b49", "wake", "ambibox_b49"),
                                   ("b52", "charge", "sigen_b52_stack"), ("b52", "remote_ems", "sigen_b52_stack")):
            with self.subTest(site=site, mode=mode):
                self.assertEqual(self.sc.default_device(self.devices(site), mode), wanted)
        # One of several alike is never chosen by the tool.
        for mode in ("limit", "charger_on", "nonsense"):
            with self.subTest(mode=mode), self.assertRaises(SystemExit):
                self.sc.default_device(self.devices("b52"), mode)

    def test_no_registry(self):
        with mock.patch.dict(os.environ, SC_CONFIG="/nowhere"), self.assertRaisesRegex(SystemExit, "SC_CONFIG"):
            self.sc.site_devices("b49")

    def test_resolve_control(self):
        devices = self.devices("b49")

        def resolve(device, mode, wanted):
            return self.sc.resolve_control(devices[device].controls, device, mode, wanted)
        self.assertEqual(resolve("sma_b49", "limit", None), ("pv", True))
        self.assertEqual(resolve("sma_b49", "charge", None), ("battery", True))
        self.assertEqual(resolve("sigen_b49", "remote_ems", None), ("ess", True))
        self.assertEqual(resolve("ambibox_b49", "charge", None), ("", False))
        # ambiguous mode on sigen demands --control
        with self.assertRaises(SystemExit):
            resolve("sigen_b49", "charge", None)
        self.assertEqual(resolve("sigen_b49", "charge", "ev"), ("ev", True))
        with self.assertRaises(SystemExit):
            resolve("sma_b49", "charge", "ess")


if __name__ == "__main__":
    unittest.main()
