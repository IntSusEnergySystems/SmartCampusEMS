"""Signs of life, for what must take over when the EMS stops deciding.

- ``Heartbeat``: some devices have an output that a guard relay watches. It is toggled
  every minute, whatever the cadence of the cycles, and only while they succeed. When it
  stops changing, the guard relay falls and the installation runs without the EMS.
- ``Watchdog``: systemd restarts the service when its main loop is stuck
  (``WatchdogSec=`` in the unit; without it, nothing is sent).

Both run on the main loop, never on a thread of their own: a thread would go on
beating while the loop is stuck. docs/heartbeat.md.
"""

from __future__ import annotations

import logging
import os
import socket
import time
from collections.abc import Iterable, Mapping
from typing import Any

from smartcampus_ems.drivers.base import Driver

log = logging.getLogger(__name__)

PERIOD_S = 60.0
# After a failure, tried again sooner than the guard relay falls.
RETRY_S = 10.0


class Heartbeat:
    def __init__(self, drivers: Iterable[Driver] = ()) -> None:
        self._drivers = {d.device.dkey: d for d in drivers if d.beats}
        self._next = dict.fromkeys(self._drivers, 0.0)              # monotonic
        self._last: dict[str, float | None] = dict.fromkeys(self._drivers)
        self._failed: dict[str, bool] = dict.fromkeys(self._drivers, False)
        # The last full cycle ended without an error. False: nothing is decided any
        # more, so the guard relay must fall.
        self.cycle_ok = False

    def tend(self) -> None:
        """Beat where it is due. Never raises."""
        if not self.cycle_ok:
            return
        for dkey, driver in self._drivers.items():
            now = time.monotonic()
            if now < self._next[dkey]:
                continue
            try:
                driver.beat()
            except Exception as exc:
                if not self._failed[dkey]:          # once, not at every attempt
                    log.error("%s: heartbeat failed: %s", dkey, exc)
                self._failed[dkey] = True
                self._next[dkey] = time.monotonic() + RETRY_S
                continue
            if self._failed[dkey] or self._last[dkey] is None:
                log.info("%s: heartbeat running", dkey)
            self._failed[dkey], self._last[dkey] = False, time.time()
            # On its own clock: a beat delayed by a long read does not shift the next ones.
            due = self._next[dkey] + PERIOD_S
            self._next[dkey] = due if due > now else now + PERIOD_S

    def wait_s(self) -> float | None:
        """Seconds until the next beat; None when there is nothing to beat."""
        if not self.cycle_ok or not self._next:
            return None
        return max(0.0, min(self._next.values()) - time.monotonic())

    def alerts(self) -> list[dict[str, Any]]:
        return [{
            "id": f"heartbeat_{dkey}", "severity": "error", "status": "active" if failed else "ok",
            "message": f"Battement de cœur interrompu : {self._drivers[dkey].device.label or dkey}."
                       " Le relais de garde retombe.",
            "detail": {"check": "heartbeat", "device": dkey},
        } for dkey, failed in self._failed.items()]

    def describe(self) -> list[dict[str, Any]]:
        """For the state file of ems-top; `last`: Unix time of the last beat."""
        return [{"device": dkey, "ok": last is not None and not self._failed[dkey],
                 "last": last and round(last, 1)} for dkey, last in self._last.items()]


class Watchdog:
    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        env = os.environ if env is None else env
        self._address = env.get("NOTIFY_SOCKET", "")
        ours = env.get("WATCHDOG_PID", str(os.getpid())) == str(os.getpid())
        limit = int(env.get("WATCHDOG_USEC") or 0) / 1e6 if ours and self._address else 0.0
        self._period = limit / 3                    # two may be late before a restart
        self._next = 0.0
        if limit:
            log.info("systemd restarts the EMS when its loop is stuck for %.0f s", limit)

    def feed(self) -> None:
        now = time.monotonic()
        if not self._period or now < self._next:
            return
        self._next = now + self._period
        address = "\0" + self._address[1:] if self._address.startswith("@") else self._address
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.sendto(b"WATCHDOG=1", address)
        except OSError as exc:
            log.warning("systemd not told that the EMS is alive: %s", exc)

    def wait_s(self) -> float | None:
        return max(0.0, self._next - time.monotonic()) if self._period else None
