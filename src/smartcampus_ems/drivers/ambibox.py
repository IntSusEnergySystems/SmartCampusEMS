"""Ambibox ambiCHARGE bidirectional DC wallbox — telemetry and Modbus setpoints."""

from __future__ import annotations

import logging
import math
import struct
import time
from typing import Any

from smartcampus_ems.channels import DISCHARGE, Channel
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems import modbus

log = logging.getLogger(__name__)

# Connector N: input @ 4000+(N-1)*200 (FC 4), holding @ 3000+(N-1)*100 (FC 3/16).
_INPUT_LEN = 104
_HOLD_LEN = 4
_DEFAULT_REFRESH_S = 2.0
# Aux/idle AC during a ChargeLoop dip is ~−185 W; skip those for the 60 s sample.
_DIP_AC_W = 250
_DIP_TARGET_W = 1000

_IDLE_STATES = {0, 1, 7, 8}  # Setup, Auth, Paused, Stopped → send wake_up
# Wake-up back-off. A held order re-runs every 2 s; on a paused session each
# run used to send wake_up, i.e. a wake every 2 s until the next poll saw the
# session running again. Under a 1 kW hold on 2026-12-03 the car paused every
# 2–5 min, was woken at once each time, and the wallbox went to Error after
# 26 min (docs/V2G_charging.md §6, docs/tests/2026-12-03_extreme_prices.md).
# Now: at most one wake per minute and three per 15 min for the same command;
# a new command or a release starts afresh.
_WAKE_MIN_GAP_S = 60.0
_WAKE_MAX = 3
_WAKE_WINDOW_S = 900.0


