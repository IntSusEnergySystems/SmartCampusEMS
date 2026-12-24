"""Room thermostats, in dry run: what each room would ask for is calculated,
recorded and shown. **Nothing is driven**: this module knows no output, and a room
that names one is refused (docs/thermostats.md).

    thermostats:                     # in devices.<site>.yaml
      rooms:
        - { id: living, label: Séjour, sensor: base1/am1, switch: base1/i1 }
        - { id: attic, label: Grenier, simulated: { occupied: [7, 22] } }   # no probe yet
      hysteresis: 0.3                # °C on each side of the setpoint
      min_on_s: 600                  # a valve head takes minutes to move
      min_off_s: 600
      max_age_s: 300                 # an older measurement is unknown
      valid: [-10, 50]               # °C; anything else is a broken sensor
      window: { drop: 1.0, within_s: 300, closed_s: 1200 }     # off unless written

The setpoints and the season are settings of the people who live there: they are in
``data/thermostats.yaml``, changed from the page or by hand, never by a deployment.
"""

from __future__ import annotations

import logging
import math
import os
import re
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from smartcampus_ems.channels import Channel

log = logging.getLogger(__name__)

DEVICE = "thermostats"                  # the virtual device its channels belong to
SEASONS = ("normal", "away", "summer")
DEFAULTS = {"comfort": 20.0, "reduced": 16.0, "frost": 8.0}
BOUNDS = {"comfort": (10.0, 26.0), "reduced": (8.0, 26.0), "frost": (5.0, 12.0)}
_FRENCH = {"comfort": "confort", "reduced": "réduit", "frost": "hors gel"}
_ID = re.compile(r"[a-z][a-z0-9_]{0,30}")
_NUMBERS = {"hysteresis": (0.05, 2.0), "min_on_s": (0, 7200), "min_off_s": (0, 7200), "max_age_s": (60, 3600)}
_EPS = 1e-6                             # 20 - 0.3 is not exactly 19.7


# ---------------------------------------------------------------- configuration


@dataclass(frozen=True)
class Simulation:
    """A room without a probe, to try the thermostat: it cools towards ``outside`` and
    warms up when its own thermostat asks for heat."""

    start: float = 17.0
    outside: float = 5.0
    occupied: tuple[float, float] | None = None     # hours of the day; None = always
    # An insulated room: two days to lose two thirds of its heat, 1.5 °C per hour of heating.
    LOSS_S = 48 * 3600
    HEAT_PER_S = 1.5 / 3600

    def next(self, temperature: float, heated: bool, seconds: float) -> float:
        seconds = min(max(seconds, 0.0), 3600.0)
        return temperature + seconds * ((self.outside - temperature) / self.LOSS_S + self.HEAT_PER_S * heated)

    def present(self, hour: float) -> bool:
        return self.occupied is None or self.occupied[0] <= hour < self.occupied[1]


@dataclass(frozen=True)
class Room:
    id: str
    label: str
    sensor: tuple[str, str] | None      # device, channel; None = simulated
    switch: tuple[str, str] | None = None
    simulated: Simulation | None = None


@dataclass(frozen=True)
class Window:
    """An open window: the temperature falls by ``drop`` within ``within_s``."""

    drop: float
    within_s: float
    closed_s: float


@dataclass(frozen=True)
class ThermostatConfig:
    rooms: tuple[Room, ...]
    hysteresis: float = 0.3
    min_on_s: float = 600
    min_off_s: float = 600
    max_age_s: float = 300
    valid: tuple[float, float] = (-10.0, 50.0)
    window: Window | None = None


