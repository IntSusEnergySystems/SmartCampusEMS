"""One poll cycle's readings: device reads, health, derived channels.

No state, nothing published.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import Executor
from typing import Any

from smartcampus_ems.config import AggregateConfig, AppConfig, DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading

log = logging.getLogger(__name__)


def _read_bus(
    drivers: list[tuple[DeviceConfig, Driver]],
) -> tuple[dict[str, list[Reading] | None], float]:
    """Read the devices of one bus, one after the other: ``{dkey: rows}``, None
    after an unexpected error, and the seconds it took."""
    started = time.monotonic()
    rows: dict[str, list[Reading] | None] = {}
    for device, driver in drivers:
        try:
            rows[device.dkey] = driver.read()
        except Exception:
            log.exception("Unexpected error reading %s", device.dkey)
            rows[device.dkey] = None
    return rows, time.monotonic() - started


def collect_readings(
    drivers: list[tuple[DeviceConfig, Driver]],
    pool: Executor | None = None,
    bus_seconds: dict[str, float] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    """Read every enabled device: the buses in parallel on ``pool``, the
    devices of one bus one after the other. Returns when all are read. Without
    a pool, everything is read one after the other, in the order given.

    Returns ``(readings, health)``, both in the order of ``drivers``, where
    ``health[dkey]`` is True iff the device answered this cycle. Used by the
    YAML alert rules. ``bus_seconds`` receives the time spent on each bus.
    """
    drivers = [(device, driver) for device, driver in drivers if device.enabled]
    groups: dict[int, list[tuple[DeviceConfig, Driver]]] = {}
    for device, driver in drivers:
        groups.setdefault(id(driver.bus) if pool else 0, []).append((device, driver))
    if pool is None or len(groups) < 2:
        results = [_read_bus(group) for group in groups.values()]
    else:
        results = list(pool.map(_read_bus, groups.values()))
    rows_of: dict[str, list[Reading] | None] = {}
    for group, (rows, seconds) in zip(groups.values(), results):
        rows_of.update(rows)
        if bus_seconds is not None:
            bus_seconds[str(group[0][1].bus)] = seconds

    out: list[dict[str, Any]] = []
    health: dict[str, bool] = {}
    for device, driver in drivers:
        rows = rows_of[device.dkey]
        if rows is None:
            health[device.dkey] = False
            continue
        out.extend({"device": device.dkey, "channel": channel, "value": value, "unit": unit}
                   for channel, value, unit in rows)
        flag = driver.reachable()
        if flag is None:
            flag = any(value is not None for _, value, _ in rows)
        health[device.dkey] = bool(flag)
    return out, health


def device_health(
    config: AppConfig,
    driver_map: dict[str, Driver],
    polled: dict[str, bool],
) -> dict[str, bool]:
    """Reachability for every *enabled* config device, including those whose
    driver failed to start (counted unreachable)."""
    health: dict[str, bool] = {}
    for dev in config.devices:
        if not dev.enabled:
            continue
        if dev.dkey not in driver_map:
            health[dev.dkey] = False
        else:
            health[dev.dkey] = bool(polled.get(dev.dkey, False))
    return health


def apply_aggregates(
    readings: list[dict[str, Any]], aggregates: list[AggregateConfig]
) -> list[dict[str, Any]]:
    """Inject cross-device derived channels (e.g. eniris_b52.charger_dc = Σ DC chargers).

    Aggregates are evaluated in file order and may reference the output of
    earlier aggregates (chained sums — e.g. ``building_demand`` builds on the
    ``grid`` / ``pv`` / ``battery`` / ``charger_dc`` aggregates), so order in
    the YAML matters.

    Per-source options (see AggregateSource):
      - ``sign``: ±1 coefficient (subtraction for residual computations).
      - ``required: true``: a missing source nulls the whole aggregate — for
        essential inputs where absent ≠ 0 (the TGBT meters feeding ``grid``).

    Otherwise the previous semantics hold: sources that produced no reading
    this cycle (device disabled / unreadable) are treated as absent, not zero
    — the aggregate is emitted as long as at least one source has a value, so
    a single dropped device does not zero out the total (PV over tripped
    inverters); if NO source has a value, null is published so ``ems_latest``
    does not keep a stale total.
    """
    if not aggregates:
        return readings
    index: dict[tuple[str, str], Any] = {}
    for r in readings:
        index[(r["device"], r["channel"])] = r["value"]
    for agg in aggregates:
        if agg.compute != "sum":
            continue
        if not agg.sources:
            continue
        total = 0.0
        any_val = False
        missing_required = False
        for src in agg.sources:
            v = index.get((src.device, src.channel))
            if v is None:
                if src.required:
                    missing_required = True
                continue
            try:
                total += float(v) * src.sign
            except (TypeError, ValueError):
                continue
            any_val = True
        value: float | None = None if (missing_required or not any_val) else total
        readings.append(
            {
                "device": agg.target_device,
                "channel": agg.target_channel,
                "value": value,
                "unit": agg.unit,
            }
        )
        # Update the index so later aggregates can chain on this result
        # (a null result is seen as "missing" by required downstream terms).
        index[(agg.target_device, agg.target_channel)] = value
    return readings
