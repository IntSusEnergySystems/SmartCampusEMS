"""Re-apply active Modbus setpoints on a timer (SMA external mode needs refresh)."""

from __future__ import annotations

import logging
import time
from typing import Any

from smartcampus_ems.drivers.base import Driver

log = logging.getLogger(__name__)

# Holds are keyed by (dkey, control_id): a device bundling several controllable
# subsystems (SMA battery + PV limit, Sigen ESS + DC charger) keeps one
# independent hold per subsystem.
Key = tuple[str, str]


class SetpointHolder:
    """Keep supervisory setpoints alive by re-sending them periodically."""

    def __init__(self, refresh_s: float) -> None:
        self._refresh_s = refresh_s
        self._active: dict[Key, tuple[str, dict[str, Any]]] = {}
        self._last_refresh: dict[Key, float | None] = {}

    def activate(self, key: Key, command: str, params: dict[str, Any]) -> None:
        self._active[key] = (command, dict(params))
        self._last_refresh[key] = None
        log.info("Setpoint hold active on %s/%s: %s %s", key[0], key[1], command, params)

    def deactivate(self, key: Key) -> None:
        if key in self._active:
            log.info("Setpoint hold cleared on %s/%s", *key)
        self._active.pop(key, None)
        self._last_refresh.pop(key, None)

    def interval_for(self, driver: Driver | None) -> float:
        if driver is not None:
            custom = driver.hold_refresh_s()
            if custom is not None and custom > 0:
                return float(custom)
        return self._refresh_s

    def refresh_due(self, drivers: dict[str, Driver]) -> bool:
        """Re-send holds whose interval has elapsed. Return True if any hold is active."""
        if not self._active:
            return False
        now = time.monotonic()
        for key, (command, params) in list(self._active.items()):
            driver = drivers.get(key[0])
            interval = self.interval_for(driver)
            last = self._last_refresh.get(key)
            if last is not None and now - last < interval:
                continue
            if driver is None:
                continue
            if not driver.supports(command):
                log.warning("Setpoint hold: %s no longer supports %s", key[0], command)
                self.deactivate(key)
                continue
            try:
                result = driver.execute(command, params)
                log.debug("Setpoint hold refresh %s/%s: %s", key[0], command, result)
            except Exception:
                log.exception("Setpoint hold refresh failed on %s/%s", key[0], command)
            self._last_refresh[key] = now
        return True

    def next_sleep_s(self, drivers: dict[str, Driver]) -> float | None:
        """Seconds until the soonest hold refresh, or None if no hold is active."""
        if not self._active:
            return None
        now = time.monotonic()
        soonest: float | None = None
        for key in self._active:
            interval = self.interval_for(drivers.get(key[0]))
            last = self._last_refresh.get(key)
            remaining = 0.0 if last is None else max(0.0, interval - (now - last))
            if soonest is None or remaining < soonest:
                soonest = remaining
        return soonest
