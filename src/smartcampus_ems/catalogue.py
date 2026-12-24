"""The catalogue of a site: its devices, what each is for the site, and what
their channels mean (ROADMAP R3c).

Published once, retained, on ``smartcampus/<site>/catalogue``; the bridge
stores it in ``ems_devices`` and ``ems_channels``. A new device then needs its
entry in the site registry and nothing in the database.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import asdict, replace
from typing import Any, Protocol

from smartcampus_ems.channels import Channel, undeclared
from smartcampus_ems.config import AppConfig, DeviceConfig
from smartcampus_ems.drivers.base import Driver
from smartcampus_ems.roles import role_table

FORMAT = 1


class Signal(Protocol):
    """An external variable published as the channels of a virtual device."""

    enabled: bool
    publish_device: str

    def channels(self) -> dict[str, Channel]: ...


def _published(device: DeviceConfig, driver: Driver) -> dict[str, Channel]:
    """The declarations of a device, less those its ``channels:`` list leaves out."""
    wanted = device.channels
    return {key: spec for key, spec in driver.channels().items()
            if not isinstance(wanted, list) or key in wanted}


def _entry(kind: str, label: str = "", ip: str = "", parent: str | None = None) -> dict[str, Any]:
    """Empty values are null: the bridge then keeps what the database has."""
    return {"type": kind, "label": label or None, "parent": parent,
            "ip": ip if ip and ip != "0.0.0.0" else None, "roles": [], "channels": {}}


def build_catalogue(
    config: AppConfig, drivers: dict[str, Driver], signals: Iterable[Signal] = (),
) -> dict[str, Any]:
    devices: dict[str, dict[str, Any]] = {}
    for device in config.devices:
        if device.enabled and device.dkey in drivers:
            entry = _entry(device.type, device.label, device.ip, device.parent)
            entry["channels"] = _published(device, drivers[device.dkey])
            devices[device.dkey] = entry
    for agg in config.aggregates:
        channels = devices.setdefault(agg.target_device, _entry("ems_aggregate"))["channels"]
        # A driver that knows the channel describes it better (sign, full label).
        spec = channels.get(agg.target_channel) or replace(undeclared(agg.unit), label=agg.label)
        channels[agg.target_channel] = replace(spec, unit=agg.unit or spec.unit)
    for signal in signals:
        if signal.enabled and signal.publish_device:
            entry = _entry("signals", getattr(signal, "publish_label", ""))
            devices.setdefault(signal.publish_device, entry)["channels"] |= signal.channels()
    for held in role_table(config, drivers):
        devices[held["device"]]["roles"].append(
            {k: held[k] for k in ("role", "channel", "sign", "label")})
    for entry in devices.values():
        entry["channels"] = {key: {k: v or None for k, v in asdict(spec).items() if k != "unit"}
                             | {"unit": spec.unit} for key, spec in entry["channels"].items()}
    body = json.dumps(devices, sort_keys=True, ensure_ascii=False)
    return {"format": FORMAT, "site": config.site,
            "hash": hashlib.sha256(body.encode()).hexdigest(), "devices": devices}
