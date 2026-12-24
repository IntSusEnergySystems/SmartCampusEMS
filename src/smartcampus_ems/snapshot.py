"""The current state in one local file, for the ``ems-top`` console.

With ``snapshot_path:`` in config.yaml (off by default), the collector rewrites
that JSON file after each cycle: health, buses, last readings, controls, active
alerts. Put it in memory (``/run/ems/snapshot.json``), never on an SD card.

Next to it, ``<name>.fast`` works the other way: a console that is open writes
in it to ask for « Mode rapide », on sites with ``realtime: true``. Same bounds
as the overview page (scheduler.py), and it ends by itself when the console closes.

Part of :class:`smartcampus_ems.collector.Collector`, which owns the state. The
format is a contract: docs/ems_top.md, tests/test_snapshot.py.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from smartcampus_ems import __version__
from smartcampus_ems.channels import Channel, undeclared
from smartcampus_ems.roles import role_table
from smartcampus_ems.thermostats import DEVICE

log = logging.getLogger(__name__)

FORMAT = 1
TREND_MINUTES = 10
_REQUEST_POLL_S = 1.0
# A request written longer ago than this is not acted upon.
_REQUEST_MAX_AGE_S = 60.0
# No energy is counted across a hole in the readings longer than this.
_ENERGY_GAP_S = 1200.0


def request_path(snapshot: Path) -> Path:
    return snapshot.with_suffix(".fast")


class ChannelLog:
    """Last value of every channel; for the powers, also the last ten minutes
    and the energy since midnight (or since the start of the EMS)."""

    def __init__(self, declared: dict[str, dict[str, Channel]] | None = None) -> None:
        self._declared = declared or {}             # dkey -> its driver's channels
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self._power: dict[tuple[str, str], dict[str, Any]] = {}
        self._day: Any = None
        self.energy_since = time.time()

    def _new_day(self, now: float) -> None:
        today = datetime.fromtimestamp(now).date()
        if self._day is not None and today != self._day:
            self.energy_since = datetime.combine(today, datetime.min.time()).timestamp()
            for power in self._power.values():
                power["wh"] = 0.0
        self._day = today

    def add(self, readings: list[dict[str, Any]]) -> None:
        now = time.time()
        self._new_day(now)
        for r in readings:
            key, value = (str(r["device"]), str(r["channel"])), r["value"]
            row = self.rows.setdefault(key, {"device": key[0], "channel": key[1], "ts": None})
            unit = r.get("unit") or ""
            spec = self._declared.get(key[0], {}).get(key[1]) or undeclared(unit)
            row.update(value=value, unit=unit, label=spec.label, kind=spec.kind, sign=spec.sign)
            if value is not None:
                row["ts"] = round(now, 1)
            if spec.kind == "power":
                self._add_power(key, value, now)

    def _add_power(self, key: tuple[str, str], value: Any, now: float) -> None:
        power = self._power.setdefault(key, {"last": None, "wh": 0.0, "minutes": {}})
        last, power["last"] = power["last"], None
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            return
        if last and 0 < now - last[0] <= _ENERGY_GAP_S:
            power["wh"] += (last[1] + value) / 2 * (now - last[0]) / 3600
        power["last"] = (now, value)
        minutes = power["minutes"]
        minute = int(now // 60)
        minutes[minute] = value
        for old in [m for m in minutes if m <= minute - TREND_MINUTES]:
            del minutes[old]

    def export(self) -> list[dict[str, Any]]:
        minute = int(time.time() // 60)
        out = []
        for key in sorted(self.rows):
            row = dict(self.rows[key])
            if isinstance(row["value"], float):
                row["value"] = round(row["value"], 3)
            if key in self._power:
                power = self._power[key]
                row["today_kwh"] = round(power["wh"] / 1000, 3)
                trend = [power["minutes"].get(m) for m in range(minute - TREND_MINUTES + 1, minute + 1)]
                row["trend"] = [None if v is None else round(v) for v in trend]
            out.append(row)
        return out


class FastRequests:
    """Watches the request file, on its own thread (the main loop sleeps for up
    to a cycle)."""

    def __init__(self, path: Path, callback: Callable[[dict[str, Any]], None]) -> None:
        self._path, self._callback = path, callback
        self._seen: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="fast-requests", daemon=True)

    def start(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.touch()
            # Group-writable: a user in the service's group may ask.
            self._path.chmod(0o664)
            self._seen = self._path.stat().st_mtime_ns
        except OSError as exc:
            log.warning("Fast-mode requests disabled: %s", exc)
            return
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(_REQUEST_POLL_S):
            try:
                self.check()
            except Exception:
                log.exception("Fast-mode request ignored")

    def check(self) -> None:
        try:
            stat = self._path.stat()
            if stat.st_mtime_ns == self._seen:
                return
            with self._path.open(encoding="utf-8") as fh:
                params = json.loads(fh.read(4096))
        except (OSError, ValueError):
            return                              # being written, or not for us
        self._seen = stat.st_mtime_ns
        if isinstance(params, dict) and abs(time.time() - stat.st_mtime) <= _REQUEST_MAX_AGE_S:
            self._callback(params)


class SnapshotMixin:
    """Collects the state shown by ``ems-top``. Without ``snapshot_path`` every
    method returns at once."""

    _snapshot_path: Path | None = None
    _fast_requests: FastRequests | None = None

    def _init_snapshot(self) -> None:
        self._snapshot_path = self.config.snapshot_path
        if self._snapshot_path is None:
            return
        self._channel_log = ChannelLog({d.dkey: driver.channels() for d, driver in self._drivers}
                                       | {DEVICE: self._thermostats.channels()})
        self._roles = role_table(self.config, self._driver_map)
        self._snapshot_cycle: dict[str, Any] | None = None
        self._snapshot_failed = False
        self._started_at = time.time()
        self._cycles = 0
        self._fast_requests = FastRequests(request_path(self._snapshot_path), self._on_fast_request)

    def _snapshot_after_cycle(
        self, readings: list[dict[str, Any]], health: dict[str, bool],
        alerts: list[dict[str, Any]], duration: float,
    ) -> None:
        if self._snapshot_path is None:
            return
        self._cycles += 1
        self._channel_log.add(readings)
        self._snapshot_cycle = {
            "ts": time.time(), "duration": duration, "health": health,
            "alerts": [a for a in alerts if a.get("status") == "active"],
        }
        self._write_snapshot()

    def _snapshot_after_burst(self, readings: list[dict[str, Any]]) -> None:
        if self._snapshot_path is not None:
            self._channel_log.add(readings)
            self._write_snapshot()

    def _write_snapshot(self) -> None:
        """Atomic: a reader sees the old file or the new one. Never raises: the
        console is a comfort, the cycle is not."""
        if self._snapshot_path is None or self._snapshot_cycle is None:
            return
        path = self._snapshot_path
        tmp = path.with_suffix(".tmp")
        try:
            body = json.dumps(self._build_snapshot(self._snapshot_cycle), separators=(",", ":"))
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(body, encoding="utf-8")
            tmp.chmod(0o644)
            os.replace(tmp, path)
            self._snapshot_failed = False
        except Exception:
            if not self._snapshot_failed:       # once, not at every cycle
                log.exception("Snapshot %s not written", path)
            self._snapshot_failed = True

    def _remove_snapshot(self) -> None:
        if self._snapshot_path is not None:
            with contextlib.suppress(OSError):
                self._snapshot_path.unlink()

    def _build_snapshot(self, cycle: dict[str, Any]) -> dict[str, Any]:
        fast_s = max(0.0, self._live_until - time.monotonic())
        return {
            "format": FORMAT,
            "site": self.config.site,
            "version": __version__,
            "started_at": round(self._started_at, 1),
            "ts": round(cycle["ts"], 1),
            "cycles": self._cycles,
            "cycle_s": round(cycle["duration"], 3),
            "interval_s": self._cycle_interval(),
            "base_interval_s": self._interval,
            "realtime": self._realtime,
            "fast_until": round(time.time() + fast_s) if fast_s else None,
            "transport": {"connected": bool(self._mqtt.connected), "spooled": self._spool.count()},
            "buses": self._snapshot_buses(cycle["health"]),
            "devices": self._snapshot_devices(cycle["health"]),
            "energy_since": round(self._channel_log.energy_since),
            "readings": self._channel_log.export(),
            "roles": self._roles,
            "controls": self._snapshot_controls(),
            "strategy": self._snapshot_strategy(),
            "heartbeat": self._heartbeat.describe(),
            "alerts": [{k: a.get(k) for k in ("id", "severity", "message")} for a in cycle["alerts"]],
        }

    def _snapshot_buses(self, health: dict[str, bool]) -> list[dict[str, Any]]:
        buses = {id(driver.bus): driver.bus for _, driver in self._drivers}
        return [{
            "name": str(bus),
            "devices": [d.dkey for d in bus.devices],
            "silent": [d.dkey for d in bus.devices if not health.get(d.dkey)],
            "read_s": round(self._bus_seconds[str(bus)], 3) if str(bus) in self._bus_seconds else None,
        } for bus in buses.values()]

    def _snapshot_devices(self, health: dict[str, bool]) -> list[dict[str, Any]]:
        return [{
            "dkey": d.dkey, "label": d.label or d.dkey, "type": d.type,
            "ok": bool(health.get(d.dkey)), "interval_s": d.interval_s,
        } for d in self.config.devices if d.enabled]

    def _snapshot_controls(self) -> list[dict[str, Any]]:
        """Every control, engaged or not, with what is applied to it."""
        applied = self._override.snapshot()
        pilot = self._pilot.load() if self._pilot else {}
        out = []
        for _, driver in self._drivers:
            dkey = driver.device.dkey
            for cid, spec in driver.controls().items():
                entry = applied.get(dkey, {}).get(cid)
                out.append({
                    "device": dkey, "control": cid, "label": str(spec.get("label") or ""),
                    "pilot": pilot.get((dkey, cid), "manual"),
                    "applied": entry and {k: entry.get(k) for k in
                                          ("command", "mode", "params", "source", "expires_at", "note")},
                })
        return out

    def _snapshot_strategy(self) -> dict[str, Any] | None:
        if self._strategy is None:
            return None
        state, _sha, errors, last_error = self._strategy.core()
        return {"state": state, "errors": errors, "last_error": str(last_error or "")}

    def _on_fast_request(self, params: dict[str, Any]) -> None:
        """An open console, every few seconds. Runs on the watcher's thread."""
        if not self._realtime:
            return
        was_active = self._live_active()
        remaining = self._extend_live(params)
        if not was_active:
            log.info("Live burst for ems-top: full cycle every %.0f s until +%.0f s",
                     self._live_interval, remaining)
            self._wake.set()
