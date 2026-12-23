"""The simulated devices of the demo site: four drivers written as any other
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
        self.boiler: dict[str, Any] = dict(DemoBoiler.AT_REST)

    @property
    def grid(self) -> int:
        return self.DEMAND + self.charge - self.PV


@register("demo_boiler")
class DemoBoiler(Driver):
    """One control of each kind that is not a power (ROADMAP R5)."""

    AT_REST = {"pump": 0, "room": 18.0, "program": "off"}
    CHANNELS = {"room": Channel("°C", "Température", "temperature"),
                "pump": Channel("code", "Circulateur en marche", "state")}
    ROLE_CHANNELS = {}

    def read(self) -> list[Reading]:
        return [("room", HOUSE.boiler["room"], "°C"), ("pump", HOUSE.boiler["pump"], "code")]

    def controls(self) -> dict[str, dict[str, Any]]:
        return {"pump": {"kind": "switch", "modes": {"on": ("pump_on", None), "off": ("pump_off", None)}},
                "room": {"kind": "temperature", "modes": {"temperature": ("set_room", "temperature_c")}},
                "program": {"kind": "mode", "modes": {"eco": ("program_eco", None), "off": ("program_off", None)}}}

    def control_commands(self) -> set[str]:
        return {"pump_on", "pump_off", "set_room", "program_eco", "program_off", "restore"}

    def execute(self, command: str, params: dict[str, Any]) -> str:
        if command == "restore":
            HOUSE.boiler[params["control"]] = self.AT_REST[params["control"]]
        elif command == "set_room":
            HOUSE.boiler["room"] = params["temperature_c"]
        else:
            control, word = command.split("_")
            HOUSE.boiler[control] = word if control == "program" else int(word == "on")
        return "ok"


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
