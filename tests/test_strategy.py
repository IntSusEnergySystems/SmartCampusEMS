#!/usr/bin/env python3
"""Unit tests for the site strategy layer (docs/ems_strategy.md).

Run (Pi or workstation, no external deps beyond PyYAML):
    python3 -m unittest discover -s EMS/tests -v

Covers the four properties the feature is built on:
  1. **Manual wins** — a request on a manual control is dropped + reported.
  2. **Declarative** — not requesting a control releases it.
  3. **Safe** — syntax errors, crashes, timeouts and the suspension ladder
     never take the EMS down and always end with the hardware released.
  4. **Off means off** — with `strategy.enabled: false` the override manager
     behaves exactly as it did before the feature existed.
Plus: the pilot file, the control index built from the real B49 YAML, the
script-facing API (clamping, prices) and the day-ahead parser.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]
CAMPUS = EMS_ROOT / "tests" / "fixtures" / "sites" / "campus" / "config"      # two real installations
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems.config import DeviceConfig, load_config  # noqa: E402
from smartcampus_ems.override import OverrideManager  # noqa: E402
from smartcampus_ems.setpoint_hold import SetpointHolder  # noqa: E402
from smartcampus_ems.signals.dayahead import (  # noqa: E402
    DayAheadService,
    parse_energy_charts,
    parse_slot_file,
    resolution_minutes,
)
from smartcampus_ems.strategy.api import PricesView, StrategyContext  # noqa: E402
from smartcampus_ems.strategy.arbiter import merge  # noqa: E402
from smartcampus_ems.strategy.model import (  # noqa: E402
    PILOT_AUTO,
    PILOT_MANUAL,
    SOURCE_MANUAL,
    SOURCE_SCRIPT,
    ControlInfo,
    Request,
    StrategyError,
)
from smartcampus_ems.strategy.pilot import PilotManager  # noqa: E402
from smartcampus_ems.strategy.registry import build_control_index  # noqa: E402
from smartcampus_ems.strategy.runtime import StrategyRuntime  # noqa: E402
import yaml  # noqa: E402

SMA_CONTROLS = {
    "battery": {"modes": {
        "charge": ("battery_charge", "power_w"),
        "discharge": ("battery_discharge", "power_w"),
    }},
    "pv": {"modes": {"limit": ("power_limit", "percent")}},
}
AMBIBOX_CONTROLS = {
    "": {"modes": {
        "charge": ("charge", "power_w"),
        "discharge": ("discharge", "power_w"),
        "wake": ("wake_up", None),
    }},
}


class FakeDriver:
    """Same stand-in as test_override.py: records what was executed."""

    def __init__(self, controls, exclusive=False):
        self._controls = controls
        self._exclusive = exclusive
        self.executed = []

    def controls(self):
        return self._controls

    def exclusive_controls(self):
        return self._exclusive

    def supports(self, command):
        return any(
            command == c for spec in self._controls.values()
            for c, _ in spec["modes"].values()
        ) or command == "restore"

    def execute(self, command, params):
        self.executed.append((command, dict(params)))
        return "ok"

    def hold_refresh_s(self):
        return None


def sma_info(cid="battery"):
    if cid == "battery":
        return ControlInfo(
            device="sma_b49", control="battery", label="Batterie",
            unit="W", min=-7500, max=7500,
            charge_mode="charge", discharge_mode="discharge",
            measure_channel="battery_power", soc_channel="battery_soc",
            modes=SMA_CONTROLS["battery"]["modes"],
        )
    return ControlInfo(
        device="sma_b49", control="pv", label="Limite PV",
        unit="%", min=0, max=100, charge_mode="limit",
        measure_channel="ac_power", modes=SMA_CONTROLS["pv"]["modes"],
    )


class ArbiterTest(unittest.TestCase):
    """Property 1 & 2 — manual wins, and silence means release."""

    def setUp(self):
        self.controls = {("sma_b49", "battery"): sma_info(), ("sma_b49", "pv"): sma_info("pv")}

    def test_manual_control_ignores_the_script_and_reports_it(self):
        req = Request("sma_b49", "battery", "charge", 2000)
        desired, meta, source, conflicts = merge(
            {}, {}, {req.key: req}, {("sma_b49", "battery"): PILOT_MANUAL}, self.controls
        )
        self.assertEqual(desired, {})
        self.assertEqual(len(conflicts), 1)
        self.assertIn("manuel", conflicts[0])
        self.assertIn("charge 2000", conflicts[0])

    def test_auto_control_applies_the_script(self):
        req = Request("sma_b49", "battery", "charge", 2000, target_soc=90)
        desired, meta, source, conflicts = merge(
            {}, {}, {req.key: req}, {("sma_b49", "battery"): PILOT_AUTO}, self.controls
        )
        self.assertEqual(desired[("sma_b49", "battery")], ("battery_charge", {"power_w": 2000}))
        self.assertEqual(source[("sma_b49", "battery")], SOURCE_SCRIPT)
        self.assertEqual(meta[("sma_b49", "battery")]["target_soc"], 90)
        self.assertFalse(conflicts)

    def test_manual_entry_of_an_auto_control_is_ignored(self):
        """Handing a control to the script silences its override-file entry."""
        manual = {("sma_b49", "battery"): ("battery_discharge", {"power_w": 5000})}
        desired, _meta, source, _c = merge(
            manual, {("sma_b49", "battery"): {"mode": "discharge"}},
            {}, {("sma_b49", "battery"): PILOT_AUTO}, self.controls,
        )
        self.assertEqual(desired, {})   # script asked for nothing → released

    def test_mixed_devices_one_auto_two_manual(self):
        """The scenario from the specification: the script drives three
        controls, only one is in auto — two warnings, one applied setpoint."""
        reqs = {
            ("sma_b49", "battery"): Request("sma_b49", "battery", "charge", 1000),
            ("sma_b49", "pv"): Request("sma_b49", "pv", "limit", 60),
        }
        pilot = {("sma_b49", "battery"): PILOT_AUTO, ("sma_b49", "pv"): PILOT_MANUAL}
        desired, _m, source, conflicts = merge({}, {}, reqs, pilot, self.controls)
        self.assertEqual(list(desired), [("sma_b49", "battery")])
        self.assertEqual(len(conflicts), 1)

    def test_manual_layer_is_untouched_when_no_strategy(self):
        manual = {("sma_b49", "battery"): ("battery_charge", {"power_w": 500})}
        meta_in = {("sma_b49", "battery"): {"mode": "charge", "note": "n"}}
        desired, meta, source, conflicts = merge(manual, meta_in, {}, {}, {})
        self.assertEqual(desired, manual)
        self.assertEqual(source[("sma_b49", "battery")], SOURCE_MANUAL)
        self.assertFalse(conflicts)

    def test_unsupported_mode_is_a_conflict_not_a_crash(self):
        req = Request("sma_b49", "pv", "charge", 10)   # pv only knows `limit`
        _d, _m, _s, conflicts = merge(
            {}, {}, {req.key: req}, {("sma_b49", "pv"): PILOT_AUTO}, self.controls
        )
        self.assertEqual(len(conflicts), 1)
        self.assertIn("not supported", conflicts[0])


class PilotFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "pilot.yaml"
        self.mgr = PilotManager(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_missing_file_means_everything_manual(self):
        self.assertEqual(self.mgr.load(), {})
        self.assertEqual(self.mgr.get("sma_b49", "battery"), PILOT_MANUAL)

    def test_set_and_reload(self):
        self.mgr.set("sma_b49", "battery", "auto")
        self.assertEqual(self.mgr.get("sma_b49", "battery"), PILOT_AUTO)
        again = PilotManager(self.path)
        self.assertEqual(again.get("sma_b49", "battery"), PILOT_AUTO)
        self.assertEqual(again.get("sma_b49", "pv"), PILOT_MANUAL)

    def test_flat_entry_for_single_control_device(self):
        self.path.write_text("ambibox_b49: auto\n", encoding="utf-8")
        self.assertEqual(self.mgr.get("ambibox_b49", ""), PILOT_AUTO)

    def test_unparseable_file_falls_back_to_manual(self):
        self.path.write_text("sma_b49: [unbalanced\n", encoding="utf-8")
        self.assertEqual(self.mgr.load(), {})

    def test_written_file_is_valid_yaml_and_round_trips(self):
        self.mgr.set_all([("sma_b49", "battery"), ("sigen_b49", "ev")], "auto")
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["sma_b49"]["battery"], "auto")
        self.assertEqual(raw["sigen_b49"]["ev"], "auto")

    def test_ensure_creates_an_all_manual_file_once(self):
        self.mgr.ensure([("sma_b49", "battery")])
        self.assertTrue(self.path.is_file())
        self.mgr.set("sma_b49", "battery", "auto")
        self.mgr.ensure([("sma_b49", "battery")])       # must not clobber
        self.assertEqual(self.mgr.get("sma_b49", "battery"), PILOT_AUTO)


class ContextApiTest(unittest.TestCase):
    def build(self, pilot=None, readings=None, prices=None):
        return StrategyContext(
            site="b49",
            now=datetime(2026, 8, 26, 12, 0, 0),
            readings=readings or {"sma_b49": {"battery_soc": 55.0, "battery_power": -800.0}},
            controls={("sma_b49", "battery"): sma_info(), ("sma_b49", "pv"): sma_info("pv")},
            pilot=pilot or {("sma_b49", "battery"): PILOT_AUTO},
            prices=prices,
        )

    def test_unknown_channel_is_reported_once(self):
        """A typo in a channel name must not read as a silent None forever —
        that is how `eem_b49.p_total` (the meter publishes `p`) shipped in the
        first sample script."""
        seen = set()
        ctx = StrategyContext(
            site="b49", now=datetime.now(),
            readings={"eem_b49": {"p": -300.0}},
            controls={}, pilot={},
            known={"eem_b49": {"p", "u1", "f"}},
            unknown_sink=seen,
        )
        self.assertIsNone(ctx.read("eem_b49", "p_total"))
        self.assertEqual(len(ctx.logs), 1)
        self.assertIn("p_total", ctx.logs[0][1])
        self.assertIn("p", ctx.logs[0][1])
        ctx.read("eem_b49", "p_total")          # already reported → quiet
        self.assertEqual(len(ctx.logs), 1)
        self.assertEqual(seen, {("eem_b49", "p_total")})

    def test_a_real_but_null_channel_is_not_reported(self):
        """An unreachable device reads null on channels that do exist; that is
        an outage, not a typo, and must stay quiet."""
        ctx = StrategyContext(
            site="b49", now=datetime.now(),
            readings={"sma_b49": {}}, controls={}, pilot={},
            known={"sma_b49": {"battery_soc", "ac_power"}},
        )
        self.assertIsNone(ctx.read("sma_b49", "battery_soc"))
        self.assertEqual(ctx.logs, [])

    def test_read_and_default(self):
        ctx = self.build()
        self.assertEqual(ctx.read("sma_b49", "battery_soc"), 55.0)
        self.assertIsNone(ctx.read("sma_b49", "nope"))
        self.assertEqual(ctx.read("nope", "nope", default=7), 7)

    def test_control_records_a_request(self):
        ctx = self.build()
        ctx.control("sma_b49", "battery").charge(2000, target_soc=90)
        req = ctx.requests[("sma_b49", "battery")]
        self.assertEqual((req.mode, req.value, req.target_soc), ("charge", 2000, 90))

    def test_values_are_clamped_to_the_yaml_bounds(self):
        ctx = self.build()
        ctx.control("sma_b49", "battery").charge(999_999)
        self.assertEqual(ctx.requests[("sma_b49", "battery")].value, 7500)
        self.assertTrue(any("hors bornes" in msg for _lvl, msg in ctx.logs))

    def test_signed_power_helper(self):
        ctx = self.build()
        ctx.control("sma_b49", "battery").power(-1500)
        self.assertEqual(ctx.requests[("sma_b49", "battery")].mode, "discharge")
        ctx.control("sma_b49", "battery").power(0)
        self.assertNotIn(("sma_b49", "battery"), ctx.requests)

    def test_signed_power_zero_on_a_hold_control_is_zero_watts(self):
        """Like the web slider: on a `zero: hold` control (Sigen DC chargers)
        power(0) asks for 0 W; a release would hand the car full power."""
        ev = ControlInfo(
            device="sigen_b49", control="ev", unit="W", min=-10000, max=10000,
            charge_mode="charge", discharge_mode="discharge", zero_hold=True,
            modes={"charge": ("ev_charge", "power_w"),
                   "discharge": ("ev_discharge", "power_w")},
        )
        ctx = StrategyContext(
            site="b49", now=datetime(2026, 11, 9, 21, 0, 0), readings={},
            controls={ev.key: ev}, pilot={ev.key: PILOT_AUTO},
        )
        ctx.control("sigen_b49", "ev").power(0)
        req = ctx.requests[ev.key]
        self.assertEqual((req.mode, req.value), ("charge", 0))

    def test_last_call_wins(self):
        ctx = self.build()
        bat = ctx.control("sma_b49", "battery")
        bat.charge(1000)
        bat.discharge(2000)
        self.assertEqual(ctx.requests[("sma_b49", "battery")].mode, "discharge")

    def test_measured_uses_the_control_channel(self):
        ctx = self.build()
        self.assertEqual(ctx.control("sma_b49", "battery").measured, -800.0)
        self.assertEqual(ctx.control("sma_b49", "battery").soc, 55.0)

    def test_auto_flag_reflects_the_pilot_map(self):
        ctx = self.build()
        self.assertTrue(ctx.control("sma_b49", "battery").auto)
        self.assertFalse(ctx.control("sma_b49", "pv").auto)

    def test_one_way_control_refuses_discharge(self):
        ctx = self.build()
        with self.assertRaises(StrategyError):
            ctx.control("sma_b49", "pv").discharge(10)

    def test_unknown_control_raises_a_readable_error(self):
        ctx = self.build()
        with self.assertRaises(StrategyError) as cm:
            ctx.control("nope", "battery")
        self.assertIn("known:", str(cm.exception))

    def test_set_interval_is_clamped(self):
        ctx = StrategyContext(
            site="b49", now=datetime.now(), readings={}, controls={}, pilot={},
            interval=60, interval_bounds=(2.0, 900.0),
        )
        self.assertEqual(ctx.set_interval(0.1), 2.0)
        self.assertEqual(ctx.set_interval(5), 5.0)
        self.assertEqual(ctx.interval, 5.0)


class PricesViewTest(unittest.TestCase):
    def setUp(self):
        base = datetime(2026, 8, 26, 0, 0)
        # 24 hourly slots, cheapest at 03:00, most expensive at 19:00
        self.slots = [(base + timedelta(hours=h), 100.0 + (h - 3) ** 2) for h in range(24)]
        self.now = base + timedelta(hours=3, minutes=30)
        self.view = PricesView(self.slots, now=self.now, resolution_min=60)

    def test_now_and_at(self):
        self.assertEqual(self.view.now, 100.0)
        self.assertEqual(self.view.at(datetime(2026, 8, 26, 19, 30)), 100.0 + 16 ** 2)

    def test_rank_zero_at_the_cheapest_hour(self):
        self.assertEqual(self.view.rank(), 0)

    def test_cheapest_returns_start_times(self):
        cheapest = self.view.cheapest(3)
        self.assertEqual(cheapest[0], datetime(2026, 8, 26, 3, 0))
        self.assertEqual(len(cheapest), 3)

    def test_is_cheap_and_is_expensive(self):
        self.assertTrue(self.view.is_cheap())
        self.assertFalse(self.view.is_expensive())

    def test_unavailable_view_is_harmless(self):
        empty = PricesView(now=self.now)
        self.assertFalse(empty.available)
        self.assertIsNone(empty.now)
        self.assertEqual(empty.cheapest(3), [])
        self.assertFalse(empty.is_cheap())
        self.assertEqual(empty.stats["count"], 0)


class DayAheadParsingTest(unittest.TestCase):
    def test_energy_charts_payload(self):
        payload = {
            "unix_seconds": [1787740200, 1787741100, 1787742000],
            "price": [159.69, None, 157.26],
            "unit": "EUR / MWh",
        }
        slots, unit = parse_energy_charts(payload)
        self.assertEqual(len(slots), 2)          # the null slot is dropped
        self.assertEqual(unit, "EUR / MWh")
        self.assertLess(slots[0][0], slots[1][0])

    def test_resolution_inference(self):
        base = datetime(2026, 8, 26, 0, 0)
        quarter = [(base + timedelta(minutes=15 * i), 1.0) for i in range(6)]
        hourly = [(base + timedelta(hours=i), 1.0) for i in range(6)]
        self.assertEqual(resolution_minutes(quarter), 15)
        self.assertEqual(resolution_minutes(hourly), 60)

    def test_slot_file_round_trip_through_the_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "dayahead.json"
            svc = DayAheadService(enabled=True, source="file", cache_path=cache)
            svc._slots = [(datetime(2026, 8, 26, 0, 0), 42.0)]
            svc._updated_at = datetime(2026, 8, 26, 1, 0)
            svc._write_cache()
            other = DayAheadService(enabled=True, cache_path=cache)
            other._load_cache()
            slots, updated, _err, _res = other.snapshot()
            self.assertEqual(slots[0][1], 42.0)
            self.assertEqual(updated, datetime(2026, 8, 26, 1, 0))

    def test_telemetry_reports_the_current_and_the_next_slot(self):
        """Regression: the `next` channel used a wider window than `current`,
        so it also matched the current slot and republished its price."""
        svc = DayAheadService(enabled=True, publish_device="signals_b49")
        now = datetime.now().replace(minute=0, second=0, microsecond=0)
        svc._slots = [(now, 10.0), (now + timedelta(hours=1), 20.0),
                      (now + timedelta(hours=2), 30.0)]
        svc._updated_at = now
        values = dict((c, v) for c, v, _u in svc.telemetry())
        self.assertEqual(values["dayahead_eur_mwh"], 10.0)
        self.assertEqual(values["dayahead_next_eur_mwh"], 20.0)
        # day_min/day_max cover TODAY only, so near midnight the later slots
        # fall on tomorrow — compare against the same filter rather than
        # against constants that depend on the wall clock.
        today = [p for t, p in svc._slots if t.date() == now.date()]
        self.assertEqual(values["dayahead_day_min_eur_mwh"], min(today))
        self.assertEqual(values["dayahead_day_max_eur_mwh"], max(today))

    def test_disabled_service_publishes_nothing_and_never_fetches(self):
        svc = DayAheadService(enabled=False, publish_device="signals_b49")
        self.assertEqual(svc.telemetry(), [])
        self.assertFalse(svc.refresh())

    def test_file_source_parsing(self):
        payload = {"slots": [["2026-08-26T00:00", 30.0], ["2026-08-26T01:00", 40.0]]}
        slots, _unit = parse_slot_file(payload)
        self.assertEqual([p for _t, p in slots], [30.0, 40.0])


SCRIPT_OK = """
def step(ems):
    ems.log("hello")
    ems.control("sma_b49", "battery").charge(1234)
