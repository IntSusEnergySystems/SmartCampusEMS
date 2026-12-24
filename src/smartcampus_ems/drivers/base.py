"""Device driver interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, TypeVar

from smartcampus_ems.buses import modbus_bus
from smartcampus_ems.channels import Channel
from smartcampus_ems.config import DeviceConfig

Reading = tuple[str, float | int | None, str]

# Device type (``type:`` in devices.<site>.yaml) -> driver class. Filled by
# @register when the driver modules are imported (see drivers/__init__.py).
DRIVER_TYPES: dict[str, type[Driver]] = {}

_D = TypeVar("_D", bound="type[Driver]")


def register(type_name: str) -> Callable[[_D], _D]:
    """Class decorator: make a driver available as ``type: <type_name>``."""

    def add(cls: _D) -> _D:
        if type_name in DRIVER_TYPES:
            raise ValueError(
                f"device type {type_name!r} is already registered "
                f"by {DRIVER_TYPES[type_name].__name__}"
            )
        DRIVER_TYPES[type_name] = cls
        return cls

    return add


class Driver(ABC):
    """Read telemetry and optionally execute control actions for one device."""

    # Every channel read() may return: key -> unit, label, kind, sign.
    CHANNELS: dict[str, Channel] = {}
    # Role (roles.py) -> the power channel that carries it, and the factor that
    # brings it to the common sign convention. "*" = any other role.
    ROLE_CHANNELS: dict[str, tuple[str, int]] = {}
    # True for a device with an output that a guard relay watches (heartbeat.py).
    beats = False

    def __init__(self, device: DeviceConfig) -> None:
        self.device = device
        # The collector may replace it by one shared with other drivers
        # (buses.join_bus): always go through self.bus, never keep the address.
        self.bus = self.make_bus(device)

    @staticmethod
    def make_bus(device: DeviceConfig) -> Any:
        """The bus this device is reached by. Default: Modbus TCP."""
        return modbus_bus(device)

    @abstractmethod
    def read(self) -> list[Reading]:
        """Return list of (channel, value, unit). Use None for invalid reads."""

    def channels(self) -> dict[str, Channel]:
        """The declarations of this device; override when they depend on its
        configuration."""
        return self.CHANNELS

    def supports(self, command: str) -> bool:
        return command in self.control_commands()

    def control_commands(self) -> set[str]:
        return set()

    def mode_map(self) -> dict[str, tuple[str, str | None]]:
        """Generic override modes → ``(command, param_key)``.

        Exposed to operators via the override file. ``param_key`` is the name of
        the numeric parameter, or ``None`` for a value-less command. Keys are
        generic (e.g. ``charge``) so one template word controls any device that
        supports it. Default: empty (read-only device).

        For devices with several *independent* subsystems (SMA battery vs PV
        curtailment, Sigen ESS vs DC charger) this is the flat union of all
        controls — prefer ``controls()`` which namespaces the same modes per
        subsystem.
        """
        return {}

    def controls(self) -> dict[str, dict[str, Any]]:
        """Named controllable subsystems → ``{control_id: spec}`` where spec is
        ``{"label": str, "kind": str, "modes": {mode: (command, param_key)}}``.

        ``kind`` (default ``"power"``) is what the control sets, and fixes its
        mode words and the name of its value (strategy/model.py):

        * ``power``: the driver's own words, ``power_w`` or ``percent``, whole numbers;
        * ``switch``: ``on`` and ``off``, no value;
        * ``temperature``: ``temperature``, with ``temperature_c``, decimal;
        * ``mode``: the driver's own words, no value.

        One device may bundle several independent subsystems (the SMA hybrid
        inverter has a battery *and* a PV limit; the SigenStor has an ESS *and*
        a DC EV charger) — each gets its own control id and its own override
        entry, so both can be driven simultaneously (or, for hardware-exclusive
        subsystems, the EMS enforces one at a time, see ``exclusive_controls()``).

        Default: the whole ``mode_map()`` wrapped as one anonymous control
        (``""``) — single-subsystem devices (Ambibox, read-only meters) need
        nothing extra, and the flat override file format keeps working for them.
        """
        mm = self.mode_map()
        if not mm:
            return {}
        return {"": {"modes": mm}}

    def exclusive_controls(self) -> bool:
        """True when only ONE of this device's controls may be active at a time.

        The SMA inverter multiplexes battery setpoints and the PV manual limit
        through the same operating-mode register (WMod 40210 = 1078 manual % /
        1079 external), so its ``battery`` and ``pv`` controls cannot coexist:
        applying one releases the other (override manager enforces it).
        """
        return False

    def release_always(self, control: str) -> bool:
        """True when an explicit release of ``control`` must reach the hardware
        even though this process holds nothing on it.

        A release normally restores only what a hold of this process applied.
        Some settings outlive the process that wrote them — a Sigen DC charger
        keeps its 41002/41004 power limits across a Pi restart, and they can
        be written from outside the EMS — so the operator's release has to
        write the resting state anyway (README §9.22). Opt-in per control:
        restoring an idle SMA battery would clobber an active PV limit.
        """
        return False

    def execute(self, command: str, params: dict[str, Any]) -> str:
        """Apply a command to the device. Check the bounds of the value here: the pages check
        those of the site file, but an order from the override file passes no page."""
        raise NotImplementedError(f"{self.device.dkey} does not support command {command!r}")

    def beat(self) -> None:
        """Toggle the heartbeat output. Raises when the device did not take it."""
        raise NotImplementedError(f"{self.device.dkey} has no heartbeat")

    def hold_refresh_s(self) -> float | None:
        """Per-device setpoint rewrite interval (seconds), or None for the global default.

        Ambibox ``target_power`` times out in ~8 s — that driver returns 2.0.
        """
        return getattr(self.device, "setpoint_refresh_s", None)

    def reachable(self) -> bool | None:
        """Last-poll connectivity, or ``None`` if the driver does not track it.

        The collector treats ``None`` as: reachable iff at least one channel
        value was non-null. Drivers that can fail closed (empty list of Nones)
        should set this explicitly — see ``SolarEdgeDriver``.
        """
        return getattr(self, "_reachable", None)
