"""What each device is for the site: grid meter, PV, battery… (ROADMAP R3b).

In the site registry, all optional:

    - dkey: meter_main
      role: grid
    - dkey: inverter
      role: [pv, battery]        # a device with several parts
    - dkey: meter_kitchen
      role: circuit
      parent: meter_main         # measured behind that meter

An aggregate takes ``role:`` too (a site whose grid is the sum of two meters).
Which channel carries a role is the driver's business (``ROLE_CHANNELS``), so
the site file names no channel. A power with a role follows one convention
everywhere: grid + import, pv + production, everything else + consumption
(a battery or a car that charges).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from smartcampus_ems.config import AggregateConfig, AppConfig, DeviceConfig
    from smartcampus_ems.drivers.base import Driver

log = logging.getLogger(__name__)

ROLES = ("grid", "pv", "battery", "ev", "house", "heatpump", "circuit", "signal")


def parse_roles(raw: Any, where: str) -> tuple[str, ...]:
    """``role: pv`` or ``role: [pv, battery]``. An unknown word is an error: a
    typo would silently drop the device from the pages."""
    roles = tuple(str(r) for r in (raw if isinstance(raw, list) else [raw] if raw else []))
    for role in roles:
        if role not in ROLES:
            raise ValueError(f"{where}: unknown role {role!r} (known: {', '.join(ROLES)})")
    if len(set(roles)) != len(roles):
        raise ValueError(f"{where}: a role is given twice")
    return roles


def check_roles(devices: Iterable[DeviceConfig], aggregates: Iterable[AggregateConfig]) -> None:
    """The rules that involve several entries."""
    by_key = {d.dkey: d for d in devices}
    grids = [d.dkey for d in by_key.values() if d.enabled and "grid" in d.roles]
    grids += [f"{a.target_device}.{a.target_channel}" for a in aggregates if a.role == "grid"]
    if len(grids) > 1:
        raise ValueError(f"a site has one grid, not {len(grids)}: {', '.join(grids)}"
                         " (add up several meters in an aggregate and give it the role)")
    for device in by_key.values():
        seen, at = [device.dkey], device
        while at.parent:
            if at.parent not in by_key:
                raise ValueError(f"{at.dkey}: parent {at.parent!r} does not exist")
            if at.parent in seen:
                raise ValueError(f"parents in a circle: {' -> '.join([*seen, at.parent])}")
            at = by_key[at.parent]
            if not at.roles:
                raise ValueError(f"{at.dkey} is the parent of {seen[-1]} but has no role")
            seen.append(at.dkey)


def role_table(config: AppConfig, drivers: dict[str, Driver]) -> list[dict[str, Any]]:
    """One row per role held: ``role``, ``device``, ``channel``, ``sign``
    (multiply the channel by it to follow the convention), ``label``, ``parent``."""
    out = []
    for device in config.devices:
        driver = drivers.get(device.dkey)
        for role in device.roles if driver else ():
            served = driver.ROLE_CHANNELS.get(role) or driver.ROLE_CHANNELS.get("*")
            if served is None:
                log.warning("%s: a %s cannot hold the role %r", device.dkey, device.type, role)
                continue
            channel, sign = served
            out.append({"role": role, "device": device.dkey, "channel": channel, "sign": sign,
                        "label": device.label or device.dkey, "parent": device.parent})
    out += [{"role": a.role, "device": a.target_device, "channel": a.target_channel, "sign": 1,
             "label": a.label or a.target_channel, "parent": None}
            for a in config.aggregates if a.role]
    return out
