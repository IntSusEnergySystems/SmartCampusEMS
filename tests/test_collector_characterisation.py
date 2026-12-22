#!/usr/bin/env python3
"""What the collector does today, second by second (T-CHAR, ROADMAP R1 step 1).

Runs the real Collector.run() loop on a fake site with a fake clock, and
compares everything that leaves it (device reads and writes, telemetry,
setpoint mirror, command feedback, warnings, override file) with the golden
files of tests/golden/collector/. They were recorded before the split of
collector.py: a refactoring must not change a line of them.

After an INTENDED behaviour change only, record again and review the diff:

    PYTHONPATH=src python3 tests/test_collector_characterisation.py --record

Run: PYTHONPATH=src python3 -m unittest tests.test_collector_characterisation -v
"""

from __future__ import annotations

import contextlib
import difflib
import json
import logging
import re
import sys
import tempfile
import types
import unittest
from datetime import datetime as real_datetime
from datetime import timedelta, timezone
from pathlib import Path
from unittest import mock

EMS_ROOT = Path(__file__).resolve().parents[1]

# Stub paho-mqtt and requests before importing the collector (local runs without them).
for _name in ("paho", "paho.mqtt", "paho.mqtt.client", "requests"):
    try:
        __import__(_name)
    except ImportError:
        _mod = types.ModuleType(_name)
        if _name == "paho.mqtt.client":
            _mod.Client = object
            _mod.MQTT_ERR_SUCCESS = 0
        sys.modules[_name] = _mod
sys.path.insert(0, str(EMS_ROOT / "src"))

from smartcampus_ems import arp  # noqa: E402
from smartcampus_ems import collector as collector_mod  # noqa: E402
from smartcampus_ems.alerts import parse_alert_rules  # noqa: E402
from smartcampus_ems.buses import Bus  # noqa: E402
from smartcampus_ems.config import (  # noqa: E402
    AggregateConfig,
    AggregateSource,
    AppConfig,
    DeviceConfig,
    MqttConfig,
    SpoolConfig,
    SshFallbackConfig,
    StrategyConfig,
)
from smartcampus_ems.drivers.base import Driver  # noqa: E402

GOLDEN = EMS_ROOT / "tests" / "golden" / "collector"
START = real_datetime(2026, 1, 15, 12, 0, 0, tzinfo=timezone.utc)
# Inside a JSON string: holds the checkout's path and depends on the Python version.
TRACEBACK = re.compile(r'Traceback \(most recent call last\):(?:[^"\\]|\\.)*')
READ_S = 0.25            # what one device read costs on the fake clock


# ------------------------------------------------------------- the fake world


class Clock:
    """Time passes only when a device is read or the loop sleeps. Local time is
    UTC, so the goldens do not depend on the computer's time zone."""

    def __init__(self) -> None:
        self.t = 0.0

    def monotonic(self) -> float:
        return 1000.0 + self.t

    def time(self) -> float:
        return START.timestamp() + self.t

    def datetime_class(self) -> type:
        clock = self

        class Meta(type):
            def __instancecheck__(cls, obj):
                return isinstance(obj, real_datetime)

        class FakeDatetime(real_datetime, metaclass=Meta):
            @classmethod
            def now(cls, tz=None):
                now = START + timedelta(seconds=clock.t)
                return now.replace(tzinfo=None) if tz is None else now.astimezone(tz)

        return FakeDatetime


class Wake:
    """The loop's wake event: sleeping advances the clock, and runs what the
    scenario planned for that moment (an MQTT command, a cable pulled…)."""

    def __init__(self, clock: Clock, plan: list) -> None:
        self.clock, self.plan, self.flag = clock, sorted(plan, key=lambda p: p[0]), False

    def set(self) -> None:
        self.flag = True

    def clear(self) -> None:
        self.flag = False

    def wait(self, timeout: float) -> bool:
        end = self.clock.t + timeout
        while not self.flag and self.plan and self.plan[0][0] <= end:
            at, action = self.plan.pop(0)
            self.clock.t = max(self.clock.t, at)
            action()
        if not self.flag:
            self.clock.t = end
        return self.flag