@register("ambibox")
class AmbiboxDriver(Driver):
    """Ambibox ambiCHARGE 11 kW Home BiDi DC — docs/B49_ambibox.md."""

    CHANNELS = {
        "ac_power": Channel("W", "Puissance AC", "power", DISCHARGE),
        "current_l1": Channel("A", "Courant L1", "current"),
        "current_l2": Channel("A", "Courant L2", "current"),
        "current_l3": Channel("A", "Courant L3", "current"),
        "voltage_l1": Channel("V", "Tension L1", "voltage"),
        "voltage_l2": Channel("V", "Tension L2", "voltage"),
        "voltage_l3": Channel("V", "Tension L3", "voltage"),
        "frequency": Channel("Hz", "Fréquence réseau", "frequency"),
        "energy_import_wh": Channel("Wh", "Énergie importée (vie)", "energy"),
        "energy_export_wh": Channel("Wh", "Énergie exportée V2G (vie)", "energy"),
        "dc_voltage": Channel("V", "Tension DC véhicule", "voltage"),
        "dc_current": Channel("A", "Courant DC", "current", DISCHARGE),
        "vehicle_soc": Channel("%", "SoC véhicule", "soc"),
        "session_state": Channel("code", "État session EVSE", "state"),
        "ev_connected": Channel("", "Véhicule connecté", "state"),
        "session_energy_wh": Channel("Wh", "Énergie session (import)", "energy"),
        "replug_required": Channel("", "Rebranchement requis", "state"),
        "target_power": Channel("W", "Consigne target_power", "other", DISCHARGE),
        # Session capability window. These are the only way to tell a *BPT*
        # (bidirectional) session from a *direct charge* one: in a direct-charge
        # session the EV publishes no limits (both ev_max_* read 0) and
        # max_discharge_w is 0 — target_power is then stored but never obeyed.
        # See docs/V2G_charging.md.
        "max_charge_w": Channel("W", "Charge max autorisée (session)", "other"),
        "max_discharge_w": Channel("W", "Décharge max autorisée (session)", "other"),
        "ev_max_charge_w": Channel("W", "Limite charge annoncée par le véhicule", "other"),
        "ev_max_discharge_w": Channel("W", "Limite décharge annoncée par le véhicule", "other"),
    }
    ROLE_CHANNELS = {"ev": ("ac_power", -1)}

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self._uid = device.unit_id
        connector = max(1, int(device.connector or 1))
        self._input_base = 4000 + (connector - 1) * 200
        self._hold_base = 3000 + (connector - 1) * 100
        self._order = "cdab"
        self._last_ac: float | None = None
        self._session_state: int | None = None
        self._direct_warned = False
        self._wakes: list[float] = []
        self._wake_command: str | None = None
        self._wake_held_back = False

    def hold_refresh_s(self) -> float | None:
        if self.device.setpoint_refresh_s is not None:
            return float(self.device.setpoint_refresh_s)
        return _DEFAULT_REFRESH_S

    def _channel_enabled(self, channel: str) -> bool:
        ch = self.device.channels
        if ch == "all" or ch is None:
            return True
        return channel in ch

    def _finite(self, value: float) -> float | None:
        if not math.isfinite(value):
            return None
        return value

    def _f32(self, regs: tuple[int, ...], off: int) -> float | None:
        try:
            return self._finite(modbus.f32_word_order(regs, off, self._order))
        except (struct.error, ValueError):
            return None

    def _i32(self, regs: tuple[int, ...], off: int) -> int | None:
        try:
            return modbus.i32_word_order(regs, off, self._order)
        except (struct.error, ValueError):
            return None

    def _u32(self, regs: tuple[int, ...], off: int) -> int | None:
        try:
            return modbus.u32_word_order(regs, off, self._order)
        except (struct.error, ValueError):
            return None

    def _read_input(self) -> tuple[int, ...] | None:
        try:
            return self.bus.read_input(
                self._uid, self._input_base, _INPUT_LEN
            )
        except modbus.ModbusError as exc:
            log.warning("%s: input @%s failed: %s", self.device.dkey, self._input_base, exc)
            return None

    def _read_hold(self) -> tuple[int, ...] | None:
        try:
            return self.bus.read_holding(
                self._uid, self._hold_base, _HOLD_LEN
            )
        except modbus.ModbusError as exc:
            log.warning("%s: holding @%s failed: %s", self.device.dkey, self._hold_base, exc)
            return None

    def _detect_order(self, regs: tuple[int, ...]) -> None:
        detected = modbus.detect_ambibox_word_order(regs, default=self._order)
        if detected != self._order:
            log.info("%s: Modbus word order %s → %s", self.device.dkey, self._order, detected)
            self._order = detected

    def _write_i32(self, addr: int, value: int) -> None:
        words = modbus.pack_i32_word_order(int(value), self._order)
        self.bus.write_multiple(self._uid, addr, words)

    def _write_u32(self, addr: int, value: int) -> None:
        hi, lo = struct.unpack(">HH", struct.pack(">I", int(value) & 0xFFFFFFFF))
        words = (lo, hi) if self._order == "cdab" else (hi, lo)
        self.bus.write_multiple(self._uid, addr, words)

    def _session_is_idle(self) -> bool:
        if self._session_state is not None:
            return self._session_state in _IDLE_STATES
        try:
            regs = self.bus.read_input(
                self._uid, self._input_base + 82, 2
            )
            st = modbus.u32_word_order(regs, 0, self._order)
            return st in _IDLE_STATES
        except (modbus.ModbusError, ValueError):
            return True

    def _maybe_wake(self, command: str) -> None:
        """Wake an idle session for a held order — with the back-off above."""
        if command != self._wake_command:
            self._wake_command = command
            self._wakes.clear()
            self._wake_held_back = False
        if not self._session_is_idle():
            return
        now = time.monotonic()
        self._wakes = [t for t in self._wakes if now - t < _WAKE_WINDOW_S]
        if self._wakes and now - self._wakes[-1] < _WAKE_MIN_GAP_S:
            return
        if len(self._wakes) >= _WAKE_MAX:
            if not self._wake_held_back:
                self._wake_held_back = True
                log.warning(
                    "%s: session idle again after %d wake-ups in %d min — not waking it "
                    "before %.0f min (rapid cycling ends in Error, docs/V2G_charging.md §6); "
                    "the order may be below what the car holds (3 kW holds, 1 kW did not)",
                    self.device.dkey, len(self._wakes), _WAKE_WINDOW_S // 60,
                    (_WAKE_WINDOW_S - (now - self._wakes[0])) / 60.0,
                )
            return
        self._wake_held_back = False
        self._write_u32(self._hold_base + 2, 1)
        self._wakes.append(now)

    def _forget_wakes(self) -> None:
        self._wake_command = None
        self._wakes.clear()
        self._wake_held_back = False

    def _filter_ac(self, ac: int | None, target: int | None, session: int | None) -> int | None:
        """Drop the rare ChargeLoop idle dip (~−185 W) from the 60 s sample."""
        if ac is None:
            return self._last_ac if self._last_ac is None else int(self._last_ac)
        if (
            session == 5
            and abs(ac) < _DIP_AC_W
            and target is not None
            and abs(target) >= _DIP_TARGET_W
            and self._last_ac is not None
        ):
            return int(self._last_ac)
        self._last_ac = float(ac)
        return ac

    def read(self) -> list[Reading]:
        readings: list[Reading] = []
        inp = self._read_input()
        hold = self._read_hold()
        if inp is not None:
            self._detect_order(inp)

        def add(channel: str, value: float | int | None, unit: str) -> None:
            if self._channel_enabled(channel):
                readings.append((channel, value, unit))

        if inp is None:
            for channel, spec in self.CHANNELS.items():
                add(channel, None, spec.unit)
            return readings

        target = self._i32(hold, 0) if hold is not None else None
        session = self._u32(inp, 82)
        self._session_state = session
        ac = self._filter_ac(self._i32(inp, 18), target, session)
        ev = self._u32(inp, 84)
        replug = self._u32(inp, 102)
        # With no EV attached the whole input block reads back as zeros — most
        # visibly during `Setup`, where vehicle_soc would otherwise be
        # published as a perfectly plausible "0 %". That bogus zero reaches the
        # override SoC stop condition and instantly clears a fresh discharge
        # order ("SoC cible 70 % atteint (0 %)"). Publish null instead: unknown
        # is not the same as empty.
        soc = self._f32(inp, 54) if ev else None

        values: dict[str, float | int | None] = {
            "ac_power": ac,
            "current_l1": self._f32(inp, 4),
            "current_l2": self._f32(inp, 6),
            "current_l3": self._f32(inp, 8),
            "voltage_l1": self._f32(inp, 12),
            "voltage_l2": self._f32(inp, 14),
            "voltage_l3": self._f32(inp, 16),
            "frequency": self._f32(inp, 22),
            "energy_import_wh": self._f32(inp, 26),
            "energy_export_wh": self._f32(inp, 28),
            "dc_voltage": self._f32(inp, 30),
            "dc_current": self._f32(inp, 32),
            "vehicle_soc": soc,
            "session_state": session,
            "ev_connected": None if ev is None else (1 if ev else 0),
            "session_energy_wh": self._f32(inp, 98),
            "replug_required": None if replug is None else (1 if replug else 0),
            "target_power": target,
            "max_charge_w": self._i32(inp, 64),
            "max_discharge_w": self._i32(inp, 68),
            "ev_max_charge_w": self._i32(inp, 92),
            "ev_max_discharge_w": self._i32(inp, 94),
        }
        self._note_direct_session(session, ev, target, values)
        for channel, spec in self.CHANNELS.items():
            add(channel, values[channel], spec.unit)
        return readings

    def _note_direct_session(
        self, session: int | None, ev: int | None, target: int | None,
        values: dict[str, float | int | None],
    ) -> None:
        """Say once per session when a held setpoint meets a *direct-charge*
        session: the wallbox stores target_power and ignores it, so the log
        otherwise shows « Override applied » while the car keeps charging at
        its own rate (2026-11-26: +7 000 W held, −10,4 kW measured for 20 min).
        Only a settled ChargeLoop is a verdict — Setup / CableChk read the
        same zeros. docs/V2G_charging.md."""
        if session != 5:
            self._direct_warned = False
            return
        direct = bool(ev) and all(
            values[ch] == 0 for ch in ("ev_max_charge_w", "ev_max_discharge_w", "max_discharge_w")
        )
        if direct and target and not self._direct_warned:
            self._direct_warned = True
            log.warning(
                "%s: direct-charge session — target_power %+d W is stored but IGNORED "
                "(the EV announced no bidirectional limits — is the car's charging mode "
                "bidirectional?); set it in the car, then unplug and replug (docs/V2G_charging.md §8)",
                self.device.dkey, target,
            )

    def control_commands(self) -> set[str]:
        return {"charge", "discharge", "wake_up", "restore"}

    def mode_map(self) -> dict[str, tuple[str, str | None]]:
        return {
            "charge": ("charge", "power_w"),
            "discharge": ("discharge", "power_w"),
            "wake": ("wake_up", None),
        }

    def execute(self, command: str, params: dict[str, Any]) -> str:
        if command == "charge":
            watts = -abs(int(params.get("power_w", 0)))
            self._write_i32(self._hold_base, watts)
            self._maybe_wake("charge")
            return f"target_power={watts} W (charge; rewrite every {self.hold_refresh_s()}s)"
        if command == "discharge":
            watts = abs(int(params.get("power_w", 0)))
            self._write_i32(self._hold_base, watts)
            self._maybe_wake("discharge")
            return f"target_power={watts} W (discharge; rewrite every {self.hold_refresh_s()}s)"
        if command == "wake_up":            # explicit operator order: no back-off
            self._write_u32(self._hold_base + 2, 1)
            return "wake_up=1"
        if command == "restore":
            self._forget_wakes()
            self._write_i32(self._hold_base, 0)
            return "target_power=0 W (released)"
        return super().execute(command, params)
