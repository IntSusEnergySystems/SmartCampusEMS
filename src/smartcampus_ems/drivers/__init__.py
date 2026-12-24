"""Device drivers.

A Modbus device that is only read needs no driver: write its register map
(``drivers/modbus_map.py``).

To add any other device type: write ``drivers/<name>.py`` with a ``Driver`` subclass
that declares its ``CHANNELS``, decorate it with ``@register("<type>")``, import the
module below, and add a sample to ``tests/test_driver_contract.py``.
"""

from smartcampus_ems.drivers.base import DRIVER_TYPES, Driver, register

# Importing a driver module registers its type(s).
from smartcampus_ems.drivers import (  # noqa: E402,F401  isort: skip
    ambibox,
    eem_ma371,
    eniris_api,
    eniris_local,
    logo_s7,
    modbus_map,
    sigen_hybrid,
    sma_tripower,
    solaredge,
)

__all__ = ["DRIVER_TYPES", "Driver", "create_driver", "register"]


def create_driver(device) -> Driver:
    cls = DRIVER_TYPES.get(device.type)
    if cls is None:
        raise ValueError(f"Unknown device type: {device.type!r}")
    return cls(device)
