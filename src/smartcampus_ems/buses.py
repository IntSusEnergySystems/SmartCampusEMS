"""Buses: how the collector reaches the devices.

A bus is one line that carries one request at a time: a Modbus TCP device, or
a gateway with several devices behind it. It owns the address (and its change
after a DHCP move), the lock and the default timeout. Drivers know registers
only: they call ``self.bus.read_holding(unit, addr, count)``.

The collector reads the buses in parallel, and the devices of one bus one
after the other (``readings.collect_readings``).

Each request opens its own TCP connection, as before the buses existed.
"""

from __future__ import annotations

import threading
from typing import Any, Sequence

from smartcampus_ems import modbus
from smartcampus_ems.config import DeviceConfig


class Bus:
    """One request path. This base class has no address to follow: it serves
    the drivers that do their own HTTP requests, one bus per device type."""

    def __init__(self, device: DeviceConfig) -> None:
        self.devices = [device]

    def __str__(self) -> str:
        return self.devices[0].type

    def same_line(self, other: Bus) -> bool:
        """True when both must share one bus."""
        return type(self) is type(other) and self.devices[0].type == other.devices[0].type

    def add(self, device: DeviceConfig) -> None:
        self.devices.append(device)

    def update_endpoint(self, ip: str) -> bool:
        """Follow a device that got a new IP address. True if it changed."""
        return False


class ModbusTcpBus(Bus):
    """Modbus TCP at one address: one device, or a gateway that serves several
    unit ids."""

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self.host, self.port, self.mac = device.ip, device.port, (device.mac or "").lower()
        self._lock = threading.Lock()

    def __str__(self) -> str:
        return f"{self.host}:{self.port}"

    def _same_address(self, other: ModbusTcpBus) -> bool:
        if self.port != other.port:
            return False
        # The `ip:` of a device with a MAC is only a startup hint.
        if self.mac and other.mac:
            return self.mac == other.mac
        return self.host == other.host

    def same_line(self, other: Bus) -> bool:
        return type(self) is type(other) and self._same_address(other)

    def add(self, device: DeviceConfig) -> None:
        super().add(device)
        self.mac = self.mac or (device.mac or "").lower()
        device.ip = self.host

    def update_endpoint(self, ip: str) -> bool:
        if not ip or ip == self.host:
            return False
        self.host = ip
        for device in self.devices:
            device.ip = ip
        return True

    def _request(self, function: str, unit: int, *args: Any, timeout: float | None) -> Any:
        kwargs: dict[str, Any] = {"port": self.port}
        if timeout is not None:                 # else the default of modbus.py
            kwargs["timeout"] = timeout
        with self._lock:
            return getattr(modbus, function)(self.host, unit, *args, **kwargs)

    def read_holding(self, unit: int, addr: int, count: int, *, timeout: float | None = None) -> tuple[int, ...]:
        return self._request("read_holding", unit, addr, count, timeout=timeout)

    def read_input(self, unit: int, addr: int, count: int, *, timeout: float | None = None) -> tuple[int, ...]:
        return self._request("read_input", unit, addr, count, timeout=timeout)

    def read_ro(self, unit: int, addr: int, count: int, *, timeout: float | None = None) -> tuple[int, ...]:
        return self._request("read_ro", unit, addr, count, timeout=timeout)

    def write_single(self, unit: int, addr: int, value: int, *, timeout: float | None = None) -> None:
        self._request("write_single", unit, addr, value, timeout=timeout)

    def write_multiple(self, unit: int, addr: int, values: Sequence[int], *, timeout: float | None = None) -> None:
        self._request("write_multiple", unit, addr, values, timeout=timeout)

    def write_u32(self, unit: int, addr: int, value: int, *, timeout: float | None = None) -> None:
        self._request("write_u32", unit, addr, value, timeout=timeout)

    def write_sigen_s32(self, unit: int, addr: int, value: int, *, timeout: float | None = None) -> None:
        self._request("write_sigen_s32", unit, addr, value, timeout=timeout)


class ModbusRtuGatewayBus(ModbusTcpBus):
    """An RS485 line behind a Modbus TCP gateway, named in the site registry
    (``bus: rs485-1``). Two names at one address are two lines."""

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self.name = device.bus

    def __str__(self) -> str:
        return f"{self.name} ({super().__str__()})"

    def same_line(self, other: Bus) -> bool:
        if type(self) is not type(other) or self.name != other.name:
            return False
        if not self._same_address(other):
            raise ValueError(f"bus {self.name!r} has two addresses: {self} and {other}")
        return True


def modbus_bus(device: DeviceConfig) -> ModbusTcpBus:
    return ModbusRtuGatewayBus(device) if device.bus else ModbusTcpBus(device)


def join_bus(buses: list[Bus], driver: Any) -> None:
    """Put ``driver`` on the bus of ``buses`` it shares a line with, or add its
    own bus to the list."""
    for bus in buses:
        if bus.same_line(driver.bus):
            bus.add(driver.device)
            driver.bus = bus
            return
    buses.append(driver.bus)
