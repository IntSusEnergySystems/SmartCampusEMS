"""Phoenix Contact EEM-MA371 energy meter, read-only: a register map
(``maps/eem_ma371.yaml``) under the type name the sites use. The same as
``type: modbus_map, map: eem_ma371``."""

from __future__ import annotations

from smartcampus_ems.drivers.base import register
from smartcampus_ems.drivers.modbus_map import ModbusMapDriver, load_map


@register("eem_ma371")
class EemMa371Driver(ModbusMapDriver):
    MAP = load_map("eem_ma371")
    CHANNELS, ROLE_CHANNELS = MAP.channels, MAP.roles