def _number(raw: Any, name: str, low: float, high: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not low <= raw <= high:
        raise ValueError(f"thermostats: {name} must be a number in {low:g}..{high:g}, not {raw!r}")
    return float(raw)


def _known_keys(block: dict[str, Any], known: Iterable[str], where: str) -> None:
    unknown = set(block) - set(known)
    if unknown & {"valve", "output", "control"}:
        raise ValueError(f"{where}: this version calculates only, it drives no output ({', '.join(sorted(unknown))})")
    if unknown:
        raise ValueError(f"{where}: unknown key {', '.join(sorted(map(str, unknown)))}")


def _channel(raw: Any, devices: set[str], where: str) -> tuple[str, str]:
    device, _, channel = str(raw or "").partition("/")
    if not channel or device not in devices:
        raise ValueError(f"{where}: {raw!r} is not <device>/<channel> of a device of this site")
    return device, channel


def _simulation(raw: Any, where: str) -> Simulation:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: simulated: {{}} is expected, or its settings")
    _known_keys(raw, ("start", "outside", "occupied"), where)
    settings: dict[str, Any] = {k: _number(raw[k], f"{where} {k}", -20, 40) for k in ("start", "outside") if k in raw}
    if "occupied" in raw:
        hours = raw["occupied"]
        if not isinstance(hours, list) or len(hours) != 2:
            raise ValueError(f"{where}: occupied must be [from, to], in hours")
        settings["occupied"] = tuple(_number(h, f"{where} occupied", 0, 24) for h in hours)
    return Simulation(**settings)


def parse_thermostats(raw: Any, devices: set[str]) -> ThermostatConfig | None:
    """The ``thermostats:`` block. A mistake stops the start: a thermostat that
    silently ignores a line of its configuration is worse than none."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("rooms"), list):
        raise ValueError("thermostats: a block with a list `rooms:` is expected")
    _known_keys(raw, ("rooms", "valid", "window", *_NUMBERS), "thermostats")
    rooms: list[Room] = []
    for entry in raw["rooms"]:
        name = str(entry.get("id") or "") if isinstance(entry, dict) else ""
        where = f"thermostats: room {name or entry!r}"
        if not _ID.fullmatch(name) or name in {r.id for r in rooms}:
            raise ValueError(f"{where}: `id` must be a new name in small letters, digits and _")
        _known_keys(entry, ("id", "label", "sensor", "switch", "simulated"), where)
        label, simulated = str(entry.get("label") or name), entry.get("simulated")
        if simulated is not None:
            if "sensor" in entry or "switch" in entry:
                raise ValueError(f"{where}: a room is either simulated or measured")
            rooms.append(Room(name, label, None, simulated=_simulation(simulated, where)))
        else:
            rooms.append(Room(name, label, _channel(entry.get("sensor"), devices, where),
                              _channel(entry["switch"], devices, where) if entry.get("switch") else None))
    settings: dict[str, Any] = {k: _number(raw[k], k, *_NUMBERS[k]) for k in _NUMBERS if k in raw}
    if "valid" in raw:
        pair = raw["valid"]
        if not isinstance(pair, list) or len(pair) != 2 or pair[0] >= pair[1]:
            raise ValueError("thermostats: valid must be [lowest, highest]")
        settings["valid"] = (float(pair[0]), float(pair[1]))
    if raw.get("window"):
        block = raw["window"]
        _known_keys(block, ("drop", "within_s", "closed_s"), "thermostats: window")
        settings["window"] = Window(_number(block.get("drop"), "window.drop", 0.3, 10),
                                    _number(block.get("within_s", 300), "window.within_s", 60, 3600),
                                    _number(block.get("closed_s", 1200), "window.closed_s", 60, 7200))
    return ThermostatConfig(tuple(rooms), **settings)


# -------------------------------------------------- settings of the inhabitants


class Settings:
    """``data/thermostats.yaml``: the season, and the setpoints of each room."""

    def __init__(self, path: Path, rooms: Iterable[str]) -> None:
        self._path = path
        self._rooms = tuple(rooms)
        self._stamp: tuple[float, int] | None = None
        self.season = "normal"
        self.setpoints = {room: dict(DEFAULTS) for room in self._rooms}

    def reload(self) -> None:
        """Read the file when it changed. An unreadable one changes nothing."""
        try:
            stat = self._path.stat()
        except OSError:
            return
        if (stamp := (stat.st_mtime, stat.st_size)) == self._stamp:
            return
        self._stamp = stamp
        try:
            raw = yaml.safe_load(self._path.read_text(encoding="utf-8")) or {}
            season, setpoints = self._checked(raw)
        except (OSError, ValueError, AttributeError, yaml.YAMLError) as exc:
            log.warning("%s ignored, the settings stay as they were: %s", self._path, exc)
            return
        self.season, self.setpoints = season, setpoints

    def _checked(self, raw: dict[str, Any]) -> tuple[str, dict[str, dict[str, float]]]:
        season = str(raw.get("season") or "normal")
        if season not in SEASONS:
            raise ValueError(f"season must be one of {', '.join(SEASONS)}")
        setpoints = {}
        for room in self._rooms:
            values = DEFAULTS | ((raw.get("rooms") or {}).get(room) or {})
            setpoints[room] = check_setpoints(values)
        return season, setpoints

    def change(self, params: dict[str, Any]) -> str:
        """Apply a command, ``{season}`` or ``{room, comfort, reduced, frost}``;
        ValueError when it is refused. Returns what was done."""
        season, setpoints, done = self.plan(params)
        self._write(season, setpoints)
        return done

    def plan(self, params: dict[str, Any]) -> tuple[str, dict[str, dict[str, float]], str]:
        """What ``change`` would write, and what it would say. The page checks an order
        with it; only the EMS writes. The refusals are read by the people of the house."""
        self.reload()
        if set(params) == {"season"}:
            if params["season"] not in SEASONS:
                raise ValueError("saison inconnue")
            return str(params["season"]), self.setpoints, f"saison : {params['season']}"
        room = params.get("room")
        if not isinstance(room, str) or room not in self.setpoints:
            raise ValueError("cette pièce n'existe pas")
        if len(params) < 2 or set(params) - {"room", *DEFAULTS}:
            raise ValueError("une consigne est attendue : comfort, reduced ou frost")
        values = check_setpoints(self.setpoints[room] | {k: params[k] for k in DEFAULTS if k in params})
        return (self.season, self.setpoints | {room: values},
                f"{room} : " + ", ".join(f"{_FRENCH[k]} {v:g}" for k, v in values.items()))

    def _write(self, season: str, setpoints: dict[str, dict[str, float]]) -> None:
        text = ("# Settings of the room thermostats, changed from the page or by hand (docs/thermostats.md).\n"
                + yaml.safe_dump({"season": season, "rooms": setpoints}, sort_keys=False, allow_unicode=True))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self._path)


def check_setpoints(values: dict[str, Any]) -> dict[str, float]:
    out = {}
    for name in DEFAULTS:
        value, (low, high) = values[name], BOUNDS[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError(f"{_FRENCH[name]} : une température entre {low:g} et {high:g} °C est attendue")
        out[name] = round(float(value), 1)
    if not out["frost"] <= out["reduced"] <= out["comfort"]:
        raise ValueError("il faut hors gel ≤ réduit ≤ confort")
    return out


# --------------------------------------------------------------------- decision


@dataclass
class _Seen:
    value: float
    at: float                           # monotonic


@dataclass
class RoomState:
    """What one room knows and asks for. Durations are on the monotonic clock: a
    clock set by the network, or a faster cycle, changes nothing."""

    room: Room
    temperature: _Seen | None = None
    switch: _Seen | None = None
    recent: deque[_Seen] = field(default_factory=deque)      # for the open window
    window_until: float = -math.inf
    open: bool | None = None            # None: not decided yet
    changed: float = -math.inf
    since: int = 0                      # epoch of the last change, for the page
    setpoint: float | None = None
    reason: str = ""

    def decide(self, now: float, cfg: ThermostatConfig, season: str, setpoints: dict[str, float]) -> None:
        self.setpoint, why = self._target(now, cfg, season, setpoints)
        temperature = self._fresh(self.temperature, now, cfg)
        if self.setpoint is None:
            self._set(False, now, why)
        elif temperature is None:
            # Better to heat for nothing than to let a room freeze.
            self._set(True, now, "no_sensor")
        elif now < self.window_until and temperature > setpoints["frost"]:
            self._set(False, now, "window")
        else:
            self._regulate(now, cfg, temperature, self.setpoint, why)

    def _target(self, now: float, cfg: ThermostatConfig, season: str,
                setpoints: dict[str, float]) -> tuple[float | None, str]:
        if season == "summer":
            return None, "summer"
        if season == "away":
            return setpoints["frost"], "away"
        if self.room.switch is None and self.room.simulated is None:
            return setpoints["comfort"], "comfort"
        # A switch that cannot be read counts as open, like a broken lamp in its circuit.
        present = self._fresh(self.switch, now, cfg)
        return (setpoints["comfort"], "comfort") if present else (setpoints["reduced"], "reduced")

    @staticmethod
    def _fresh(seen: _Seen | None, now: float, cfg: ThermostatConfig) -> float | None:
        return seen.value if seen is not None and now - seen.at <= cfg.max_age_s else None

    def _regulate(self, now: float, cfg: ThermostatConfig, temperature: float, setpoint: float, why: str) -> None:
        if temperature <= setpoint - cfg.hysteresis + _EPS:
            wanted = True
        elif temperature >= setpoint + cfg.hysteresis - _EPS:
            wanted = False
        else:
            wanted = self.open if self.open is not None else temperature < setpoint
        least = cfg.min_on_s if self.open else cfg.min_off_s
        if self.open is not None and wanted != self.open and now - self.changed < least:
            self.reason = "waiting"             # the valve head is still moving
            return
        self._set(wanted, now, why)

    def _set(self, wanted: bool, now: float, why: str) -> None:
        if wanted != self.open:
            self.open, self.changed, self.since = wanted, now, int(time.time())
        self.reason = why

    # ------------------------------------------------------------- readings

    def simulate(self, model: Simulation, now: float, hour: float, cfg: ThermostatConfig) -> None:
        last = self.temperature
        value = model.start if last is None else model.next(last.value, bool(self.open), now - last.at)
        self.note_temperature(value, now, cfg)
        self.switch = _Seen(float(model.present(hour)), now)

    def note_temperature(self, value: Any, now: float, cfg: ThermostatConfig) -> None:
        """A missing or impossible value is not kept: the last good one serves until
        it is too old, so that one bad reading does not move a valve."""
        low, high = cfg.valid
        if value is None or not low <= float(value) <= high:
            return
        seen = _Seen(float(value), now)
        self.temperature = seen
        if cfg.window is None:
            return
        while self.recent and now - self.recent[0].at > cfg.window.within_s:
            self.recent.popleft()
        if self.recent and max(s.value for s in self.recent) - seen.value >= cfg.window.drop:
            self.window_until = now + cfg.window.closed_s
            self.recent.clear()                 # the same fall counts once
        self.recent.append(seen)


class Thermostats:
    """All the rooms of a site. ``enabled``, ``publish_device`` and ``channels()``
    make it a signal of the catalogue, like the prices."""

    publish_device = DEVICE
    publish_label = "Thermostats (à blanc)"

    def __init__(self, config: ThermostatConfig | None, path: Path) -> None:
        self.enabled = config is not None
        self._cfg = config or ThermostatConfig(())
        self._rooms = [RoomState(room) for room in self._cfg.rooms]
        self.settings = Settings(path, [room.id for room in self._cfg.rooms])

    def channels(self) -> dict[str, Channel]:
        out: dict[str, Channel] = {}
        for room in self._cfg.rooms:
            out[f"{room.id}_setpoint"] = Channel("°C", f"{room.label} : consigne", "temperature")
            out[f"{room.id}_open"] = Channel("code", f"{room.label} : chauffage demandé", "state")
            if room.simulated:
                out[f"{room.id}_temperature"] = Channel("°C", f"{room.label} : température (simulée)", "temperature")
                out[f"{room.id}_present"] = Channel("code", f"{room.label} : présence (simulée)", "state")
        return out

    def update(self, readings: Iterable[dict[str, Any]], now: float | None = None,
               hour: float | None = None) -> list[dict[str, Any]]:
        """Take the readings of a cycle, decide, and return the channels to publish."""
        if not self.enabled:
            return []
        now = time.monotonic() if now is None else now
        if hour is None:
            clock = datetime.now()
            hour = clock.hour + clock.minute / 60
        values = {(r["device"], r["channel"]): r["value"] for r in readings}
        for state in self._rooms:
            if state.room.simulated:
                state.simulate(state.room.simulated, now, hour, self._cfg)
            elif state.room.sensor:
                state.note_temperature(values.get(state.room.sensor), now, self._cfg)
            if state.room.switch and values.get(state.room.switch) is not None:
                state.switch = _Seen(float(values[state.room.switch]), now)
        self.decide(now)
        out: dict[str, Any] = {}
        for state in self._rooms:
            out |= {f"{state.room.id}_setpoint": state.setpoint, f"{state.room.id}_open": int(bool(state.open))}
            if state.room.simulated and state.temperature and state.switch:
                out |= {f"{state.room.id}_temperature": round(state.temperature.value, 2),
                        f"{state.room.id}_present": int(state.switch.value)}
        units = self.channels()
        return [{"device": DEVICE, "channel": c, "value": v, "unit": units[c].unit} for c, v in out.items()]

    def decide(self, now: float | None = None) -> None:
        """Also between two cycles, when a setting has just changed."""
        now = time.monotonic() if now is None else now
        self.settings.reload()
        for state in self._rooms:
            state.decide(now, self._cfg, self.settings.season, self.settings.setpoints[state.room.id])

    def block(self) -> dict[str, Any] | None:
        """For the pages, in the mirror of the setpoints; changes only with a decision."""
        if not self.enabled:
            return None
        return {"season": self.settings.season, "dry_run": True, "rooms": {
            s.room.id: {"open": s.open, "setpoint": s.setpoint, "reason": s.reason, "since": s.since,
                        **self.settings.setpoints[s.room.id]} for s in self._rooms}}

    def alerts(self) -> list[dict[str, Any]]:
        if not self.enabled:
            return []
        lost = [s.room.label for s in self._rooms if s.reason == "no_sensor"]
        return [{"id": "thermostat_sensor", "status": "active" if lost else "ok", "severity": "warning",
                 "message": f"Température inconnue : {', '.join(lost)}" if lost else "",
                 "detail": {"check": "thermostats", "rooms": lost}}]


def describe(config: ThermostatConfig, mirror: dict[str, Any], latest: dict[tuple[str, str], tuple[Any, int]]) -> dict[str, Any]:
    """The rooms for a page of the site: measurements, decision, settings. ``mirror`` is
    ``block()`` as the EMS last wrote it; ``latest`` maps a channel to (value, time)."""
    rooms = []
    for room in config.rooms:
        sensor = room.sensor or (DEVICE, f"{room.id}_temperature")
        switch = (DEVICE, f"{room.id}_present") if room.simulated else room.switch
        value, ts = latest.get(sensor, (None, None))
        rooms.append({"id": room.id, "label": room.label, "simulated": room.simulated is not None,
                      "device": sensor[0], "channel": sensor[1], "temperature": value, "ts": ts,
                      "present": latest.get(switch, (None, None))[0] if switch else None,
                      "has_switch": switch is not None, **((mirror.get("rooms") or {}).get(room.id) or {})})
    return {"dry_run": True, "season": mirror.get("season"), "rooms": rooms,
            "bounds": {k: list(v) for k, v in BOUNDS.items()}}
