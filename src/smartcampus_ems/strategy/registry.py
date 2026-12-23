"""Builds the control index the strategy sees.

Two sources of truth already exist and are *both* needed:

* ``EMS/config/devices.<site>.yaml`` — the ``control:`` blocks: human labels,
  slider bounds and units, which telemetry channel is the *measured* power,
  which one is the SoC. This is the same data the web control page renders,
  so a script and the web UI always agree on what "2000 W charge" means.
* the driver's ``controls()`` map — the mode words the hardware really accepts
  and how each maps to a driver command. This is the authority: a mode absent
  here is rejected, exactly like a web command would be.

A control declared in the YAML but unknown to the driver (or the reverse) is
skipped with a warning rather than half-exposed — a strategy should never be
able to address something that cannot be executed.
"""

from __future__ import annotations

import logging
from typing import Any, Iterable

from smartcampus_ems.config import DeviceConfig, control_items
from smartcampus_ems.strategy.model import KIND_POWER, KIND_TEMPERATURE, ControlInfo, mode_word

log = logging.getLogger(__name__)


def _num(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def build_control_index(
    devices: Iterable[DeviceConfig],
    controls_by_device: dict[str, dict[str, dict[str, Any]]],
) -> dict[tuple[str, str], ControlInfo]:
    """``{(dkey, control_id): ControlInfo}`` for every driveable subsystem.

    ``controls_by_device`` is ``{dkey: driver.controls()}``.
    """
    index: dict[tuple[str, str], ControlInfo] = {}
    for dev in devices:
        if not dev.enabled:
            continue
        driver_controls = controls_by_device.get(dev.dkey) or {}
        if not driver_controls:
            continue  # read-only device
        items = control_items(dev.control)
        declared = bool(items)
        if not items:
            # Driver can be controlled but the YAML declares no UI item: expose
            # it with the driver's modes only (no slider bounds, no measure).
            items = [{"id": cid} for cid in driver_controls]
        for item in items:
            cid = str(item.get("id") or "")
            spec = driver_controls.get(cid)
            if spec is None:
                if len(driver_controls) == 1 and not cid:
                    cid, spec = next(iter(driver_controls.items()))
                else:
                    log.warning(
                        "Strategy: %s declares control %r in YAML but the driver "
                        "does not expose it — skipped", dev.dkey, cid,
                    )
                    continue
            kind = str(spec.get("kind") or KIND_POWER)
            if declared and str(item.get("kind") or KIND_POWER) != kind:
                log.warning("Strategy: %s/%s is a control of kind %r for the driver, not %r — skipped",
                            dev.dkey, cid, kind, item.get("kind") or KIND_POWER)
                continue
            block = item.get("temperature" if kind == KIND_TEMPERATURE else "power")
            power = block if isinstance(block, dict) else {}
            if declared and kind == KIND_TEMPERATURE and not {"min", "max"} <= set(power):
                log.warning("Strategy: %s/%s has no temperature: {min, max} — skipped", dev.dkey, cid)
                continue
            measure = item.get("measure") if isinstance(item.get("measure"), dict) else {}
            soc = item.get("soc") if isinstance(item.get("soc"), dict) else {}
            actions = tuple(
                mode_word(a["mode"])
                for a in (item.get("actions") or [])
                if isinstance(a, dict) and a.get("mode") is not None
            )
            modes = dict(spec.get("modes") or {})
            index[(dev.dkey, cid)] = ControlInfo(
                device=dev.dkey,
                control=cid,
                label=str(item.get("label") or spec.get("label") or dev.label or dev.dkey),
                kind=kind,
                unit=(str(power.get("unit") or "W") if kind == KIND_POWER
                      else "°C" if kind == KIND_TEMPERATURE else ""),
                min=_num(power.get("min"), 0.0),
                max=_num(power.get("max"), 0.0),
                charge_mode=str(power.get("charge_mode") or ""),
                discharge_mode=str(power.get("discharge_mode") or ""),
                zero_hold=str(power.get("zero") or "").lower() == "hold",
                measure_channel=str(measure.get("channel") or ""),
                measure_scale=_num(measure.get("scale"), 1.0) or 1.0,
                soc_channel=str(soc.get("channel") or ""),
                soc_min=_num(soc.get("min"), 0.0),
                soc_max=_num(soc.get("max"), 100.0),
                actions=actions,
                modes=modes,
            )
    return index


def describe_index(index: dict[tuple[str, str], ControlInfo]) -> list[dict[str, Any]]:
    """Flat, JSON-friendly description — used by the web script editor's
    component palette and by ``sc.py strategy``."""
    out: list[dict[str, Any]] = []
    for (dkey, cid), info in sorted(index.items()):
        out.append(
            {
                "device": dkey,
                "control": cid,
                "label": info.label,
                "unit": info.unit,
                "min": info.min,
                "max": info.max,
                "modes": sorted(info.modes),
                "measure": info.measure_channel,
                "soc": info.soc_channel,
                "actions": list(info.actions),
            } | ({} if info.kind == KIND_POWER else {"kind": info.kind})
        )
    return out
