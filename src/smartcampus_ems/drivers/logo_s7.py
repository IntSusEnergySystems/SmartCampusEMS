"""Siemens LOGO! 8, read and driven over S7 (s7.py). Tested on a 0BA8 base whose
program leaves the outputs free.

    type: logo_s7
    port: 102
    options:
      rtd: [1, 2, 3]        # numbers of the analog inputs that sit on AM2 RTD modules
      sensors:              # what is known to be connected to them
        am1: {label: "Buffer tank", offset: 0.4}
      inputs:               # digital inputs worth recording
        i1: {label: "Presence, ground floor"}
      outputs: []           # relays the EMS may drive; empty = read-only device
      heartbeat: 7          # output toggled every minute for a guard relay (docs/heartbeat.md)

Rules:
  * Every RTD channel is published at each reading. Without a sensor, or out of
    range (cut wire, short circuit), it reads null.
  * A plausible temperature on a channel that is not declared is announced once
    in the journal: a newly wired sensor shows up by itself.
  * Only the relays listed in ``outputs``, and the heartbeat, are ever written. They are put at rest
    once, at the first successful contact after a start; the heartbeat waits for that.
"""

from __future__ import annotations

import logging
import re
import struct
from typing import Any

from smartcampus_ems.channels import Channel
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems.s7 import S7Client, S7Error

log = logging.getLogger(__name__)

# I/O image in the variable memory (Siemens, "0BA8 reserved VM addresses"): I1 is
# bit 0 of VB1024, AI1 is VW1032, Q1 is bit 0 of VB1064, AM1 is VW1118.
VB_I, VW_AI, VB_Q, VW_AM = 1024, 1032, 1064, 1118
TSAP_LOCAL, TSAP_LOGO = 0x0100, 0x0200
N_ANALOG = 8
COMM_ERRORS = (OSError, S7Error, struct.error, IndexError)


def _numbers(raw: Any, prefix: str, low: int, high: int, what: str) -> dict[int, dict[str, Any]]:
    """{'am1': {...}} -> {1: {...}}; a wrong name is a configuration error."""
    out: dict[int, dict[str, Any]] = {}
    for name, spec in (raw or {}).items():
        match = re.fullmatch(prefix + r"(\d+)", str(name))
        if not match or not low <= int(match.group(1)) <= high:
            raise ValueError(f"{what}: {name!r} is not {prefix}{low}..{prefix}{high}")
        out[int(match.group(1))] = dict(spec or {})
    return out