class Site:
    """Shared by the fake drivers and transports of one scenario."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.events: list[list] = []
        self.dead: set[str] = set()          # read() returns only nulls
        self.broken: set[str] = set()        # read() raises
        self.online = True
        self.ssh_online = False
        self.on_command = None
        self.root = Path()

    def lose_override_files(self) -> None:
        for path in (self.root / "data/override.yaml", self.root / "config/override.sample.test.yaml"):
            path.unlink()

    def log(self, kind: str, *what) -> None:
        self.events.append([round(self.clock.t, 3), kind, *what])


class FakeDriver(Driver):
    CONTROLS = {
        "meter": {},
        "bat": {"battery": {"charge": ("battery_charge", "power_w"),
                            "discharge": ("battery_discharge", "power_w")}},
        "dc": {"ev": {"charge": ("ev_charge", "power_w"), "charger_on": ("ev_start", None)}},
        # Two controls on one register: only one at a time.
        "inv": {"battery": {"charge": ("battery_charge", "power_w")},
                "pv": {"limit": ("pv_limit", "percent")}},
        # Two independent controls that share a mode word.
        "duo": {"ess": {"charge": ("ess_charge", "power_w"), "remote_ems": ("remote", None)},
                "ev": {"charge": ("ev_charge", "power_w")}},
    }

    def __init__(self, device: DeviceConfig, site: Site) -> None:
        super().__init__(device)
        self.site, self.reads = site, 0
        self.bus = FakeBus(device, site)

    def read(self):
        dkey = self.device.dkey
        self.site.log("read", dkey)
        self.site.clock.t += READ_S
        self.reads += 1
        if dkey in self.site.broken:
            raise RuntimeError("fake read error")
        dead, n = dkey in self.site.dead, self.reads
        rows = [("power", 100.0 * n, "W")]
        if dkey in ("bat", "dc"):
            rows.append(("soc", 50.0 + n, "%"))
        return [(c, None if dead else v, u) for c, v, u in rows]

    def controls(self):
        return {cid: {"modes": modes} for cid, modes in self.CONTROLS[self.device.dkey].items()}

    def exclusive_controls(self):
        return self.device.dkey == "inv"

    def control_commands(self):
        modes = [m for c in self.CONTROLS[self.device.dkey].values() for m in c.values()]
        return {command for command, _ in modes} | {"restore"}

    def execute(self, command, params):
        self.site.log("execute", self.device.dkey, command, dict(params))
        return "ok"


class FakeBus(Bus):
    """One per device, so that every endpoint change is logged."""

    def __init__(self, device: DeviceConfig, site: Site) -> None:
        super().__init__(device)
        self.site = site

    def same_line(self, other) -> bool:
        return False

    def update_endpoint(self, ip):
        self.site.log("endpoint", self.devices[0].dkey, ip)
        return True


class FakeMqtt:
    name = "mqtt"

    def __init__(self, site: Site) -> None:
        self.site = site

    def subscribe_commands(self, callback) -> None:
        self.site.on_command = callback

    def connect(self) -> None:
        self.site.log("connect", self.name)

    def disconnect(self) -> None:
        self.site.log("disconnect", self.name)

    @property
    def connected(self) -> bool:
        return self.site.online

    def _publish(self, kind: str, payload: dict) -> bool:
        payload = json.loads(json.dumps(payload))        # as sent, not as mutated later
        if kind.startswith("telemetry"):
            payload["readings"] = [f"{r['device']}.{r['channel']} = {r['value']} {r['unit']}".rstrip()
                                   for r in payload["readings"]]
        self.site.log(kind if self.connected else f"{kind} REFUSED", payload)
        return self.connected

    def publish_telemetry(self, payload) -> bool:
        return self._publish("telemetry", payload)

    def publish_setpoint(self, payload) -> bool:
        return self._publish("setpoint", payload)

    def publish_feedback(self, payload) -> bool:
        return self._publish("feedback", payload)


class FakeSsh(FakeMqtt):
    name = "ssh"

    @property
    def connected(self) -> bool:
        return self.site.ssh_online

    def publish_telemetry(self, payload) -> bool:
        return self._publish("telemetry by ssh", payload)


class Warnings(logging.Handler):
    def __init__(self, site: Site) -> None:
        super().__init__(logging.WARNING)
        self.site = site

    def emit(self, record: logging.LogRecord) -> None:
        self.site.log(record.levelname.lower(), record.getMessage().splitlines()[0])


# -------------------------------------------------------------- the scenarios

BATTERY = {"items": [{"id": "battery", "label": "Batterie",
                      "power": {"min": -5000, "max": 5000, "step": 100, "unit": "W",
                                "charge_mode": "charge", "discharge_mode": "discharge"},
                      "measure": {"channel": "power"},
                      "soc": {"channel": "soc", "min": 0, "max": 100}}]}
EV = {"items": [{"id": "ev", "power": {"min": 0, "max": 25000, "charge_mode": "charge"},
                 "soc": {"channel": "soc"}}]}

STRATEGY = '''
def step(ems):
    ems.control("bat", "battery").charge(1500)
    ems.control("dc", "ev").charge(7000)
    if ems.read("bat", "soc") > 52:
        ems.set_interval(10)
'''


class Scenario:
    def __init__(self, *dkeys: str, until: float, **options) -> None:
        self.dkeys, self.until, self.options = dkeys, until, options
        self.plan: list[tuple[float, object]] = []

    def at(self, t: float, action) -> "Scenario":
        self.plan.append((t, action))
        return self

    def command(self, t: float, device: str, command: str, cmd_id=1, **params) -> "Scenario":
        payload = {"id": cmd_id, "device": device, "command": command, "params": params}
        return self.at(t, lambda site: (site.log("command", payload), site.on_command(payload)))


def _set(name: str, value):
    return lambda site: (site.log("plan", name, sorted(value) if isinstance(value, set) else value), setattr(site, name, value))


def scenarios() -> dict[str, Scenario]:
    s = {}
    s["1_normal_cycles"] = Scenario("meter", "bat", until=290, aggregates=True, disabled=True)

    s["2_setpoint_with_expiry"] = (
        Scenario("meter", "bat", until=260)
        .command(20, "bat", "charge", value=2000, duration_s=100, note="essai"))

    s["2_setpoint_with_target_soc"] = (
        Scenario("meter", "bat", until=260)
        .command(20, "bat", "charge", value=2000, target_soc=53)
        .command(200, "bat", "discharge", 2, value=500, control="battery")
        .command(215, "bat", "none", 3))

    s["3_realtime_burst"] = (
        Scenario("meter", "dc", until=290, realtime=True)
        .command(20, "dc", "charge", value=5000)
        .command(200, "_ems", "burst", 2, seconds=30, reason="ocpp", charge_box_id="cb1"))

    s["4_live_mode"] = (
        Scenario("meter", "dc", until=420, realtime=True)
        .command(20, "_ems", "burst", full=True, seconds=300, interval_s=5, reason="overview"))

    s["4_live_mode_stopped"] = (
        Scenario("meter", "dc", until=100, realtime=True)
        .command(20, "_ems", "burst", full=True, seconds="x", interval_s=1)
        .command(41, "_ems", "burst", 2, full=True, stop=True))

    s["5_strategy_manual_wins"] = (
        Scenario("meter", "bat", "dc", until=250, strategy=STRATEGY)
        .command(10, "bat", "pilot", pilot="auto")
        .command(20, "dc", "charge", 2, value=3000)
        .command(190, "bat", "pilot", 3, pilot="manual")
        .command(200, "dc", "none", 4))

    s["6_read_error"] = (
        Scenario("meter", "bat", until=290, alerts=True)
        .at(30, _set("broken", {"meter"})).at(150, _set("broken", set())))

    s["7_broker_down"] = (
        Scenario("meter", "bat", until=400)
        .at(30, _set("online", False))
        .command(70, "bat", "charge", value=1000)
        .at(210, _set("online", True)))

    s["7_broker_down_ssh_up"] = (
        Scenario("meter", until=200, ssh=True)
        .at(30, _set("online", False)).at(90, _set("ssh_online", True)))

    s["8_commands_refused"] = c = Scenario("meter", "bat", "inv", "duo", until=58)
    for i, (device, command, params) in enumerate([
        ("nobody", "charge", {}), ("meter", "charge", {}), ("bat", "fly", {}),
        ("bat", "charge", {"control": "pv", "value": 1}), ("bat", "charge", {}),
        ("bat", "charge", {"value": "many"}), ("bat", "charge", {"value": -1}),
        ("bat", "charge", {"value": 1, "target_soc": "x"}),
        ("bat", "charge", {"value": 1, "target_soc": 101}),
        ("bat", "charge", {"value": 1, "duration_s": "x"}),
        ("duo", "charge", {"value": 1}), ("duo", "fly", {}), ("duo", "none", {}),
        ("bat", "pilot", {"pilot": "auto"}), ("_ems", "script_get", {}),
        ("_ems", "burst", {"seconds": 60}), ("", "", {}),
    ], start=1):
        c.command(2.0 + 3 * i, device, command, i, **params)
    c.at(56, lambda site: site.on_command({"id": "x", "device": "bat", "params": "no"}))

    s["8_override_file_lost"] = (
        Scenario("bat", until=55)
        .at(5, lambda site: site.lose_override_files())
        .command(10, "bat", "charge", value=1000))

    s["8_commands_accepted"] = (
        Scenario("bat", "inv", "duo", until=110)
        .command(5, "inv", "charge", 1, value=1000)
        .command(10, "inv", "limit", 2, value=60)                    # releases inv/battery
        .command(15, "duo", "charge", 3, control="ESS", value="2000")
        .command(20, "duo", "charge", 4, control="ev", value=0, duration_s=0)
        .command(25, "duo", "remote_ems", 5, note='a "quoted": note ' + "x" * 90)
        .command(30, "inv", " LIMIT ", 6, value=50.9, target_soc="")
        .command(35, "duo", "none", 7, control="ev")
        .command(40, "bat", "none", 8))

    s["8_site_commands"] = (
        Scenario("bat", "duo", until=100, strategy=STRATEGY, realtime=True)
        .command(4, "_ems", "script_get", 1)
        .command(8, "_ems", "script_put", 2)
        .command(12, "_ems", "script_put", 3, body="def step(ems): pass\n", sha256="bad")
        .command(16, "_ems", "script_put", 4, body="def step(ems): pass\n")
        .command(20, "_ems", "script_reload", 5)
        .command(24, "_ems", "script_status", 6)
        .command(28, "_ems", "script_dance", 7)
        .command(32, "_ems", "burst", 8, seconds=60)                 # no burst device here
        .command(36, "bat", "pilot", 9, pilot="maybe")
        .command(40, "duo", "pilot", 10, pilot="auto")
        .command(44, "duo", "pilot", 11, control="ev", pilot="auto")
        .command(48, "bat", "pilot", 12, value="auto"))

    s["9_silent_device_with_mac"] = (
        Scenario("meter", "bat", until=590, macs=True)
        .at(30, _set("dead", {"meter"})).at(200, _set("dead", set())))
    return s


# ----------------------------------------------------------------- the runner


def make_config(sc: Scenario, root: Path) -> AppConfig:
    opt = sc.options
    controls = {"bat": BATTERY, "dc": EV}
    devices = [
        DeviceConfig(dkey=d, type="fake", enabled=True, ip="192.0.2.1", label=d.upper(),
                     control=controls.get(d, {}), burst=d == "dc",
                     realtime=opt.get("realtime", False),
                     mac=f"02:00:00:00:00:0{i}" if opt.get("macs") else None)
        for i, d in enumerate(sc.dkeys)]
    if opt.get("disabled"):
        devices.append(DeviceConfig(dkey="off", type="fake", enabled=False, ip="192.0.2.9"))
    override = "".join(f"{d}:\n  mode: none\n  expires_at:\n  note: \"\"\n" for d in sc.dkeys)
    for path in ("config/override.sample.test.yaml", "data/override.yaml"):
        (root / path).parent.mkdir(exist_ok=True)
        (root / path).write_text(override, encoding="utf-8")
    strategy = StrategyConfig()
    if opt.get("strategy"):
        strategy = StrategyConfig(enabled=True, path=root / "data/strategy.py",
                                  pilot_path=root / "data/pilot.yaml")
        strategy.path.write_text(opt["strategy"], encoding="utf-8")
    return AppConfig(
        site="test", poll_interval_s=60, setpoint_refresh_s=30, devices=devices,
        mqtt=MqttConfig(host="localhost"), ssh_fallback=SshFallbackConfig(enabled=opt.get("ssh", False)),
        spool=SpoolConfig(path=str(root / "data/spool.sqlite")),
        override_path=root / "data/override.yaml", alerts_path=root / "data/alerts.yaml",
        config_path=root / "config/config.yaml", strategy=strategy,
        aggregates=[AggregateConfig("total", "power", [
            AggregateSource("meter", "power", required=True),
            AggregateSource("bat", "power", sign=-1)], unit="W")] if opt.get("aggregates") else [],
        alerts=parse_alert_rules([{"id": "reach", "message": "{unreachable}/{total}: {names}"}])
        if opt.get("alerts") else [],
        realtime=opt.get("realtime", False), root=root)


@contextlib.contextmanager
def fake_time(clock: Clock):
    """time.* and every ``datetime`` name of the package, wherever it lives."""
    fake = clock.datetime_class()
    patches = [mock.patch("time.monotonic", clock.monotonic), mock.patch("time.time", clock.time)]
    patches += [mock.patch.object(m, "datetime", fake) for n, m in list(sys.modules.items())
                if n.startswith("smartcampus_ems") and getattr(m, "datetime", None) is real_datetime]
    with contextlib.ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        yield


def play(sc: Scenario) -> str:
    """Run one scenario; one JSON event per line, then the override file."""
    site = Site()
    logger = logging.getLogger("smartcampus_ems")
    handler, level, propagate = Warnings(site), logger.level, logger.propagate

    def resolve_macs(macs, **kwargs):
        site.log("arp", list(macs), kwargs)
        return {m: f"192.0.2.{10 + i}" for i, m in enumerate(macs)}

    with tempfile.TemporaryDirectory() as tmp, fake_time(site.clock), \
            mock.patch("signal.signal"), mock.patch.object(arp, "resolve_macs", resolve_macs), \
            mock.patch.object(collector_mod, "create_driver", lambda dev: FakeDriver(dev, site)), \
            mock.patch.object(collector_mod, "MqttTransport", lambda *a, **k: FakeMqtt(site)), \
            mock.patch.object(collector_mod, "SshTransport", lambda *a, **k: FakeSsh(site)):
        logger.addHandler(handler)
        logger.setLevel(logging.WARNING)
        logger.propagate = False
        try:
            site.root = Path(tmp)
            col = collector_mod.Collector(make_config(sc, Path(tmp)))
            # Read one after the other: threads would share the fake clock. The
            # parallel reads are tested in test_buses.py.
            col._bus_pool = None
            plan = [(t, lambda action=action: action(site)) for t, action in sc.plan]
            col._wake = Wake(site.clock, plan)
            plan_end = (sc.until, lambda: (col._handle_signal(15, None), col._wake.set()))
            col._wake.plan.append(plan_end)
            col.run()
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)
            logger.propagate = propagate
        lines = [json.dumps(e, ensure_ascii=False) for e in site.events]
        override = Path(tmp) / "data/override.yaml"
        lines += ["--- override.yaml",
                  override.read_text(encoding="utf-8") if override.exists() else "(no file)\n"]
        text = "\n".join(lines).replace(tmp, "<root>")
        return TRACEBACK.sub("<traceback>", text)


class CharacterisationTest(unittest.TestCase):
    maxDiff = None

    def test_the_collector_behaves_as_recorded(self):
        for name, sc in scenarios().items():
            with self.subTest(scenario=name):
                want = (GOLDEN / f"{name}.txt").read_text(encoding="utf-8")
                got = play(sc)
                if got != want:
                    diff = list(difflib.unified_diff(want.splitlines(), got.splitlines(),
                                                     "golden", "now", lineterm="", n=1))
                    self.fail("\n".join(line[:300] for line in diff[:40]))

    def test_there_is_one_golden_file_per_scenario(self):
        self.assertEqual({p.stem for p in GOLDEN.glob("*.txt")}, set(scenarios()))


if __name__ == "__main__":
    if sys.argv[1:] == ["--record"]:
        GOLDEN.mkdir(parents=True, exist_ok=True)
        for _name, _sc in scenarios().items():
            (GOLDEN / f"{_name}.txt").write_text(play(_sc), encoding="utf-8")
            print("recorded", _name)
    else:
        unittest.main()
