"""Phoenix Contact EEM-MA371 driver — telemetry only."""

from __future__ import annotations

import logging

from smartcampus_ems.channels import IMPORT, Channel
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems import modbus

log = logging.getLogger(__name__)

TABLE_INST = 0x8000
TABLE_ENERGY = 0x8100


@register("eem_ma371")
class EemMa371Driver(Driver):
    """EEM-MA371 energy meter — docs/EEM_MA371_modbus.md."""

    CHANNELS = {
        "u1": Channel("V", "Tension phase L1", "voltage"),
        "u2": Channel("V", "Tension phase L2", "voltage"),
        "u3": Channel("V", "Tension phase L3", "voltage"),
        "f": Channel("Hz", "Fréquence", "frequency"),
        "i1": Channel("A", "Courant phase L1", "current"),
        "i2": Channel("A", "Courant phase L2", "current"),
        "i3": Channel("A", "Courant phase L3", "current"),
        "p": Channel("W", "Puissance active totale", "power", IMPORT),
        "import_wh": Channel("Wh", "Énergie importée", "energy"),
        "export_wh": Channel("Wh", "Énergie exportée", "energy"),
    }
    # A meter counts what goes through it: production is negative there.
    ROLE_CHANNELS = {"pv": ("p", -1), "*": ("p", 1)}

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self._uid = device.unit_id

    def _read_block(self, addr: int, count: int) -> tuple[int, ...] | None:
        try:
            return self.bus.read_holding(self._uid, addr, count)
        except modbus.ModbusError as exc:
            log.warning("%s: read @0x%x failed: %s", self.device.dkey, addr, exc)
            return None

    def _f32(self, regs: tuple[int, ...], off: int) -> float | None:
        if regs is None or off + 1 >= len(regs):
            return None
        return modbus.f32_lo_hi(regs[off], regs[off + 1])

    def read(self) -> list[Reading]:
        readings: list[Reading] = []
        inst = self._read_block(TABLE_INST, 24)
        energy = self._read_block(TABLE_ENERGY, 10)

        def add(channel: str, value: float | None, unit: str) -> None:
            if self._channel_enabled(channel):
                readings.append((channel, value, unit))

        add("u1", self._f32(inst, 6) if inst else None, "V")
        add("u2", self._f32(inst, 8) if inst else None, "V")
        add("u3", self._f32(inst, 10) if inst else None, "V")
        add("f", self._f32(inst, 12) if inst else None, "Hz")
        add("i1", self._f32(inst, 14) if inst else None, "A")
        add("i2", self._f32(inst, 16) if inst else None, "A")
        add("i3", self._f32(inst, 18) if inst else None, "A")
        add("p", self._f32(inst, 22) if inst else None, "W")
        add("import_wh", self._f32(energy, 0) if energy else None, "Wh")
        add("export_wh", self._f32(energy, 6) if energy else None, "Wh")

        return readings

    def _channel_enabled(self, channel: str) -> bool:
        ch = self.device.channels
        if ch == "all" or ch is None:
            return True
        return channel in ch
