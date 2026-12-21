"""Raw-socket Modbus TCP helpers (stdlib only).

Register decoding matches docs/B49_local_network.md and docs/EEM_MA371_modbus.md.
"""

from __future__ import annotations

import socket
import struct
from typing import Sequence


class ModbusError(Exception):
    """Modbus protocol or transport error."""


class ModbusExceptionResponse(ModbusError):
    """The device answered — with a Modbus exception (``code`` 2 = illegal
    data address). Unlike a transport error, the device is reachable: only
    this request was refused. Still a ModbusError for every existing caller."""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.code = code


def _read_registers(
    ip: str,
    unit_id: int,
    func: int,
    addr: int,
    count: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> tuple[int, ...]:
    pdu = struct.pack(">BBHH", unit_id, func, addr, count)
    mbap = struct.pack(">HHH", 1, 0, len(pdu))
    try:
        sock = socket.create_connection((ip, port), timeout)
    except OSError as exc:
        raise ModbusError(f"connect failed {ip}:{port}: {exc}") from exc
    # recv() timeouts (TimeoutError) and resets are OSError too — they must be
    # wrapped, else they escape the drivers' `except ModbusError` and the poll
    # cycle publishes NOTHING (not even nulls) for the device, so ems_latest
    # keeps showing stale values as if live (2026-08-24 incident).
    with sock:
        try:
            sock.sendall(mbap + pdu)
            response = sock.recv(4096)
        except OSError as exc:
            raise ModbusError(
                f"exchange failed {ip}:{port} uid={unit_id} @ {addr}: {exc}"
            ) from exc
    if len(response) < 9:
        raise ModbusError(f"short response from {ip}:{port} @ {addr}")
    if response[7] & 0x80:
        raise ModbusExceptionResponse(f"Modbus exception {response[8]} @ {addr}", response[8])
    byte_count = response[8]
    data = response[9 : 9 + byte_count]
    if len(data) != byte_count:
        raise ModbusError(f"incomplete payload from {ip}:{port} @ {addr}")
    return struct.unpack(">" + "H" * (len(data) // 2), data)


def read_holding(
    ip: str,
    unit_id: int,
    addr: int,
    count: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> tuple[int, ...]:
    """Read holding registers (function 3). Returns register values as unsigned 16-bit."""
    return _read_registers(ip, unit_id, 3, addr, count, port=port, timeout=timeout)


def read_input(
    ip: str,
    unit_id: int,
    addr: int,
    count: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> tuple[int, ...]:
    """Read input registers (standard Modbus function 4)."""
    return _read_registers(ip, unit_id, 4, addr, count, port=port, timeout=timeout)


def read_ro(
    ip: str,
    unit_id: int,
    addr: int,
    count: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> tuple[int, ...]:
    """Sigenergy read-only registers (their FC 0x03 — not standard holding)."""
    return _read_registers(ip, unit_id, 3, addr, count, port=port, timeout=timeout)


def read_rw(
    ip: str,
    unit_id: int,
    addr: int,
    count: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> tuple[int, ...]:
    """Sigenergy holding/RW registers (their FC 0x04)."""
    return _read_registers(ip, unit_id, 4, addr, count, port=port, timeout=timeout)


def write_single(
    ip: str,
    unit_id: int,
    addr: int,
    value: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> None:
    """Write a single holding register (function 6)."""
    pdu = struct.pack(">BBHH", unit_id, 6, addr, value & 0xFFFF)
    mbap = struct.pack(">HHH", 1, 0, len(pdu))
    try:
        with socket.create_connection((ip, port), timeout) as sock:
            sock.sendall(mbap + pdu)
            response = sock.recv(256)
    except OSError as exc:
        raise ModbusError(f"write failed {ip}:{port} uid={unit_id} @ {addr}: {exc}") from exc
    if len(response) < 9:
        raise ModbusError(f"short write response from {ip}:{port} @ {addr}")
    if response[7] & 0x80:
        raise ModbusError(f"Modbus write exception {response[8]} @ {addr}")


def write_multiple(
    ip: str,
    unit_id: int,
    addr: int,
    values: Sequence[int],
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> None:
    """Write multiple holding registers (function 16)."""
    count = len(values)
    byte_count = count * 2
    pdu = struct.pack(">BBHHB", unit_id, 16, addr, count, byte_count)
    pdu += struct.pack(">" + "H" * count, *values)
    mbap = struct.pack(">HHH", 1, 0, len(pdu))
    try:
        with socket.create_connection((ip, port), timeout) as sock:
            sock.sendall(mbap + pdu)
            response = sock.recv(256)
    except OSError as exc:
        raise ModbusError(f"write failed {ip}:{port} uid={unit_id} @ {addr}: {exc}") from exc
    if len(response) < 9:
        raise ModbusError(f"short write response from {ip}:{port} @ {addr}")
    if response[7] & 0x80:
        raise ModbusError(f"Modbus write exception {response[8]} @ {addr}")


def write_u32(
    ip: str,
    unit_id: int,
    addr: int,
    value: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> None:
    """Write a 32-bit SMA value (U32/S32 FIX0), big-endian: HIGH word first.

    -300 → (0xFFFF, 0xFED4). Until 2026-11-26 negatives went out low word
    first — (0xFED4, 0xFFFF), read by the inverter as −19 595 265 W — so
    every SMA charge setpoint ran at the battery's maximum whatever was asked
    and was taken for "direction-only control" (README §9.18, 9.24).
    Non-negative values are unchanged: (0, value) below 65 536.
    """
    write_multiple(ip, unit_id, addr, pack_s32_be(value), port=port, timeout=timeout)


def pack_s32_be(value: int) -> tuple[int, int]:
    """The two registers write_u32() sends for ``value`` (high word first)."""
    v = int(value) & 0xFFFFFFFF
    return (v >> 16) & 0xFFFF, v & 0xFFFF


def val32(regs: Sequence[int]) -> int:
    """Decode SMA FIX0 unsigned 32-bit (U32) from two consecutive registers."""
    if len(regs) < 2:
        raise ValueError("val32 requires at least 2 registers")
    if regs[0] == 65535 and regs[1] == 65535:
        return -1
    if regs[0] == 0:
        return regs[1]
    return (regs[1] << 16) | regs[0]


def s32_fix0(regs: Sequence[int]) -> int:
    """Decode SMA FIX0 signed 32-bit (S32) — used for power (GridMs.TotW, DcMs.Watt).

    Non-negative values that fit in 16 bits use (0, value). Negative values use
    lo=0xFFFF with a sign-extended int16 in the high register, or full 32-bit
    encoding for large magnitudes (see docs/B49_local_network.md).
    """
    if len(regs) < 2:
        raise ValueError("s32_fix0 requires at least 2 registers")
    lo, hi = regs[0], regs[1]
    if lo == 65535 and hi == 65535:
        return -1
    if lo == 0:
        return hi
    if lo == 65535:
        return hi - 65536 if hi >= 32768 else hi
    value = (hi << 16) | lo
    if value >= 0x80000000:
        value -= 0x100000000
    return value


def tag(regs: Sequence[int]) -> int:
    """Decode SMA TAGLIST enum from two consecutive registers."""
    if len(regs) < 2:
        raise ValueError("tag requires at least 2 registers")
    if regs[0] == 65535 and regs[1] == 65535:
        return -1
    return regs[1]


def f32_lo_hi(lo_reg: int, hi_reg: int) -> float:
    """Decode Phoenix EMpro Fl32: low word first, high word second."""
    return struct.unpack(">f", struct.pack(">HH", hi_reg, lo_reg))[0]


def sigen_s32(regs: Sequence[int]) -> int:
    """Decode Sigenergy S32: high word first, low word second."""
    if len(regs) < 2:
        raise ValueError("sigen_s32 requires at least 2 registers")
    value = (regs[0] << 16) | regs[1]
    if value >= 0x80000000:
        value -= 0x100000000
    return value


def sigen_u32(regs: Sequence[int]) -> int:
    if len(regs) < 2:
        raise ValueError("sigen_u32 requires at least 2 registers")
    return (regs[0] << 16) | regs[1]


def sigen_s16(reg: int) -> int:
    return reg - 0x10000 if reg >= 0x8000 else reg


def sigen_power_w(regs: Sequence[int], *, gain: int = 1000) -> float:
    """S32 power register (physical unit kW at ``gain``) → watts.

    Sigenergy: kW = raw / gain; W = kW × 1000 = raw × 1000 / gain.
    For the usual gain=1000, W equals ``raw`` (no extra scaling).
    """
    return sigen_s32(regs) / gain * 1000.0


def write_sigen_s32(
    ip: str,
    unit_id: int,
    addr: int,
    value: int,
    *,
    port: int = 502,
    timeout: float = 5.0,
) -> None:
    """Write Sigenergy S32 (high word, low word)."""
    if value < 0:
        combined = value & 0xFFFFFFFF
    else:
        combined = value
    hi = (combined >> 16) & 0xFFFF
    lo = combined & 0xFFFF
    write_multiple(ip, unit_id, addr, (hi, lo), port=port, timeout=timeout)


# --- Ambibox 32-bit word order (ABCD vs CDAB) ---
# Byte order inside a register is always big-endian. The pair order flipped on
# the B49 unit after an OCPP config change — see docs/B49_ambibox.md.


def _ambibox_pack32(regs: Sequence[int], offset: int, order: str) -> bytes:
    if offset + 1 >= len(regs):
        raise ValueError("ambibox 32-bit decode needs 2 registers")
    a, b = regs[offset], regs[offset + 1]
    if order == "cdab":
        return struct.pack(">HH", b, a)
    return struct.pack(">HH", a, b)


def f32_word_order(regs: Sequence[int], offset: int, order: str = "cdab") -> float:
    return struct.unpack(">f", _ambibox_pack32(regs, offset, order))[0]


def i32_word_order(regs: Sequence[int], offset: int, order: str = "cdab") -> int:
    return struct.unpack(">i", _ambibox_pack32(regs, offset, order))[0]


def u32_word_order(regs: Sequence[int], offset: int, order: str = "cdab") -> int:
    return struct.unpack(">I", _ambibox_pack32(regs, offset, order))[0]


def pack_i32_word_order(value: int, order: str = "cdab") -> tuple[int, int]:
    """Split a signed 32-bit value into two Modbus registers for FC 16."""
    hi, lo = struct.unpack(">HH", struct.pack(">i", int(value)))
    if order == "cdab":
        return (lo, hi)
    return (hi, lo)


def detect_ambibox_word_order(regs: Sequence[int], default: str = "cdab") -> str:
    """Pick ABCD vs CDAB from a connector input block (frequency ~50 Hz, L1 ~230 V)."""
    candidates: list[str] = []
    for order in ("abcd", "cdab"):
        try:
            freq = f32_word_order(regs, 22, order)
            v1 = f32_word_order(regs, 12, order)
        except (struct.error, ValueError):
            continue
        ok_f = 45.0 <= freq <= 65.0
        ok_v = 180.0 <= v1 <= 270.0
        if ok_f or ok_v:
            candidates.append(order)
    if default in candidates:
        return default
    if len(candidates) == 1:
        return candidates[0]
    return default