@register("logo_s7")
class LogoS7Driver(Driver):
    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        opts = device.options
        self._rtd = [int(n) for n in opts.get("rtd") or []]
        self._sensors = _numbers(opts.get("sensors"), "am", 1, N_ANALOG, f"{device.dkey} sensors")
        self._inputs = _numbers(opts.get("inputs"), "i", 1, 24, f"{device.dkey} inputs")
        self._outputs = [int(n) for n in opts.get("outputs") or []]
        unknown = set(self._sensors) - set(self._rtd)
        if unknown or any(not 1 <= n <= N_ANALOG for n in self._rtd):
            raise ValueError(f"{device.dkey}: sensors must be on RTD channels (rtd: {self._rtd})")
        if any(not 1 <= n <= 20 for n in self._outputs):
            raise ValueError(f"{device.dkey}: outputs must be 1..20")
        self._heartbeat = opts.get("heartbeat")
        self.beats = self._heartbeat is not None
        if self.beats and (type(self._heartbeat) is not int or not 1 <= self._heartbeat <= 20
                           or self._heartbeat in self._outputs):
            raise ValueError(f"{device.dkey}: heartbeat must be an output (1..20) that is not in `outputs`")
        self._rest_pending = bool(self._outputs)
        self._seen: set[int] = set()
        self._reachable = False

    def _connect(self) -> S7Client:
        return S7Client(self.device.ip, TSAP_LOCAL, TSAP_LOGO,
                        timeout=self.device.timeout_s or 3.0, port=self.device.port)

    def channels(self) -> dict[str, Channel]:
        """Labels of the device registry; a probe not declared yet has only its number."""
        out = {f"am{n}": Channel("°C", self._sensors.get(n, {}).get("label") or f"AM{n} (non déclarée)",
                                 "temperature") for n in self._rtd}
        out |= {f"i{n}": Channel("", spec.get("label") or f"Entrée I{n}", "state")
                for n, spec in self._inputs.items()}
        return out | {f"q{n}": Channel("", f"Relais Q{n}", "state") for n in self._outputs}

    # ------------------------------------------------------------- readings

    def read(self) -> list[Reading]:
        try:
            plc = self._connect()
            try:
                if self._rest_pending:
                    for n in self._outputs:
                        self._write_output(plc, n, 0)
                    self._rest_pending = False
                    log.info("%s: outputs %s put at rest", self.device.dkey, self._outputs)
                digital = plc.read(VB_I, 3)
                raw = struct.unpack(">8h", plc.read(VW_AI, 16))
                outputs = plc.read(VB_Q, 3)
                scaled = struct.unpack(">8h", plc.read(VW_AM, 16))
            finally:
                plc.close()
        except COMM_ERRORS as exc:
            log.warning("%s: S7 read failed: %s", self.device.dkey, exc)
            self._reachable = False
            return self._unreachable_rows()
        self._reachable = True
        rows: list[Reading] = []
        for n in self._rtd:
            value = self._temperature(raw[n - 1], scaled[n - 1])
            if value is not None and n in self._sensors:
                value = round(value + float(self._sensors[n].get("offset") or 0), 2)
            elif value is not None and n not in self._seen:
                self._seen.add(n)
                log.info("%s: undeclared sensor on am%d (%.1f °C): declare it in the "
                         "device registry", self.device.dkey, n, value)
            rows.append((f"am{n}", value, "°C"))
        rows += [(f"i{n}", _bit(digital, n), "") for n in self._inputs]
        rows += [(f"q{n}", _bit(outputs, n), "") for n in self._outputs]
        return rows

    @staticmethod
    def _temperature(raw: int, scaled: int) -> float | None:
        """AM in tenths of °C; None at either end of the AM2 RTD range (raw 0..1000)."""
        return scaled / 10 if 0 < raw < 1000 else None

    def _unreachable_rows(self) -> list[Reading]:
        return ([(f"am{n}", None, "°C") for n in self._rtd]
                + [(f"i{n}", None, "") for n in self._inputs]
                + [(f"q{n}", None, "") for n in self._outputs])

    # -------------------------------------------------------------- outputs

    def controls(self) -> dict[str, dict[str, Any]]:
        """One switch per relay: on (closed), off (open)."""
        return {f"q{n}": {"label": f"Relais Q{n}", "kind": "switch",
                          "modes": {"on": (f"q{n}_on", None), "off": (f"q{n}_off", None)}}
                for n in self._outputs}

    def control_commands(self) -> set[str]:
        if not self._outputs:
            return set()
        return {"restore"} | {f"q{n}_{m}" for n in self._outputs for m in ("on", "off")}

    def release_always(self, control: str) -> bool:
        return True  # a relay keeps its state when the EMS restarts

    def execute(self, command: str, params: dict[str, Any]) -> str:
        if command == "restore":
            command = f"{params.get('control') or ''}_off"
        match = re.fullmatch(r"q(\d+)_(on|off)", command)
        if not match or int(match.group(1)) not in self._outputs:
            raise ValueError(f"{self.device.dkey}: {command!r} is not allowed")
        n, wanted = int(match.group(1)), int(match.group(2) == "on")
        plc = self._connect()
        try:
            changed = self._write_output(plc, n, wanted)
        finally:
            plc.close()
        return f"Q{n}={wanted}" + ("" if changed else " (unchanged)")

    def beat(self) -> None:
        if self._rest_pending:
            raise S7Error("outputs not put at rest yet")
        plc = self._connect()
        try:
            n = self._heartbeat
            self._write_output(plc, n, 1 - _bit(plc.read(VB_Q, 3), n))
        finally:
            plc.close()

    @staticmethod
    def _write_output(plc: S7Client, n: int, wanted: int) -> bool:
        """Set one output bit, only if it differs; read back. True if written."""
        addr, mask = VB_Q + (n - 1) // 8, 1 << (n - 1) % 8
        byte = plc.read(addr, 1)[0]
        if bool(byte & mask) == bool(wanted):
            return False
        plc.write(addr, bytes([byte | mask if wanted else byte & ~mask & 0xFF]))
        if bool(plc.read(addr, 1)[0] & mask) != bool(wanted):
            raise S7Error(f"Q{n} did not take the value {wanted} (driven by the LOGO! program?)")
        return True


def _bit(raw: bytes, n: int) -> int:
    return raw[(n - 1) // 8] >> (n - 1) % 8 & 1
