"""The simulated devices of the demo site: three drivers written as any other
(src/smartcampus_ems/drivers/), whose readings come from one small house instead
of Modbus. The powers always balance, so the pages can be checked exactly."""

from __future__ import annotations

from typing import Any

from smartcampus_ems.channels import DISCHARGE, IMPORT, Channel
from smartcampus_ems.drivers.base import Driver, Reading, register


class House:
    """What the devices measure, in W."""

    PV, DEMAND, KITCHEN = 3000, 2300, 700
    OWN_CHARGE = 1000               # what the battery does without a setpoint

    def __init__(self) -> None:
        self.charge = self.OWN_CHARGE

    @property
    def grid(self) -> int:
        return self.DEMAND + self.charge - self.PV


HOUSE = House()


@register("demo_meter")
class DemoMeter(Driver):
    CHANNELS = {"power": Channel("W", "Puissance active", "power", IMPORT)}
    ROLE_CHANNELS = {"*": ("power", 1)}

    def read(self) -> list[Reading]:
        return [("power", HOUSE.KITCHEN if "circuit" in self.device.roles else HOUSE.grid, "W")]


@register("demo_pv")
class DemoPv(Driver):
    CHANNELS = {"power": Channel("W", "Production", "power")}
    ROLE_CHANNELS = {"pv": ("power", 1)}

    def read(self) -> list[Reading]:
        return [("power", HOUSE.PV, "W")]


@register("demo_battery")
class DemoBattery(Driver):
    """Counts its discharge as positive, against the convention of the pages:
    the sign of the role has to reach them."""

    CHANNELS = {"power": Channel("W", "Puissance", "power", DISCHARGE),
                "soc": Channel("%", "État de charge", "soc")}
    ROLE_CHANNELS = {"battery": ("power", -1)}

    def read(self) -> list[Reading]:
        return [("power", -HOUSE.charge, "W"), ("soc", 60, "%")]

    def controls(self) -> dict[str, dict[str, Any]]:
        return {"battery": {"label": "Batterie", "modes": {
            "charge": ("battery_charge", "power_w"), "discharge": ("battery_discharge", "power_w")}}}

    def control_commands(self) -> set[str]:
        return {"battery_charge", "battery_discharge", "restore"}

    def execute(self, command: str, params: dict[str, Any]) -> str:
        if command == "restore":
            HOUSE.charge = HOUSE.OWN_CHARGE
        else:
            HOUSE.charge = int(params["power_w"]) * (1 if command == "battery_charge" else -1)
        return "ok"