"""

SCRIPT_SYNTAX_ERROR = """
def step(ems)
    pass
"""

SCRIPT_CRASH = """
def step(ems):
    raise RuntimeError("boom")
"""

SCRIPT_SLOW = """
import time

def step(ems):
    time.sleep(3)
"""

SCRIPT_NO_STEP = """
X = 1
"""


class RuntimeTest(unittest.TestCase):
    """Property 3 — nothing a script does can take the EMS down."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "strategy.b49.py"
        self.rt = StrategyRuntime(self.path, timeout_s=0.4, max_errors=2)

    def tearDown(self):
        self.tmp.cleanup()

    def ctx(self):
        return StrategyContext(
            site="b49", now=datetime.now(),
            readings={"sma_b49": {"battery_soc": 50.0}},
            controls={("sma_b49", "battery"): sma_info()},
            pilot={("sma_b49", "battery"): PILOT_AUTO},
        )

    def test_happy_path(self):
        ok, _msg = self.rt.install(SCRIPT_OK)
        self.assertTrue(ok)
        result = self.rt.run(self.ctx())
        self.assertTrue(result.ok)
        self.assertEqual(result.requests[("sma_b49", "battery")].value, 1234)
        self.assertEqual(self.rt.status()["state"], "ok")
        self.assertTrue(any(entry["msg"] == "hello" for entry in self.rt.logs()))

    def test_syntax_error_is_not_installed_and_keeps_the_previous_script(self):
        self.rt.install(SCRIPT_OK)
        ok, message = self.rt.install(SCRIPT_SYNTAX_ERROR)
        self.assertFalse(ok)
        self.assertIn("syntaxe", message)
        self.assertIn("ligne", message)
        # the good script is still the one on disk and still runs
        self.assertIn("hello", self.path.read_text(encoding="utf-8"))
        self.assertTrue(self.rt.run(self.ctx()).ok)

    def test_syntax_error_quotes_the_SUBMITTED_line_not_the_old_file(self):
        """Regression: CPython fills SyntaxError.text from the file at
        exc.filename when it exists, so validating a new script against the
        old script's path quoted the OLD file's line under a correct line
        number — seen live on B49 (2026-08-26)."""
        self.rt.install(SCRIPT_OK)
        broken = "# marker line one\ndef step(ems)\n    pass\n"
        ok, message = self.rt.install(broken)
        self.assertFalse(ok)
        self.assertIn("ligne 2", message)
        self.assertIn("def step(ems)", message)
        self.assertNotIn("marker line one", message)
        self.assertNotIn("ems.control", message)   # not a line of the old script

    def test_missing_step_is_rejected(self):
        ok, message = self.rt.install(SCRIPT_NO_STEP)
        self.assertFalse(ok)
        self.assertIn("step(ems)", message)

    def test_crash_holds_then_suspends_and_releases(self):
        self.rt.install(SCRIPT_OK)
        self.rt.run(self.ctx())                       # one good cycle to hold
        self.path.write_text(SCRIPT_CRASH, encoding="utf-8")
        time.sleep(0.01)
        first = self.rt.run(self.ctx())               # error 1/2 → hold
        self.assertFalse(first.ok)
        second = self.rt.run(self.ctx())              # error 2/2 → suspend
        self.assertFalse(second.ok)
        self.assertEqual(second.requests, {})         # everything released
        self.assertTrue(self.rt.suspended)
        self.assertEqual(self.rt.status()["state"], "suspended")

    def test_timeout_abandons_the_cycle(self):
        self.rt.install(SCRIPT_SLOW)
        result = self.rt.run(self.ctx())
        self.assertFalse(result.ok)
        self.assertIn("dépassé", result.error)

    def test_resume_clears_a_suspension(self):
        self.rt.install(SCRIPT_CRASH)
        self.rt.run(self.ctx())
        self.rt.run(self.ctx())
        self.assertTrue(self.rt.suspended)
        self.rt.install(SCRIPT_OK)
        self.assertFalse(self.rt.suspended)
        self.assertTrue(self.rt.run(self.ctx()).ok)

    def test_state_survives_a_reload(self):
        self.rt.install("def step(ems):\n    ems.state['n'] = ems.state.get('n', 0) + 1\n")
        self.rt.run(self.ctx())
        self.rt.run(self.ctx())
        self.rt.install("def step(ems):\n    ems.state['n'] = ems.state.get('n', 0) + 10\n")
        self.rt.run(self.ctx())
        self.assertEqual(self.rt._state["n"], 12)

    def test_setup_is_called_on_load(self):
        self.rt.install("def setup(ems):\n    ems.state['ready'] = True\n\ndef step(ems):\n    pass\n")
        self.assertTrue(self.rt._state.get("ready"))

    def test_oversized_script_refused(self):
        ok, message = self.rt.install("# pad\n" * 40000)
        self.assertFalse(ok)
        self.assertIn("volumineux", message)


