"""SolarEdge SE66.6K (Synergy) — SunSpec monitoring over Modbus TCP.

Read-only by default. One ``DeviceConfig`` per inverter; on B52 all three unit
IDs are reached through the leader Ethernet port (``10.0.0.41:1502``). A
missing follower (tripped / AC-off) times out on its unit ID — this driver
returns nulls and ``reachable() is False`` so the site PV sum and alerts keep
working.

Register map: ``docs/B52_solaredge_modbus.md``. Do **not** write setpoints
(Eniris owns PV control on B52 via RS485) unless the device registry
deliberately enables the optional ``pv`` power-limit control below.

Optional ``pv`` control (per-device opt-in via ``options.limit_register``):
SolarEdge *advanced power control* — active power limit as a percentage of
nominal AC power, holding register **62810** (uint16, 0..100 %, 0xFFFF =
not set; SolarEdge Power Control application note). Writing it generally
requires *External Control / Power Control* to be enabled once in the
inverter commissioning UI (SetApp), and it conflicts with any other master
(RS485/Eniris). The register address is configurable so the control stays
dormant unless a site explicitly opts in.
"""

from __future__ import annotations

import logging
import struct
from typing import Any

from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems import modbus

log = logging.getLogger(__name__)
# SunSpec common + inverter model in one FC3: 40000 … 40107 (I_Status).
_SUNS = 0x53756E53
_BASE = 40000
_COUNT = 108  # 40000..40107 inclusive
_TIMEOUT_S = 3.0
# The two SE66K followers have no Ethernet of their own: they answer through the
# leader's RS485 bus and drop ~9 % of requests. Measured on site 2026-10-05, the
# drops are isolated (never two in a row in 90 samples) and binary: a follower
# that answers does so in ~0.2 s, one that does not never answers, not even
# given 15 s. So retry — a longer timeout buys nothing and only slows the cycle.
_ATTEMPTS = 3


def _s16(x: int) -> int:
    return x - 0x10000 if x >= 0x8000 else x


def _scaled(raw: int, sf: int, *, signed: bool) -> float | None:
    """SunSpec integer + scale factor. 0x8000 / 0xFFFF = not implemented."""
    value = _s16(raw) if signed else raw
    exp = _s16(sf)
    if signed and raw == 0x8000:
        return None
    if not signed and raw == 0xFFFF:
        return None
    if exp == -32768:
        return None
    return value * (10 ** exp)


def _u32(hi: int, lo: int) -> int:
    return (hi << 16) | lo


@register("solaredge")
class SolarEdgeDriver(Driver):
    """SunSpec FC3 on port 1502 (not 502)."""

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self._ip = device.ip
        self._port = device.port
        self._uid = device.unit_id
        self._timeout = device.timeout_s if device.timeout_s is not None else _TIMEOUT_S
        self._reachable = False
        self._limit_register = (device.options or {}).get("limit_register")
        if self._limit_register is not None:
            self._limit_register = int(self._limit_register)

    def reachable(self) -> bool:
        return self._reachable

    def update_endpoint(self, ip: str) -> bool:
        if ip and ip != self._ip:
            self._ip = ip
            self.device.ip = ip
            return True
        return False

    def _nulls(self) -> list[Reading]:
        out: list[Reading] = []
        self._add(out, "ac_power", None, "W")
        self._add(out, "dc_power", None, "W")
        self._add(out, "lifetime_wh", None, "Wh")
        self._add(out, "status", None, "code")
        return out

    def _add(self, out: list[Reading], channel: str, value: float | int | None, unit: str) -> None:
        if self._channel_enabled(channel):
            out.append((channel, value, unit))

    def _channel_enabled(self, channel: str) -> bool:
        ch = self.device.channels
        if ch == "all" or ch is None:
            return True
        return channel in ch

    def read(self) -> list[Reading]:
        self._reachable = False
        regs = None
        last_exc: Exception | None = None
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                regs = modbus.read_holding(
                    self._ip,
                    self._uid,
                    _BASE,
                    _COUNT,
                    port=self._port,
                    timeout=self._timeout,
                )
                break
            except modbus.ModbusError as exc:
                last_exc = exc
        if regs is None:
            log.warning("%s: SunSpec read %s:%s uid=%s failed after %d attempts: %s",
                        self.device.dkey, self._ip, self._port, self._uid,
                        _ATTEMPTS, last_exc)
            return self._nulls()

        if len(regs) < 108:
            log.warning("%s: short SunSpec payload (%d regs)", self.device.dkey, len(regs))
            return self._nulls()

        marker = _u32(regs[0], regs[1])
        if marker != _SUNS:
            got = struct.pack(">HH", regs[0], regs[1])
            log.warning("%s: expected SunS marker, got %r", self.device.dkey, got)
            return self._nulls()

        self._reachable = True
        # SunSpec 103: I_AC_Power / I_DC_Power are uint16 + SF. int16 would wrap
        # above 32.767 kW (SE66.6K nameplate). 0xFFFF = not implemented.
        ac = _scaled(regs[83], regs[84], signed=False)
        dc = _scaled(regs[100], regs[101], signed=False)
        energy_raw = _u32(regs[93], regs[94])
        energy_sf = _s16(regs[95]) if regs[95] != 0xFFFF else 0
        energy = energy_raw * (10 ** energy_sf) if energy_sf != -32768 else None
        status = regs[107]
        if status == 0xFFFF:
            status_v: int | None = None
        else:
            status_v = int(status)

        out: list[Reading] = []
        self._add(out, "ac_power", ac, "W")
        self._add(out, "dc_power", dc, "W")
        self._add(out, "lifetime_wh", energy, "Wh")
        self._add(out, "status", status_v, "code")
        return out

    # ---- optional PV power-limit control (opt-in, see module docstring) ----

    def control_commands(self) -> set[str]:
        if self._limit_register is None:
            return set()
        return {"pv_limit", "restore"}

    def mode_map(self) -> dict[str, tuple[str, str | None]]:
        if self._limit_register is None:
            return {}
        return {"limit": ("pv_limit", "percent")}

    def controls(self) -> dict[str, dict[str, Any]]:
        if self._limit_register is None:
            return {}
        return {
            "pv": {
                "label": "Limite PV (% nominal)",
                "modes": {"limit": ("pv_limit", "percent")},
            },
        }

    def execute(self, command: str, params: dict[str, Any]) -> str:
        if self._limit_register is None:
            raise NotImplementedError(
                f"{self.device.dkey}: PV limit control not enabled "
                "(set options.limit_register in the device registry)"
            )
        if command == "pv_limit":
            percent = int(params.get("percent") or 0)
            if not 0 <= percent <= 100:
                raise ValueError("percent must be 0..100")
            modbus.write_single(
                self._ip, self._uid, self._limit_register, percent,
                port=self._port, timeout=self._timeout,
            )
            return (
                f"PV active-power limit {percent} % of nominal "
                f"(holding reg {self._limit_register})"
            )
        if command == "restore":
            # Release the curtailment: 100 % = no limit.
            modbus.write_single(
                self._ip, self._uid, self._limit_register, 100,
                port=self._port, timeout=self._timeout,
            )
            return f"PV limit restored to 100 % (holding reg {self._limit_register})"
        return super().execute(command, params)
