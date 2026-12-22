"""One poll cycle's readings: device reads, health, derived channels.

Pure functions: no state, no clock, nothing published.
"""

from __future__ import annotations

import logging
from typing import Any

from smartcampus_ems.config import AggregateConfig, AppConfig, DeviceConfig
from smartcampus_ems.drivers.base import Driver

log = logging.getLogger(__name__)


def collect_readings(
    drivers: list[tuple[DeviceConfig, Driver]],
) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    """Poll every enabled driver.

    Returns ``(readings, health)`` where ``health[dkey]`` is True iff the
    device answered this cycle. Used by the YAML alert rules.
    """
    out: list[dict[str, Any]] = []
    health: dict[str, bool] = {}
    for device, driver in drivers:
        if not device.enabled:
            continue
        try:
            rows = driver.read()
        except Exception:
            log.exception("Unexpected error reading %s", device.dkey)
            health[device.dkey] = False
            continue
        for channel, value, unit in rows:
            out.append(
                {
                    "device": device.dkey,
                    "channel": channel,
                    "value": value,
                    "unit": unit,
                }
            )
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
