"""Data model shared by the strategy runtime, the API and the arbiter.

Kept dependency-free (no driver / no collector import) so it can be unit
tested and reasoned about on its own.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

# Who is allowed to drive a control (see strategy/pilot.py).
PILOT_MANUAL = "manual"
PILOT_AUTO = "auto"

# Where an applied setpoint came from (published in the setpoint mirror).
SOURCE_MANUAL = "manual"
SOURCE_SCRIPT = "script"


# What a control sets. The driver says it (``"kind"`` in its controls()), and the
# ``control:`` block of the site registry repeats it for the web pages.
KIND_POWER = "power"                # W or %, a whole number; the default
KIND_SWITCH = "switch"              # modes "on" and "off", no value
KIND_TEMPERATURE = "temperature"    # mode "temperature", a decimal value in °C
KIND_MODE = "mode"                  # one of the driver's modes, no value


def setpoint_value(kind: str, raw: Any) -> int | float:
    """A setpoint as the drivers get it. ValueError, TypeError or OverflowError
    when it is not a number."""
    if kind != KIND_TEMPERATURE:
        return int(raw)
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"not a number: {raw!r}")
    return round(value, 2)


def mode_word(raw: Any) -> str:
    """The mode word of a YAML value, "" for none. YAML reads a bare ``on`` or
    ``off`` as a boolean."""
    if isinstance(raw, bool):
        return "on" if raw else "off"
    return "" if raw is None else str(raw).strip().lower()


class StrategyError(Exception):
    """Raised by the script-facing API on an operator mistake (unknown device,
    unsupported mode…). Caught by the runtime and reported as a script error —
    it never crashes the EMS."""


@dataclass(frozen=True)
class ControlInfo:
    """Everything the strategy needs to know about ONE controllable subsystem.

    Built once at startup by merging the device YAML ``control:`` block (slider
    bounds, measured channel, SoC channel — the same data the web UI uses) with
    the driver's ``controls()`` map (the mode words the hardware actually
    supports). A control missing from either side is not exposed to the script.
    """

    device: str
    control: str                       # "" for single-control devices
    label: str = ""
    kind: str = KIND_POWER
    unit: str = "W"
    min: float = 0.0                   # slider bounds, signed (min < 0 → bidirectional)
    max: float = 0.0
    # Kind "power" only, down to zero_hold:
    charge_mode: str = ""              # mode word for value >= 0
    discharge_mode: str = ""           # mode word for value < 0 ("" → one-way)
    zero_hold: bool = False            # `zero: hold` — 0 is a 0 W setpoint, not a release
    measure_channel: str = ""
    measure_scale: float = 1.0
    soc_channel: str = ""
    soc_min: float = 0.0
    soc_max: float = 100.0
    # Value-less modes (wake, charger_on…) declared in the YAML `actions:` list.
    actions: tuple[str, ...] = ()
    # driver.controls()[cid]["modes"] — {mode: (command, param_key)}
    modes: dict[str, tuple[str, str | None]] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str]:
        return (self.device, self.control)

    @property
    def bidirectional(self) -> bool:
        return self.min < 0 and bool(self.discharge_mode)

    def describe(self) -> str:
        cid = f"/{self.control}" if self.control else ""
        return f"{self.device}{cid}"


@dataclass
class Request:
    """One setpoint the strategy asks for, in the *generic* override vocabulary
    (mode word + value), i.e. exactly what the web interface would send.

    The arbiter turns it into the driver-level ``(command, params)`` pair using
    the control's ``modes`` map, so a script never touches Modbus.
    """

    device: str
    control: str
    mode: str
    value: int | float | None = None
    target_soc: int | None = None
    note: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.device, self.control)

    def resolve(self, info: ControlInfo) -> tuple[str, dict[str, Any]]:
        """→ ``(driver command, params)``; raises StrategyError if unsupported."""
        mapping = info.modes.get(self.mode)
        if mapping is None:
            raise StrategyError(
                f"{info.describe()}: mode {self.mode!r} not supported "
                f"(known: {sorted(info.modes)})"
            )
        command, param_key = mapping
        if param_key is None:
            return command, {}
        if self.value is None:
            raise StrategyError(f"{info.describe()}: mode {self.mode!r} needs a value")
        return command, {param_key: setpoint_value(info.kind, self.value)}

    def summary(self) -> str:
        out = self.mode if self.value is None else f"{self.mode} {self.value}"
        if self.target_soc is not None:
            out += f" (SoC {self.target_soc} %)"
        return out
