"""Read-only Modbus devices described by a register map instead of code (ROADMAP R4).

A new meter model is one file, ``maps/<name>.yaml``, and one recorded read
(``tools/capture_registers.py``). In the site registry::

    - { dkey: meter_kitchen, type: modbus_map, map: <name>, ip: …, unit_id: 3 }

A map (``maps/eem_ma371.yaml`` is the example)::

    blocks:                     # what is read, in this order
      instant: { fc: holding, addr: 0x8000, count: 24 }      # fc: holding (3) | input (4)
    channels:                   # what is published, in this order
      - key: p                  # channel name
        block: instant
        offset: 22              # in registers, from the start of the block
        type: f32_lo_hi         # see TYPES
        scale: 0.1              # optional: value = register x scale
        unit: W                 # power in W, energy in Wh
        kind: power             # channels.py, KINDS
        sign: import            # optional, see SIGNS
        label: Puissance active totale
    roles:                      # optional: role -> [power channel, factor] (roles.py)
      pv: [p, -1]
      "*": [p, 1]

Numbers over two registers: ``hi_lo`` has the high word first (the usual order),
``lo_hi`` the low word first.
"""

from __future__ import annotations

import logging
import math
import struct
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from smartcampus_ems import modbus
from smartcampus_ems.channels import CHARGE, DISCHARGE, IMPORT, KINDS, SUPPLY, Channel
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading, register

log = logging.getLogger(__name__)

MAPS = Path(__file__).resolve().parents[1] / "maps"
SIGNS = {"import": IMPORT, "charge": CHARGE, "discharge": DISCHARGE, "supply": SUPPLY}
FUNCTIONS = ("holding", "input")


def _type(fmt: str, words: int, low_first: bool = False) -> tuple[int, Callable[[Sequence[int]], float]]:
    def decode(regs: Sequence[int]) -> float:
        raw = struct.pack(f">{words}H", *(reversed(regs) if low_first else regs))
        return struct.unpack(">" + fmt, raw)[0]

    return words, decode


# name -> (number of registers, decoder)
TYPES = {
    "u16": _type("H", 1), "s16": _type("h", 1),
    "u32_hi_lo": _type("I", 2), "u32_lo_hi": _type("I", 2, low_first=True),
    "s32_hi_lo": _type("i", 2), "s32_lo_hi": _type("i", 2, low_first=True),
    "f32_hi_lo": _type("f", 2), "f32_lo_hi": _type("f", 2, low_first=True),
}


@dataclass(frozen=True)
class Block:
    fc: str
    addr: int
    count: int


@dataclass(frozen=True)
class Field:
    """Where a channel is, and how to decode it."""

    block: str
    offset: int
    type: str
    scale: float = 1

    def value(self, regs: Sequence[int] | None) -> float | None:
        words, decode = TYPES[self.type]
        part = (regs or ())[self.offset:self.offset + words]
        if len(part) < words:
            return None                         # block not read, or cut short
        value = decode(part)
        if not math.isfinite(value):
            return None                         # "not measured", on some meters
        return value if self.scale == 1 else value * self.scale


@dataclass(frozen=True)
class RegisterMap:
    blocks: dict[str, Block]
    fields: dict[str, Field]
    channels: dict[str, Channel]
    roles: dict[str, tuple[str, int]]


def load_map(name: str) -> RegisterMap:
    """Read and check ``maps/<name>.yaml``; a mistake is a ValueError that names it."""
    path = MAPS / f"{name}.yaml"
    if not name or path.parent != MAPS or not path.is_file():
        known = ", ".join(sorted(p.stem for p in MAPS.glob("*.yaml")))
        raise ValueError(f"no register map {name!r} (known: {known})")
    try:
        return _parse(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (KeyError, TypeError, AttributeError, ValueError, yaml.YAMLError) as exc:
        why = f"{exc} is missing" if isinstance(exc, KeyError) else exc
        raise ValueError(f"register map {name}: {why}") from exc


def _parse(raw: dict[str, Any]) -> RegisterMap:
    blocks = {str(key): Block(**block) for key, block in raw["blocks"].items()}
    for key, block in blocks.items():
        if block.fc not in FUNCTIONS:
            raise ValueError(f"block {key}: fc must be one of {', '.join(FUNCTIONS)}")
        if not (0 <= block.addr <= 0xFFFF and 1 <= block.count <= 125):
            raise ValueError(f"block {key}: address 0 to 65535, 1 to 125 registers")
    fields: dict[str, Field] = {}
    channels: dict[str, Channel] = {}
    for row in raw["channels"]:
        row = dict(row)
        key = str(row.pop("key"))
        if key in channels:
            raise ValueError(f"channel {key} is given twice")
        sign = row.pop("sign", None)
        channels[key] = Channel(row.pop("unit"), row.pop("label"), row.pop("kind"), SIGNS[sign] if sign else "")
        field = fields[key] = Field(**row)
        if channels[key].kind not in KINDS:
            raise ValueError(f"channel {key}: unknown kind {channels[key].kind!r}")
        if field.type not in TYPES:
            raise ValueError(f"channel {key}: unknown type {field.type!r} (known: {', '.join(TYPES)})")
        if field.block not in blocks:
            raise ValueError(f"channel {key}: unknown block {field.block!r}")
        if not 0 <= field.offset <= blocks[field.block].count - TYPES[field.type][0]:
            raise ValueError(f"channel {key} is outside its block")
    roles = {str(role): (str(channel), int(factor)) for role, (channel, factor) in (raw.get("roles") or {}).items()}
    for role, (channel, factor) in roles.items():
        if channel not in channels or channels[channel].kind != "power" or factor not in (1, -1):
            raise ValueError(f"role {role}: must be [a power channel, 1 or -1]")
    return RegisterMap(blocks, fields, channels, roles)


@register("modbus_map")
class ModbusMapDriver(Driver):
    """Telemetry only."""

    MAP: RegisterMap | None = None              # set by a type that is one map

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self._map = self.MAP or load_map(device.map or "")
        self.CHANNELS, self.ROLE_CHANNELS = self._map.channels, self._map.roles

    def _read_block(self, block: Block) -> tuple[int, ...] | None:
        read = self.bus.read_holding if block.fc == "holding" else self.bus.read_input
        try:
            return read(self.device.unit_id, block.addr, block.count, timeout=self.device.timeout_s)
        except modbus.ModbusError as exc:
            log.warning("%s: read @0x%x failed: %s", self.device.dkey, block.addr, exc)
            return None

    def read(self) -> list[Reading]:
        regs = {key: self._read_block(block) for key, block in self._map.blocks.items()}
        wanted = self.device.channels
        return [(key, field.value(regs[field.block]), self.CHANNELS[key].unit)
                for key, field in self._map.fields.items()
                if wanted in ("all", None) or key in wanted]


@register("eem_ma371")
class EemMa371Driver(ModbusMapDriver):
    """The type name the sites use; the same as ``type: modbus_map, map: eem_ma371``."""

    MAP = load_map("eem_ma371")
    CHANNELS, ROLE_CHANNELS = MAP.channels, MAP.roles
