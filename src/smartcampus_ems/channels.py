"""What a channel is: unit, label, kind, sign convention (ROADMAP R3a).

Each driver declares its channels once, in ``CHANNELS``; labels and signs are
in French because the pages and ``ems-top`` show them as they are.
"""

from __future__ import annotations

from dataclasses import dataclass

KINDS = ("power", "energy", "voltage", "current", "frequency", "temperature",
         "soc", "state", "price", "other")

# For a channel no driver declares (an aggregate, a site's own driver).
_KIND_OF_UNIT = {"W": "power", "Wh": "energy", "kWh": "energy", "V": "voltage", "A": "current",
                 "Hz": "frequency", "°C": "temperature", "code": "state", "EUR/MWh": "price"}

# Sign conventions in use. Keep them short: the database column holds 32 characters.
IMPORT = "+ import / − export"
CHARGE = "+ charge / − décharge"
DISCHARGE = "+ décharge / − charge"
SUPPLY = "+ fournit / − consomme"


@dataclass(frozen=True)
class Channel:
    """``kind`` "power" is a measured power. A limit, a rating or a setpoint in
    W is "other": it must never be summed or ranked with the powers."""

    unit: str
    label: str
    kind: str
    sign: str = ""


def undeclared(unit: str) -> Channel:
    return Channel(unit, "", _KIND_OF_UNIT.get(unit, "other"))
