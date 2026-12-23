"""SMA Sunny Tripower driver — telemetry and control."""

from __future__ import annotations

import logging
from typing import Any

from smartcampus_ems.channels import CHARGE, SUPPLY, Channel
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems import modbus

log = logging.getLogger(__name__)

# Nameplate 5 kW — reject decoded power clearly beyond physical range.
_MAX_POWER_W = 15_000

# WARNING: Eniris must be configured to stop controlling this inverter before
# sending commands from Smart Campus EMS. Concurrent Modbus writes from Eniris
# and this collector will conflict (especially external setpoint mode).


@register("sma_tripower")
class SmaTripowerDriver(Driver):
    """SMA Tripower 5.0 — docs/B49_local_network.md."""

    CHANNELS = {
        "ac_power": Channel("W", "Puissance AC", "power", SUPPLY),
        "dc_power_a": Channel("W", "Puissance DC chaîne A", "power"),
        "dc_power_b": Channel("W", "Puissance DC chaîne B", "power"),
        "dc_power": Channel("W", "Puissance DC totale", "power"),
        "battery_charge_w": Channel("W", "Charge batterie", "power"),
        "battery_discharge_w": Channel("W", "Décharge batterie", "power"),
        "battery_power": Channel("W", "Puissance batterie", "power", CHARGE),
        "battery_soc": Channel("%", "État de charge batterie", "soc"),
        "daily_yield_wh": Channel("Wh", "Production journalière", "energy"),
        "dc_voltage_a": Channel("V", "Tension DC chaîne A", "voltage"),
        "dc_voltage_b": Channel("V", "Tension DC chaîne B", "voltage"),
        "grid_v_l1": Channel("V", "Tension réseau L1", "voltage"),
        "grid_v_l2": Channel("V", "Tension réseau L2", "voltage"),
        "grid_v_l3": Channel("V", "Tension réseau L3", "voltage"),
        "grid_hz": Channel("Hz", "Fréquence réseau", "frequency"),
        "int_temp_c": Channel("°C", "Température interne", "temperature"),
        "health": Channel("code", "État de santé", "state"),
        "interlock": Channel("code", "Interverrouillage", "state"),
        "grid_relay": Channel("code", "Relais réseau", "state"),
        "wmod": Channel("code", "Mode puissance", "state"),
        "wmax": Channel("W", "Puissance max active", "other"),
    }
    ROLE_CHANNELS = {"pv": ("dc_power", 1), "battery": ("battery_power", 1)}

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self._uid = device.unit_id

    def _read_pair(self, addr: int) -> tuple[int, ...] | None:
        try:
            return self.bus.read_holding(self._uid, addr, 2)
        except modbus.ModbusError as exc:
            log.warning("%s: read @%s failed: %s", self.device.dkey, addr, exc)
            return None

    def _val(self, addr: int) -> int | None:
        regs = self._read_pair(addr)
        if regs is None:
            return None
        v = modbus.val32(regs)
        return None if v == -1 else v

    def _s32(self, addr: int) -> int | None:
        """Signed FIX0 (S32) — AC/DC power; handles grid import (negative W)."""
        regs = self._read_pair(addr)
        if regs is None:
            return None
        v = modbus.s32_fix0(regs)
        if v == -1:
            return None
        if abs(v) > _MAX_POWER_W:
            log.warning(
                "%s: implausible power @%s regs=%s decoded=%s W — skipped",
                self.device.dkey,
                addr,
                regs,
                v,
            )
            return None
        return v

    def _tag(self, addr: int) -> int | None:
        regs = self._read_pair(addr)
        if regs is None:
            return None
        t = modbus.tag(regs)
        return None if t == -1 else t

    def _scaled(self, addr: int, scale: float) -> float | None:
        v = self._val(addr)
        return None if v is None else v * scale

    def read(self) -> list[Reading]:
        readings: list[Reading] = []

        def add(channel: str, value: float | int | None, unit: str) -> None:
            if self._channel_enabled(channel):
                readings.append((channel, value, unit))

        add("ac_power", self._s32(30775), "W")

        dc_a = self._s32(30773)
        dc_b = self._s32(30961)
        add("dc_power_a", dc_a, "W")
        add("dc_power_b", dc_b, "W")
        if dc_a is not None and dc_b is not None:
            add("dc_power", dc_a + dc_b, "W")
        elif dc_a is not None:
            add("dc_power", dc_a, "W")
        elif dc_b is not None:
            add("dc_power", dc_b, "W")
        else:
            add("dc_power", None, "W")

        chg = self._val(31393)
        dis = self._val(31395)
        add("battery_charge_w", chg, "W")
        add("battery_discharge_w", dis, "W")
        if chg is not None and dis is not None:
            add("battery_power", chg - dis, "W")
        else:
            add("battery_power", None, "W")

        add("battery_soc", self._val(30845), "%")
        add("daily_yield_wh", self._val(30535), "Wh")
        add("dc_voltage_a", self._scaled(30771, 0.01), "V")
        add("dc_voltage_b", self._scaled(30959, 0.01), "V")
        add("grid_v_l1", self._scaled(30783, 0.01), "V")
        add("grid_v_l2", self._scaled(30785, 0.01), "V")
        add("grid_v_l3", self._scaled(30787, 0.01), "V")
        add("grid_hz", self._scaled(30803, 0.01), "Hz")
        add("int_temp_c", self._scaled(30953, 0.1), "°C")
        add("health", self._tag(32385), "code")
        add("interlock", self._tag(30251), "code")
        add("grid_relay", self._tag(30217), "code")
        add("wmod", self._tag(40210), "code")
        add("wmax", self._val(40915), "W")

        return readings

    def _channel_enabled(self, channel: str) -> bool:
        ch = self.device.channels
        if ch == "all" or ch is None:
            return True
        return channel in ch

    def control_commands(self) -> set[str]:
        return {"power_limit", "battery_charge", "battery_discharge", "restore"}

    def mode_map(self) -> dict[str, tuple[str, str | None]]:
        # Flat union of both controls (see controls()); the per-control split
        # is what the override file and web UI use.
        return {
            "charge": ("battery_charge", "power_w"),      # value in W (0..7500)
            "discharge": ("battery_discharge", "power_w"),  # value in W (>0)
            "limit": ("power_limit", "percent"),          # value in % (0..100)
        }

    def controls(self) -> dict[str, dict[str, Any]]:
        # The STP 5.0-3SE is a hybrid: one battery (2× Home Storage 3.2 kWh,
        # BatChaMaxW 7500 W) and one PV string behind the same inverter.
        # Battery setpoints (external mode WMod=1079) and the PV manual limit
        # (WMod=1078) multiplex the SAME operating-mode register — hence
        # exclusive_controls() is True: applying one control releases the other.
        return {
            "battery": {
                "label": "Batterie (charge/décharge W)",
                "modes": {
                    "charge": ("battery_charge", "power_w"),
                    "discharge": ("battery_discharge", "power_w"),
                },
            },
            "pv": {
                "label": "Limite PV (curtailment %)",
                "modes": {
                    "limit": ("power_limit", "percent"),
                },
            },
        }

    def exclusive_controls(self) -> bool:
        return True

    def execute(self, command: str, params: dict[str, Any]) -> str:
        if command == "power_limit":
            return self._power_limit(int(params["percent"]))
        if command == "battery_charge":
            return self._battery_charge(int(params["power_w"]))
        if command == "battery_discharge":
            return self._battery_discharge(int(params["power_w"]))
        if command == "restore":
            return self._restore(str(params.get("control") or ""))
        return super().execute(command, params)

    def _power_limit(self, percent: int) -> str:
        if not 0 <= percent <= 100:
            raise ValueError("percent must be 0..100")
        self.bus.write_u32(self._uid, 40210, 1078)
        self.bus.write_u32(self._uid, 40214, percent)
        self.bus.write_u32(self._uid, 40915, 5000)
        return f"Manual % limit set to {percent}% (WMax=5000 W)"

    def _external_active(self, power_w: int) -> None:
        """External active-power setpoint (40149/44425) with comm control enabled."""
        self.bus.write_u32(self._uid, 40210, 1079)
        self.bus.write_u32(self._uid, 40915, 5000)
        self.bus.write_u32(self._uid, 40151, 802)
        self.bus.write_u32(self._uid, 44427, 802)
        self.bus.write_u32(self._uid, 40149, power_w)
        self.bus.write_u32(self._uid, 44425, power_w)

    def _battery_charge_limit(self, power_w: int) -> None:
        """CmpBMS.BatChaMaxW — max battery charge power (40795/44433, WO)."""
        if not 0 <= power_w <= 7500:
            raise ValueError("power_w must be 0..7500")
        self.bus.write_u32(self._uid, 40795, power_w)
        self.bus.write_u32(self._uid, 44433, power_w)

    def _battery_charge(self, power_w: int) -> str:
        # Consigne externe NÉGATIVE = puissance de CHARGE de la batterie,
        # honorée en amplitude ; le PV s'ajoute comme pour la décharge :
        # AC = PV − charge − ~50–80 W. Une charge ≤ PV ne tire donc rien du
        # réseau (26/11, PV ~1,4 kW : −300 W → batterie +303…+322 W, AC
        # +1 028 W ; −700 W → +700…+728 W, AC +600 W). Au-delà du PV, le
        # complément vient du réseau.
        # ⚠ Jusqu'au 26/11, modbus.write_u32 envoyait les négatifs mot bas
        # en premier : −300 partait comme −19 595 265 W, la batterie chargeait
        # au maximum quoi qu'on demande, d'où la « commande en sens seul »
        # du banc du 31/08 (docs/B49_strategy_review_2026-08.md §4.4) et du
        # 26/11 matin — c'était l'encodage, pas l'onduleur.
        self._battery_charge_limit(7500)
        self._external_active(-abs(int(power_w)))
        return f"External charge setpoint {power_w} W (battery charge power; PV adds on top)"

    def _battery_discharge(self, power_w: int) -> str:
        # External mode; setpoints may be overridden if Eniris writes concurrently.
        # Discharge only occurs when SOC > 0.
        # ⚠ power_w is the BATTERY discharge power (honoured), NOT the AC
        # output: the inverter adds the PV on top — AC = PV + power_w − ~60 W
        # (2026-11-26: 536 W asked, PV 695 W → battery −519 W, AC 1 158 W).
        # At night the two read the same, which is how it was first misread.
        # Symmetric for a charge (negative setpoint), see _battery_charge.
        self._external_active(power_w)
        return (
            f"External discharge setpoint {power_w} W "
            "(may be overridden by Eniris; requires SOC>0)"
        )

    def _restore(self, control: str = "") -> str:
        """Release one control (``battery`` / ``pv``) or the whole device.

        Per-control restores write ONLY their own registers, so releasing the
        battery never clobbers an active PV limit (and vice-versa) — relevant
        because the two controls are hardware-exclusive (WMod 40210).
        """
        if control == "battery":
            # Leaving external mode is the part that actually releases the
            # battery. Resetting BatChaMaxW alone left WMod=1079 with the last
            # external setpoint (40149/44425) still in force, so the inverter
            # kept discharging long after the EMS logged "Override cleared" —
            # observed on B49 2026-08-26, 4,2 kW for minutes after release.
            # ⚠ WMod=1078 seul ne suffit pas non plus : le 31/08, une charge
            # externe a continué (~5,2 kW) pendant 1-2 min après le passage
            # en 1078. On remet donc la consigne à ZÉRO en mode externe
            # (stoppe charge et décharge net), PUIS on repasse en 1078 —
            # l'état de repos. ⚠ L'ancien commentaire annonçait que « sa
            # logique d'autoconsommation prend le relais » : FAUX sur cette
            # installation — l'onduleur ne voit pas de compteur grid, sa
            # logique propre ne recharge donc jamais la batterie ; c'est la
            # stratégie qui la charge aux creux (bench 31/08,
            # docs/B49_strategy_review_2026-08.md §4.4).
            self._battery_charge_limit(7500)
            self._external_active(0)
            self._power_limit(100)
            return "Battery control released (setpoint 0, BatChaMaxW=7500 W, WMod=manual 100%)"
        if control == "pv":
            self._power_limit(100)
            return "PV limit released (manual 100%, WMax=5000 W)"
        # whole device (legacy / flat override entries)
        self._power_limit(100)
        self._battery_charge_limit(7500)
        return "Restored manual 100% / WMax=5000 W / BatChaMaxW=7500 W"
