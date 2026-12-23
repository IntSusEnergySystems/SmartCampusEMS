"""The channels of the Eniris site aggregate, shared by both Eniris drivers."""

from smartcampus_ems.channels import CHARGE, IMPORT, Channel

CHANNELS = {
    "grid": Channel("W", "Échange réseau", "power", IMPORT),
    "pv": Channel("W", "Production PV", "power"),
    "battery": Channel("W", "Puissance batterie", "power", CHARGE),
    "charger_ac": Channel("W", "Bornes AC (charge)", "power"),
    "building_demand": Channel("W", "Demande bâtiment", "power"),
}