class OverrideIntegrationTest(unittest.TestCase):
    """Property 4 — with no strategy the manager behaves exactly as before,
    and with one the two layers coexist through the real reconciliation."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "override.yaml"
        self.path.write_text(
            "sma_b49:\n  battery:\n    mode: none\n    expires_at:\n    note: \"\"\n"
            "  pv:\n    mode: none\n    expires_at:\n    note: \"\"\n",
            encoding="utf-8",
        )
        self.driver = FakeDriver(SMA_CONTROLS, exclusive=True)
        self.drivers = {"sma_b49": self.driver}
        self.holder = SetpointHolder(30)
        self.mgr = OverrideManager(self.path, 0.0)
        self.controls = {("sma_b49", "battery"): sma_info(), ("sma_b49", "pv"): sma_info("pv")}

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_strategy_arguments_is_the_legacy_behaviour(self):
        self.path.write_text(
            "sma_b49:\n  battery:\n    mode: charge\n    value: 1000\n"
            "    expires_at:\n    note: \"\"\n",
            encoding="utf-8",
        )
        snap = self.mgr.sync(self.drivers, self.holder)
        self.assertEqual(snap["sma_b49"]["battery"]["command"], "battery_charge")
        self.assertNotIn("source", snap["sma_b49"]["battery"])   # unchanged payload

    def test_script_request_on_an_auto_control_is_applied_and_stamped(self):
        req = Request("sma_b49", "battery", "charge", 2500)
        snap = self.mgr.sync(
            self.drivers, self.holder,
            requests={req.key: req},
            pilot={("sma_b49", "battery"): PILOT_AUTO},
            controls=self.controls,
        )
        entry = snap["sma_b49"]["battery"]
        self.assertEqual(entry["params"], {"power_w": 2500})
        self.assertEqual(entry["source"], SOURCE_SCRIPT)
        self.assertFalse(self.mgr.conflicts)

    def test_mirror_carries_the_generic_mode_word(self):
        """The control page reasons in mode words (that is what the YAML
        sliders declare), so the mirror must carry `mode` next to the
        driver-level `command` — otherwise it cannot tell a charge setpoint
        from a discharge one."""
        self.path.write_text(
            "sma_b49:\n  battery:\n    mode: discharge\n    value: 1200\n"
            "    expires_at:\n    note: \"\"\n",
            encoding="utf-8",
        )
        snap = self.mgr.sync(self.drivers, self.holder)
        entry = snap["sma_b49"]["battery"]
        self.assertEqual(entry["command"], "battery_discharge")
        self.assertEqual(entry["mode"], "discharge")

    def test_dropping_the_request_releases_the_control(self):
        req = Request("sma_b49", "battery", "charge", 2500)
        pilot = {("sma_b49", "battery"): PILOT_AUTO}
        self.mgr.sync(self.drivers, self.holder, requests={req.key: req},
                      pilot=pilot, controls=self.controls)
        self.driver.executed.clear()
        snap = self.mgr.sync(self.drivers, self.holder, requests={},
                             pilot=pilot, controls=self.controls)
        self.assertEqual(snap, {})
        self.assertIn(("restore", {"control": "battery"}), self.driver.executed)

    def test_manual_wins_over_the_script_on_the_real_manager(self):
        self.path.write_text(
            "sma_b49:\n  battery:\n    mode: discharge\n    value: 1500\n"
            "    expires_at:\n    note: \"\"\n",
            encoding="utf-8",
        )
        req = Request("sma_b49", "battery", "charge", 2500)
        snap = self.mgr.sync(
            self.drivers, self.holder,
            requests={req.key: req},
            pilot={("sma_b49", "battery"): PILOT_MANUAL},
            controls=self.controls,
        )
        self.assertEqual(snap["sma_b49"]["battery"]["command"], "battery_discharge")
        self.assertEqual(len(self.mgr.conflicts), 1)

    def test_script_soc_stop_does_not_patch_the_operator_file(self):
        before = self.path.read_text(encoding="utf-8")
        req = Request("sma_b49", "battery", "charge", 2000, target_soc=80)
        snap = self.mgr.sync(
            self.drivers, self.holder,
            soc={("sma_b49", "battery"): 85.0},
            requests={req.key: req},
            pilot={("sma_b49", "battery"): PILOT_AUTO},
            controls=self.controls,
        )
        self.assertEqual(snap, {})                                  # request dropped
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)  # file intact


class ControlIndexTest(unittest.TestCase):
    """The index is built from the REAL B49 registry, so a YAML mistake that
    would hide a control from the strategy fails here."""

    def setUp(self):
        raw = yaml.safe_load((CAMPUS / "devices.b49.yaml").read_text(encoding="utf-8"))
        self.devices = [
            DeviceConfig(
                dkey=d["dkey"], type=d["type"], enabled=bool(d.get("enabled", True)),
                ip=d.get("ip", "0.0.0.0"), label=d.get("label", ""),
                control=dict(d.get("control") or {}),
            )
            for d in raw["devices"]
        ]

    def test_b49_controls_are_all_exposed(self):
        index = build_control_index(
            self.devices,
            {
                "sma_b49": SMA_CONTROLS,
                "sigen_b49": {
                    "ess": {"modes": {"charge": ("ess_charge", "power_w"),
                                      "discharge": ("ess_discharge", "power_w"),
                                      "remote_ems": ("remote_ems_enable", None)}},
                    "ev": {"modes": {"charge": ("ev_charge", "power_w"),
                                     "discharge": ("ev_discharge", "power_w"),
                                     "charger_on": ("charger_start", None),
                                     "charger_off": ("charger_stop", None)}},
                },
                "ambibox_b49": AMBIBOX_CONTROLS,
            },
        )
        self.assertEqual(
            sorted(index),
            [("ambibox_b49", ""), ("sigen_b49", "ess"), ("sigen_b49", "ev"),
             ("sma_b49", "battery"), ("sma_b49", "pv")],
        )
        battery = index[("sma_b49", "battery")]
        self.assertEqual((battery.min, battery.max, battery.unit), (-7500.0, 7500.0, "W"))
        self.assertEqual(battery.soc_channel, "battery_soc")
        self.assertTrue(battery.bidirectional)
        pv = index[("sma_b49", "pv")]
        self.assertFalse(pv.bidirectional)      # curtailment slider is one-way
        ambibox = index[("ambibox_b49", "")]
        self.assertEqual(ambibox.measure_scale, -1.0)
        # no « Réveiller la borne » button since 2026-11-26: it replaced the
        # held setpoint and cannot renegotiate a direct-charge session
        # (docs/V2G_charging.md §7) — `wake` remains a driver mode word
        self.assertNotIn("wake", ambibox.actions)
        # `zero: hold` — on the DC charger 0 is 0 W, not a release (2026-11-09)
        self.assertTrue(index[("sigen_b49", "ev")].zero_hold)
        self.assertFalse(index[("sigen_b49", "ess")].zero_hold)
        self.assertFalse(battery.zero_hold)

    def test_read_only_device_is_not_exposed(self):
        index = build_control_index(self.devices, {"sma_b49": SMA_CONTROLS})
        self.assertNotIn(("eem_b49", ""), index)


class SampleScriptTest(unittest.TestCase):
    """The shipped samples must load and run against the real control index."""

    def _run(self, sample: Path, readings, controls):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "strategy.py"
            path.write_text(sample.read_text(encoding="utf-8"), encoding="utf-8")
            rt = StrategyRuntime(path, timeout_s=2)
            ok, message = rt.reload(force=True)
            self.assertTrue(ok, message)
            ctx = StrategyContext(
                site="b49", now=datetime(2026, 8, 26, 12, 0),
                readings=readings, controls=controls,
                pilot={key: PILOT_AUTO for key in controls},
                prices=PricesView(
                    [(datetime(2026, 8, 26, h, 0), 50.0 + h) for h in range(24)],
                    now=datetime(2026, 8, 26, 12, 0),
                ),
            )
            result = rt.run(ctx)
            self.assertTrue(result.ok, result.error)
            return result

    def test_b49_sample_runs_and_is_inert_by_default(self):
        result = self._run(
            CAMPUS / "strategy.b49.sample.py",
            {"sma_b49": {"battery_soc": 55.0, "ac_power": 1200.0},
             "eem_b49": {"p": -300.0}},
            {("sma_b49", "battery"): sma_info(), ("sma_b49", "pv"): sma_info("pv")},
        )
        self.assertEqual(result.requests, {})      # PILOTAGE_PAR_LES_PRIX = False

    def test_b52_sample_runs(self):
        result = self._run(
            CAMPUS / "strategy.b52.sample.py",
            {"eniris_b52": {"pv": 12000.0, "grid": 4000.0}},
            {},
        )
        self.assertEqual(result.requests, {})


if __name__ == "__main__":
    unittest.main()
