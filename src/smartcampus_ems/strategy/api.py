"""The object a site strategy script talks to — ``ems``.

Everything a script can do goes through this module. It is deliberately small
and **side-effect free**: the script never opens a socket, never writes a file
and never touches Modbus. It reads a *snapshot* of the last telemetry poll and
*records intentions*; the collector applies them afterwards, through the very
same path the web interface uses (mode word → driver command → held setpoint).

That property is what makes the whole feature safe:

* a script that hangs can be abandoned by the runtime (its recorded intentions
  are simply discarded) without leaving a half-written Modbus transaction;
* a script that crashes cannot corrupt the override file;
* the script is trivially unit-testable — build a context, run ``step``, look
  at ``context.requests``.

--------------------------------------------------------------------------
Quick reference (the same table is reproduced in the sample script header)
--------------------------------------------------------------------------

Measurements — device and channel names are exactly the ones in
``EMS/config/devices.<site>.yaml`` and on the monitoring pages::

    ems.read("inverter", "battery_soc")       # → float | None
    ems.read("meter", "p_total", default=0)   # → float
    ems.age("inverter", "ac_power")           # → seconds since that reading
    ems.devices                               # → ("inverter", "meter", …)
    ems.channels("inverter")                  # → ("ac_power", "battery_soc", …)

Controls — one per controllable subsystem, named after the device dkey and the
control id of the same YAML file (``inverter`` / ``battery``)::

    bat = ems.control("inverter", "battery")
    bat.auto            # True when the operator handed this control to the script
    bat.measured        # last measured power, slider convention (+ = charge)
    bat.soc             # last SoC of that control, in %
    bat.charge(2000, target_soc=90)     # W
    bat.discharge(1500)                 # W
    bat.power(-1500)                    # signed: >0 charge, <0 discharge, 0 release
    bat.release()                       # hand the control back to the base logic
    ems.control("inverter", "pv").limit(60)         # curtailment, %
    ems.control("charger").action("wake")            # value-less action
    ems.control("pump").on(); ems.control("pump").off()
    ems.control("room").set_temperature(20.5)        # °C, decimals kept
    ems.control("boiler").set_mode("eco")

Prices (day-ahead, €/MWh — see signals/dayahead.py)::

    ems.prices.available, ems.prices.now, ems.prices.at(when)
    ems.prices.today, ems.prices.rank(), ems.prices.cheapest(4)
    ems.prices.stats   # {"min", "max", "mean", "count"}

Housekeeping::

    ems.now             # datetime, site-local, naive
    ems.log("…")        # journal + web script console
    ems.state           # dict kept across cycles AND across script edits
    ems.interval        # current EMS cycle length, in seconds
    ems.set_interval(5) # ask for a faster/slower cycle (this cycle only)

--------------------------------------------------------------------------
Semantics that matter
--------------------------------------------------------------------------

1. **Declarative.** Each cycle the script states the complete desired state.
   A control in ``auto`` for which nothing is requested is *released*.
2. **Manual wins.** Requesting something on a control the operator left in
   manual mode is a no-op plus a warning (``ems.conflicts`` afterwards).
3. **Clamped.** Values are clamped to the slider bounds of the device YAML,
   with a warning; a mode the driver does not expose raises
   :class:`StrategyError`, which the runtime reports as a script error.
4. **Last call wins.** Two calls on the same control in one cycle: the last
   one is the request.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from typing import Any, Iterable, Mapping, Sequence

from smartcampus_ems.strategy.model import KIND_TEMPERATURE, ControlInfo, Request, StrategyError

log = logging.getLogger(__name__)

_MAX_LOG_PER_CYCLE = 50


class PricesView:
    """Read-only view over the day-ahead price series (see signals/dayahead.py).

    Slots are ``(start_local_datetime, price €/MWh)`` sorted by time, typically
    hourly (quarter-hourly on markets that publish it). Everything degrades
    gracefully when no data is available: ``available`` is False, ``now`` is
    ``None`` and the helpers return empty results — a strategy must always
    handle that case (the fetch can fail, the Pi may be offline).
    """

    def __init__(
        self,
        slots: Sequence[tuple[datetime, float]] = (),
        *,
        updated_at: datetime | None = None,
        resolution_min: int = 60,
        now: datetime | None = None,
        source: str = "",
        error: str = "",
    ) -> None:
        self._slots = list(slots)
        self._updated_at = updated_at
        self._resolution = max(1, int(resolution_min))
        self._now = now or datetime.now()
        self._source = source
        self._error = error

    # ----------------------------------------------------------- properties

    @property
    def available(self) -> bool:
        return bool(self._slots)

    @property
    def source(self) -> str:
        return self._source

    @property
    def error(self) -> str:
        """Last fetch error, empty when the last refresh succeeded."""
        return self._error

    @property
    def updated_at(self) -> datetime | None:
        return self._updated_at

    @property
    def resolution_min(self) -> int:
        return self._resolution

    @property
    def series(self) -> list[tuple[datetime, float]]:
        """Every known slot, oldest first."""
        return list(self._slots)

    @property
    def now(self) -> float | None:
        """Price of the slot containing the current instant."""
        return self.at(self._now)

    @property
    def next(self) -> float | None:
        """Price of the following slot (``None`` past the end of the series)."""
        return self.at(self._now + timedelta(minutes=self._resolution))

    @property
    def today(self) -> list[tuple[datetime, float]]:
        day = self._now.date()
        return [(t, p) for t, p in self._slots if t.date() == day]

    @property
    def stats(self) -> dict[str, float]:
        """min / max / mean / count over the whole loaded horizon."""
        values = [p for _, p in self._slots]
        if not values:
            return {"min": 0.0, "max": 0.0, "mean": 0.0, "count": 0}
        return {
            "min": min(values),
            "max": max(values),
            "mean": sum(values) / len(values),
            "count": float(len(values)),
        }

    # -------------------------------------------------------------- lookups

    def at(self, when: datetime | None = None) -> float | None:
        """Price of the slot containing ``when`` (default: now)."""
        when = when or self._now
        best: float | None = None
        span = timedelta(minutes=self._resolution)
        for start, price in self._slots:
            if start <= when < start + span:
                best = price
        return best

    def window(self, hours: float = 24.0, *, start: datetime | None = None) -> list[tuple[datetime, float]]:
        """Slots covering ``start`` (default now) → ``start + hours``.

        The slot *containing* ``start`` is included even though it began in the
        past — otherwise "am I in one of the cheapest hours?" could never be
        true, and :meth:`rank` would compare the current price against a window
        that excludes it.
        """
        begin = start or self._now
        end = begin + timedelta(hours=hours)
        span = timedelta(minutes=self._resolution)
        return [(t, p) for t, p in self._slots if t + span > begin and t < end]

    def rank(self, when: datetime | None = None, *, hours: float = 24.0) -> int | None:
        """0-based rank of a slot among the next ``hours`` (0 = cheapest).

        ``ems.prices.rank() == 0`` means "right now is the cheapest hour of the
        coming day" — the usual way to write a price-driven charge window.
        """
        when = when or self._now
        target = self.at(when)
        if target is None:
            return None
        window = self.window(hours, start=self._now)
        if not window:
            return None
        cheaper = sum(1 for _, p in window if p < target)
        return cheaper

    def cheapest(self, count: int = 1, *, hours: float = 24.0) -> list[datetime]:
        """Start times of the ``count`` cheapest slots of the coming window."""
        window = sorted(self.window(hours), key=lambda item: item[1])
        return [t for t, _ in window[: max(0, int(count))]]

    def most_expensive(self, count: int = 1, *, hours: float = 24.0) -> list[datetime]:
        window = sorted(self.window(hours), key=lambda item: -item[1])
        return [t for t, _ in window[: max(0, int(count))]]

    def is_cheap(self, *, quantile: float = 0.25, hours: float = 24.0) -> bool:
        """True when the current price sits in the cheapest ``quantile`` of the
        coming window (0.25 = cheapest quarter). False when no data."""
        price = self.now
        window = [p for _, p in self.window(hours, start=self._now)]
        if price is None or not window:
            return False
        window.sort()
        idx = min(len(window) - 1, max(0, int(len(window) * quantile)))
        return price <= window[idx]

    def is_expensive(self, *, quantile: float = 0.25, hours: float = 24.0) -> bool:
        price = self.now
        window = [p for _, p in self.window(hours, start=self._now)]
        if price is None or not window:
            return False
        window.sort(reverse=True)
        idx = min(len(window) - 1, max(0, int(len(window) * quantile)))
        return price >= window[idx]


class ControlHandle:
    """One controllable subsystem, as seen by the script.

    Obtained with ``ems.control(device, control)``. Reading its properties is
    always safe; calling a setpoint method records a request for this cycle
    (the last call wins) — it does not talk to the hardware.
    """

    def __init__(self, ctx: "StrategyContext", info: ControlInfo) -> None:
        self._ctx = ctx
        self._info = info

    # ------------------------------------------------------------ read-only

    @property
    def device(self) -> str:
        return self._info.device

    @property
    def id(self) -> str:
        return self._info.control

    @property
    def label(self) -> str:
        return self._info.label or self._info.describe()

    @property
    def kind(self) -> str:
        """``"power"``, ``"switch"``, ``"temperature"`` or ``"mode"``."""
        return self._info.kind

    @property
    def unit(self) -> str:
        return self._info.unit

    @property
    def min(self) -> float:
        return self._info.min

    @property
    def max(self) -> float:
        return self._info.max

    @property
    def modes(self) -> tuple[str, ...]:
        """Mode words this control accepts (``charge``, ``limit``, ``wake``…)."""
        return tuple(sorted(self._info.modes))

    @property
    def pilot(self) -> str:
        """``"manual"`` or ``"auto"`` — who currently drives this control."""
        return self._ctx.pilot_of(self._info.key)

    @property
    def auto(self) -> bool:
        """True when the operator handed this control to the strategy.

        Requests on a control where this is False are dropped with a warning,
        so a well-behaved script can simply skip it::

            if bat.auto:
                bat.charge(2000)
        """
        return self.pilot == "auto"

    @property
    def measured(self) -> float | None:
        """Last measured power for this control, in the slider convention
        (positive = charge / import into the device)."""
        if not self._info.measure_channel:
            return None
        value = self._ctx.read(self._info.device, self._info.measure_channel)
        if value is None:
            return None
        return value * self._info.measure_scale

    @property
    def soc(self) -> float | None:
        """Last state of charge watched by this control (%), or None."""
        if not self._info.soc_channel:
            return None
        return self._ctx.read(self._info.device, self._info.soc_channel)

    @property
    def applied(self) -> dict[str, Any] | None:
        """Setpoint currently applied on this control (whatever its source),
        as ``{"command", "params", "source"}`` — or None when released."""
        return self._ctx.applied_of(self._info.key)

    @property
    def requested(self) -> Request | None:
        """What this script asked for so far in the current cycle."""
        return self._ctx.requests.get(self._info.key)

    # ------------------------------------------------------------- setpoints

    def charge(self, value: float, *, target_soc: int | None = None, note: str = "") -> "ControlHandle":
        """Charge / absorb ``value`` (in this control's unit, ≥ 0).

        ``target_soc`` is a stop condition: the request is dropped as soon as
        the control's SoC reaches it (the same semantics as the web UI's SoC
        ceiling).
        """
        mode = self._info.charge_mode or "charge"
        return self._request(mode, value, 0.0, abs(self._info.max), target_soc, note)

    def discharge(self, value: float, *, target_soc: int | None = None, note: str = "") -> "ControlHandle":
        """Discharge / export ``value`` (positive number, ≥ 0)."""
        mode = self._info.discharge_mode
        if not mode:
            raise StrategyError(
                f"{self._info.describe()}: this control is one-way "
                f"(no discharge mode); use charge()/limit()"
            )
        return self._request(mode, value, 0.0, abs(self._info.min), target_soc, note)

    def limit(self, percent: float, *, note: str = "") -> "ControlHandle":
        """Curtail to ``percent`` (%) — for limit-style controls (SMA ``pv``)."""
        if "limit" not in self._info.modes:
            raise StrategyError(f"{self._info.describe()}: no 'limit' mode")
        return self._request("limit", percent, 0.0, 100.0, None, note)

    def power(self, signed_value: float, *, target_soc: int | None = None, note: str = "") -> "ControlHandle":
        """Signed setpoint: ``> 0`` charge, ``< 0`` discharge, ``0`` release —
        or 0 W on a control declared ``zero: hold`` (Sigen DC chargers).

        Mirrors the web slider exactly, which makes a strategy easy to compare
        with what an operator would have done by hand.
        """
        value = float(signed_value)
        if value == 0:
            if self._info.zero_hold:
                return self.charge(0, note=note)
            return self.release()
        if value > 0:
            return self.charge(value, target_soc=target_soc, note=note)
        return self.discharge(-value, target_soc=target_soc, note=note)

    def action(self, mode: str, *, note: str = "") -> "ControlHandle":
        """Value-less action (``wake``, ``charger_on``, ``remote_ems``…)."""
        mode = str(mode).strip().lower()
        if mode not in self._info.modes:
            raise StrategyError(
                f"{self._info.describe()}: unknown action {mode!r} "
                f"(known: {sorted(self._info.modes)})"
            )
        self._ctx.record(Request(self._info.device, self._info.control, mode, None, None, note))
        return self

    def on(self, *, note: str = "") -> "ControlHandle":
        """Switch on (kind ``switch``)."""
        return self.action("on", note=note)

    def off(self, *, note: str = "") -> "ControlHandle":
        """Switch off: a setpoint like another. ``release()`` lets go instead."""
        return self.action("off", note=note)

    def set_mode(self, mode: str, *, note: str = "") -> "ControlHandle":
        """Choose one of :attr:`modes` (kind ``mode``)."""
        return self.action(mode, note=note)

    def set_temperature(self, value: float, *, note: str = "") -> "ControlHandle":
        """Setpoint in °C, clamped to the bounds of the site registry."""
        return self._request("temperature", value, self._info.min, self._info.max, None, note)

    def release(self) -> "ControlHandle":
        """Explicitly ask for no setpoint (identical to requesting nothing)."""
        self._ctx.drop(self._info.key)
        return self

    # ---------------------------------------------------------------- internal

    def _request(
        self,
        mode: str,
        value: float,
        low: float,
        high: float,
        target_soc: int | None,
        note: str,
    ) -> "ControlHandle":
        if mode not in self._info.modes:
            raise StrategyError(
                f"{self._info.describe()}: mode {mode!r} not supported by the "
                f"driver (known: {sorted(self._info.modes)})"
            )
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            raise StrategyError(f"{self._info.describe()}: {mode} needs a number, got {value!r}")
        if math.isnan(numeric):         # the clamping below would make it the maximum
            raise StrategyError(f"{self._info.describe()}: {mode} needs a number, got {value!r}")
        clamped = max(low, min(high, numeric))
        decimal = self._info.kind == KIND_TEMPERATURE
        shown = ".1f" if decimal else ".0f"
        if abs(clamped - numeric) > 1e-6:
            self._ctx.log(
                f"{self._info.describe()}: {mode} {numeric:{shown}} {self._info.unit} "
                f"hors bornes → {clamped:{shown}} {self._info.unit}",
                level="warning",
            )
        soc = None
        if target_soc is not None:
            soc = int(max(self._info.soc_min, min(self._info.soc_max, float(target_soc))))
        self._ctx.record(
            Request(self._info.device, self._info.control, mode,
                    clamped if decimal else int(round(clamped)), soc, note)
        )
        return self


class StrategyContext:
    """The ``ems`` object handed to ``step()`` — one instance per cycle."""

    def __init__(
        self,
        *,
        site: str,
        now: datetime,
        readings: Mapping[str, Mapping[str, Any]],
        controls: Mapping[tuple[str, str], ControlInfo],
        pilot: Mapping[tuple[str, str], str],
        applied: Mapping[tuple[str, str], dict[str, Any]] | None = None,
        prices: PricesView | None = None,
        state: dict[str, Any] | None = None,
        interval: float = 60.0,
        interval_bounds: tuple[float, float] = (2.0, 900.0),
        reading_ts: Mapping[str, Mapping[str, float]] | None = None,
        known: Mapping[str, Any] | None = None,
        unknown_sink: set[tuple[str, str]] | None = None,
        logger: Any = None,
    ) -> None:
        self.site = site
        self.now = now
        self._readings = readings
        self._controls = dict(controls)
        self._pilot = dict(pilot)
        self._applied = dict(applied or {})
        self.prices = prices or PricesView(now=now)
        self.state = state if state is not None else {}
        self._interval = float(interval)
        self._interval_request: float | None = None
        self._bounds = interval_bounds
        self._reading_ts = reading_ts or {}
        # Every channel each device has ever published (null included), and a
        # set — owned by the collector, so it survives cycles — of the
        # (device, channel) pairs already reported as unknown. Together they
        # turn a typo in a channel name into ONE visible warning instead of a
        # value that is silently None forever. See read().
        self._known = known or {}
        self._unknown = unknown_sink if unknown_sink is not None else set()
        self._logger = logger
        self.requests: dict[tuple[str, str], Request] = {}
        self.logs: list[tuple[str, str]] = []
        self._handles: dict[tuple[str, str], ControlHandle] = {}

    # -------------------------------------------------------- measurements

    @property
    def devices(self) -> tuple[str, ...]:
        """Every device that reported at least one channel this cycle."""
        return tuple(sorted(self._readings))

    def channels(self, device: str) -> tuple[str, ...]:
        return tuple(sorted(self._readings.get(device, {})))

    def read(self, device: str, channel: str, default: Any = None) -> Any:
        """Last value of ``device.channel``; ``default`` when absent or null.

        Names are exactly those of the device YAML and the monitoring pages —
        e.g. ``ems.read("inverter", "battery_soc")``.

        A name the EMS has never seen is reported once, in the journal and in
        the web console: ``ems.read("meter", "p_total")`` on a meter that
        publishes ``p`` would otherwise just be ``None`` forever, and a
        strategy silently doing nothing is the worst failure mode there is.
        """
        value = self._readings.get(device, {}).get(channel)
        if value is None:
            self._warn_unknown(device, channel)
        return default if value is None else value

    def _warn_unknown(self, device: str, channel: str) -> None:
        known = self._known.get(device)
        if known is None or channel in known:
            return              # unknown device, or a real but currently-null channel
        key = (device, channel)
        if key in self._unknown:
            return              # already reported
        self._unknown.add(key)
        near = ", ".join(sorted(known)[:8]) or "(aucun)"
        self.log(
            f"{device} ne publie pas de canal {channel!r} — connus : {near}…",
            level="warning",
        )

    def age(self, device: str, channel: str) -> float | None:
        """Seconds since ``device.channel`` was last read (None if never)."""
        stamp = self._reading_ts.get(device, {}).get(channel)
        if stamp is None:
            return None
        return max(0.0, float(stamp))

    def has(self, device: str, channel: str) -> bool:
        return self._readings.get(device, {}).get(channel) is not None

    # ------------------------------------------------------------- controls

    @property
    def controls(self) -> tuple[tuple[str, str], ...]:
        """Every ``(device, control)`` pair the script may drive."""
        return tuple(sorted(self._controls))

    def control(self, device: str, control: str = "") -> ControlHandle:
        """Handle on one controllable subsystem.

        ``control`` may be omitted for single-control devices (Ambibox); on a
        multi-control device it is the id from the YAML (``battery``, ``pv``,
        ``ess``, ``ev``).
        """
        key = (str(device), str(control))
        if key not in self._controls and not control:
            # Convenience: a single-control device may be addressed by dkey only.
            matches = [k for k in self._controls if k[0] == device]
            if len(matches) == 1:
                key = matches[0]
        info = self._controls.get(key)
        if info is None:
            known = ", ".join(f"{d}/{c}" if c else d for d, c in sorted(self._controls))
            raise StrategyError(f"unknown control {device!r}/{control!r} (known: {known})")
        handle = self._handles.get(key)
        if handle is None:
            handle = ControlHandle(self, info)
            self._handles[key] = handle
        return handle

    def auto_controls(self) -> tuple[ControlHandle, ...]:
        """Only the controls the operator handed to the strategy."""
        return tuple(self.control(d, c) for (d, c) in self.controls if self.pilot_of((d, c)) == "auto")

    def pilot_of(self, key: tuple[str, str]) -> str:
        return self._pilot.get(key, "manual")

    def applied_of(self, key: tuple[str, str]) -> dict[str, Any] | None:
        return self._applied.get(key)

    def record(self, request: Request) -> None:
        self.requests[request.key] = request

    def drop(self, key: tuple[str, str]) -> None:
        self.requests.pop(key, None)

    # ------------------------------------------------------------ utilities

    def log(self, message: str, level: str = "info") -> None:
        """Write to the EMS journal *and* the web script console (last lines)."""
        text = str(message)[:500]
        if len(self.logs) < _MAX_LOG_PER_CYCLE:
            self.logs.append((str(level or "info").lower(), text))
        elif len(self.logs) == _MAX_LOG_PER_CYCLE:
            self.logs.append(("warning", f"… plus de {_MAX_LOG_PER_CYCLE} lignes — tronqué"))
        if self._logger is not None:
            getattr(self._logger, "info" if level == "info" else "warning", self._logger.info)(
                "[strategy] %s", text
            )

    @property
    def interval(self) -> float:
        """Cycle length currently used by the EMS, in seconds."""
        return self._interval_request if self._interval_request is not None else self._interval

    def set_interval(self, seconds: float) -> float:
        """Ask for a different cycle length **for the next cycle**.

        Clamped to ``strategy.min_interval_s`` … ``strategy.max_interval_s``
        (config.yaml). Like every other request this is *declarative*: a cycle
        where ``set_interval`` is not called falls back to the configured base
        interval, so a fast mode has to be re-asserted while it is needed and
        ends by itself when the condition disappears.
        """
        low, high = self._bounds
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            raise StrategyError(f"set_interval needs a number, got {seconds!r}")
        clamped = max(low, min(high, value))
        if abs(clamped - value) > 1e-6:
            self.log(f"set_interval({value:g}) hors bornes → {clamped:g} s", level="warning")
        self._interval_request = clamped
        return clamped

    @property
    def interval_request(self) -> float | None:
        return self._interval_request

    # Convenience shorthands used by scripts
    def any_auto(self) -> bool:
        return any(mode == "auto" for mode in self._pilot.values())

    def summary(self) -> str:
        parts: Iterable[str] = (
            f"{d}/{c}={r.summary()}" if c else f"{d}={r.summary()}"
            for (d, c), r in sorted(self.requests.items())
        )
        return ", ".join(parts) or "aucune consigne"
