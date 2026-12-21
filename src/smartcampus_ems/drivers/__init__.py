"""Device drivers."""

from smartcampus_ems.drivers.ambibox import AmbiboxDriver
from smartcampus_ems.drivers.base import Driver
from smartcampus_ems.drivers.eem_ma371 import EemMa371Driver
from smartcampus_ems.drivers.eniris_api import EnirisApiDriver
from smartcampus_ems.drivers.eniris_local import EnirisLocalDriver
from smartcampus_ems.drivers.sigen_hybrid import SigenHybridDriver
from smartcampus_ems.drivers.sma_tripower import SmaTripowerDriver
from smartcampus_ems.drivers.solaredge import SolarEdgeDriver

DRIVER_TYPES = {
    "sma_tripower": SmaTripowerDriver,
    "eem_ma371": EemMa371Driver,
    "sigen_hybrid": SigenHybridDriver,
    "ambibox": AmbiboxDriver,
    "eniris_api": EnirisApiDriver,
    "eniris_local": EnirisLocalDriver,
    "solaredge": SolarEdgeDriver,
}


def create_driver(device) -> Driver:
    cls = DRIVER_TYPES.get(device.type)
    if cls is None:
        raise ValueError(f"Unknown device type: {device.type!r}")
    return cls(device)
