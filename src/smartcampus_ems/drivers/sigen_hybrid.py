"""Sigenergy hybrid inverter + DC charger driver — telemetry and V2G control."""

from __future__ import annotations

import logging
import time
from typing import Any

from smartcampus_ems.channels import CHARGE, SUPPLY, Channel
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver, Reading, register
from smartcampus_ems import modbus

log = logging.getLogger(__name__)

# Hybrid inverter (slave 1): DC charger + integrated ESS on same Modbus device.
# Plant-level registers use slave 247 — see docs/B49_sigen_modbus.md.

# Real-time mode (`realtime: true` in config.yaml, docs/realtime.md): the
# contiguous register spans below are read in one request each instead of one
# request per channel, and the rated power — a nameplate value — once an hour.
# A B52 DC charger then costs 2 requests per cycle instead of 10 on the shared
# stack gateway, which is what makes a 10 s burst cadence affordable. Every
# span is fully defined in the protocol (V2.9 §5.2); a unit that still refuses
# one (Modbus exception) gets per-register reads for that span from then on.
_BLOCKS: tuple[tuple[int, int, tuple[str, ...]], ...] = (
    (31500, 9, ("vehicle_voltage", "dc_current", "dc_output_power", "vehicle_soc",
                "session_energy_wh", "session_duration_s")),
    (30578, 11, ("running_state", "ac_power")),
    (30599, 4, ("ess_power", "ess_soc", "ess_soh")),
)
_RATED_BLOCK = (31523, 4, ("dc_rated_charge_w", "dc_rated_discharge_w"))
_RATED_EVERY_S = 3600.0


@register("sigen_hybrid")
class SigenHybridDriver(Driver):
    """Sigenergy SigenStor hybrid + DC charger — docs/B49_sigen_modbus.md."""

    CHANNELS = {
        "dc_output_power": Channel("W", "Puissance DC borne", "power", CHARGE),
        "dc_current": Channel("A", "Courant DC charge", "current"),
        "vehicle_voltage": Channel("V", "Tension batterie véhicule", "voltage"),
        "vehicle_soc": Channel("%", "SoC véhicule", "soc"),
        "session_energy_wh": Channel("Wh", "Énergie session charge", "energy"),
        "session_duration_s": Channel("s", "Durée session charge", "other"),
        "dc_rated_charge_w": Channel("W", "Puissance DC max charge (nominale)", "other"),
        "dc_rated_discharge_w": Channel("W", "Puissance DC max décharge (nominale)", "other"),
        "ess_power": Channel("W", "Puissance batterie", "power", CHARGE),
        "ess_soc": Channel("%", "SoC batterie", "soc"),
        "ess_soh": Channel("%", "SoH batterie", "other"),
        "ess_capacity_kwh": Channel("kWh", "Capacité batterie", "other"),
        "ac_power": Channel("W", "Puissance AC onduleur", "power", SUPPLY),
        "running_state": Channel("code", "État de fonctionnement", "state"),
        "plant_ess_power": Channel("W", "Puissance batterie (plant)", "power", CHARGE),
    }
    ROLE_CHANNELS = {"battery": ("ess_power", 1), "ev": ("dc_output_power", 1)}

    def __init__(self, device: DeviceConfig) -> None:
        super().__init__(device)
        self._uid = device.unit_id
        self._plant_uid = 247
        # ESS setpoint register family. B49 (SigenStor EC): mode 3/5 + fixed
        # target in 40001. B52 Sigenstack: field-verified Eniris-style mapping
        # — mode 3/5 + ceiling in 40032 (charge) / 40034 (discharge)
        # (docs/B52_sigenstack.md §4.3). Selected per device via
        # `options.ess_setpoint: limit` in the registry.
        self._ess_setpoint_limit = str(
            (device.options or {}).get("ess_setpoint", "")
        ).lower() == "limit"
        # ESS discharge mode written to 40031. 6 (« ESS first ») is the B49
        # choice of 2026-08-31 and the default; the B52 Sigenstack runs 5 —
        # field-proven there (−15,0 kW for every 15 kW order, 2026-10-19) —
        # via `options.ess_discharge_mode: 5` in devices.b52.yaml.
        self._ess_discharge_mode = int((device.options or {}).get("ess_discharge_mode", 6))
        # True once the current DC order has asked for a session (41000=0);
        # cleared by a pause or a release. The setpoint hold re-sends the order
        # every ~30 s: the limit is rewritten each time, the start is not
        # (docs/tests/2026-12-03_extreme_prices.md §5.3).
        self._ev_start_sent = False
        # ---- real-time mode only (see _BLOCKS) ------------------------------
        self._realtime = bool(device.realtime)
        # The registry's per-device timeout, honoured in real-time mode only
        # (the default 5 s otherwise, as before).
        self._timeout = float(device.timeout_s) if (self._realtime and device.timeout_s) else 5.0
        # Spans prefetched for the read() in progress: (uid, start) -> regs.
        # None outside read() — writes and restores always read directly.
        self._cache: dict[tuple[int, int], tuple[int, ...]] | None = None
        # A transport error during this read(): the unit is not answering, so
        # the remaining registers are not tried (one timeout, not ten).
        self._dead = False
        self._block_off: set[int] = set()
        self._rated: tuple[int, ...] | None = None
        self._rated_at = 0.0

    def _read_ro(self, addr: int, count: int, *, unit_id: int | None = None) -> tuple[int, ...] | None:
        uid = self._uid if unit_id is None else unit_id
        if self._cache is not None:
            hit = self._cached(uid, addr, count)
            if hit is not None or self._dead:
                return hit
        try:
            if not self._realtime:
                return self.bus.read_ro(uid, addr, count)
            return self.bus.read_ro(uid, addr, count, timeout=self._timeout)
        except modbus.ModbusError as exc:
            log.warning("%s: read RO @%s uid=%s failed: %s", self.device.dkey, addr, uid, exc)
            if self._cache is not None and not isinstance(exc, modbus.ModbusExceptionResponse):
                self._dead = True
            return None

    def _cached(self, uid: int, addr: int, count: int) -> tuple[int, ...] | None:
        for (u, start), regs in (self._cache or {}).items():
            if u == uid and start <= addr and addr + count <= start + len(regs):
                return regs[addr - start : addr - start + count]
        return None

    def _prefetch(self, start: int, count: int) -> tuple[int, ...] | None:
        """One request for a whole span, kept for the read() in progress."""
        try:
            regs = self.bus.read_ro(self._uid, start, count, timeout=self._timeout)
        except modbus.ModbusExceptionResponse as exc:
            log.warning("%s: block read @%s+%d refused (%s) — per-register reads from now on",
                        self.device.dkey, start, count, exc)
            self._block_off.add(start)
            return None
        except modbus.ModbusError as exc:
            log.warning("%s: read RO @%s uid=%s failed: %s", self.device.dkey, start, self._uid, exc)
            self._dead = True
            return None
        if self._cache is not None:
            self._cache[(self._uid, start)] = regs
        return regs

    def _prefetch_blocks(self) -> None:
        for start, count, channels in _BLOCKS:
            if self._dead:
                return
            if start not in self._block_off and any(self._channel_enabled(c) for c in channels):
                self._prefetch(start, count)
        start, count, channels = _RATED_BLOCK
        if self._dead or start in self._block_off or not any(self._channel_enabled(c) for c in channels):
            return
        now = time.monotonic()
        if self._rated is not None and now - self._rated_at < _RATED_EVERY_S:
            if self._cache is not None:
                self._cache[(self._uid, start)] = self._rated
            return
        regs = self._prefetch(start, count)
        if regs is not None:
            self._rated, self._rated_at = regs, now

    def _read_ro_for(self, channel: str, addr: int, count: int, *, unit_id: int | None = None) -> tuple[int, ...] | None:
        """Read only if `channel` is enabled — avoids Modbus exceptions for registers
        that do not exist on every variant (e.g. DC-charger regs 31500-31507 are absent
        on the pure-hybrid Sigenstack, returning exception 2)."""
        if not self._channel_enabled(channel):
            return None
        return self._read_ro(addr, count, unit_id=unit_id)

    def _power_w(self, addr: int, *, unit_id: int | None = None, gain: int = 1000) -> float | None:
        regs = self._read_ro(addr, 2, unit_id=unit_id)
        if regs is None:
            return None
        return modbus.sigen_power_w(regs, gain=gain)

    def _scaled_u16(self, addr: int, scale: float, *, unit_id: int | None = None) -> float | None:
        regs = self._read_ro(addr, 1, unit_id=unit_id)
        if regs is None:
            return None
        return regs[0] / scale

    def _scaled_u16_for(self, channel: str, addr: int, scale: float, *, unit_id: int | None = None) -> float | None:
        if not self._channel_enabled(channel):
            return None
        return self._scaled_u16(addr, scale, unit_id=unit_id)

    def _power_w_for(self, channel: str, addr: int, *, unit_id: int | None = None, gain: int = 1000) -> float | None:
        if not self._channel_enabled(channel):
            return None
        return self._power_w(addr, unit_id=unit_id, gain=gain)

    def read(self) -> list[Reading]:
        if not self._realtime:
            return self._read_channels()
        self._cache = {}
        self._dead = False
        try:
            self._prefetch_blocks()
            return self._read_channels()
        finally:
            self._cache = None

    def _read_channels(self) -> list[Reading]:
        readings: list[Reading] = []

        def add(channel: str, value: float | int | None, unit: str) -> None:
            if self._channel_enabled(channel):
                readings.append((channel, value, unit))

        dc_kw_regs = self._read_ro_for("dc_output_power", 31502, 2)
        add("dc_output_power", modbus.sigen_power_w(dc_kw_regs) if dc_kw_regs else None, "W")
        add("dc_current", self._scaled_u16_for("dc_current", 31501, 10.0), "A")
        add("vehicle_voltage", self._scaled_u16_for("vehicle_voltage", 31500, 10.0), "V")
        add("vehicle_soc", self._scaled_u16_for("vehicle_soc", 31504, 10.0), "%")

        session_regs = self._read_ro_for("session_energy_wh", 31505, 2)
        if session_regs is not None:
            # Gain 100, unit kWh → Wh = raw / 100 × 1000
            add("session_energy_wh", modbus.sigen_u32(session_regs) / 100.0 * 1000.0, "Wh")
        else:
            add("session_energy_wh", None, "Wh")

        duration_regs = self._read_ro_for("session_duration_s", 31507, 2)
        if duration_regs is not None:
            add("session_duration_s", modbus.sigen_u32(duration_regs), "s")
        else:
            add("session_duration_s", None, "s")

        # Rated DC charge/discharge power (V2.9) — what an ev control restore
        # writes back into the 41002/41004 limits. Null on older firmware.
        # Gain 1000 (raw IS watts): field-corrected 2026-08-26 — B52 EVDC reads
        # raw 25000 = 25 kW nameplate, B49 reads 12500 = 12.5 kW; the earlier
        # gain-100 guess made both 10× too high.
        rated_chg = self._read_ro_for("dc_rated_charge_w", 31523, 2)
        add("dc_rated_charge_w", modbus.sigen_power_w(rated_chg, gain=1000) if rated_chg else None, "W")
        rated_dis = self._read_ro_for("dc_rated_discharge_w", 31525, 2)
        add("dc_rated_discharge_w", modbus.sigen_power_w(rated_dis, gain=1000) if rated_dis else None, "W")

        add("ess_power", self._power_w_for("ess_power", 30599), "W")
        add("ess_soc", self._scaled_u16_for("ess_soc", 30601, 10.0), "%")
        add("ess_soh", self._scaled_u16_for("ess_soh", 30602, 10.0), "%")

        cap_regs = self._read_ro_for("ess_capacity_kwh", 30548, 2)
        if cap_regs is not None:
            add("ess_capacity_kwh", modbus.sigen_u32(cap_regs) / 100.0, "kWh")
        else:
            add("ess_capacity_kwh", None, "kWh")

        add("ac_power", self._power_w_for("ac_power", 30587), "W")

        state_regs = self._read_ro_for("running_state", 30578, 1)
        add("running_state", state_regs[0] if state_regs else None, "code")

        add("plant_ess_power", self._power_w_for("plant_ess_power", 30037, unit_id=self._plant_uid), "W")

        return readings

    def _channel_enabled(self, channel: str) -> bool:
        ch = self.device.channels
        if ch == "all" or ch is None:
            return True
        return channel in ch

    def control_commands(self) -> set[str]:
        return {
            "charger_start",
            "charger_stop",
            "remote_ems_enable",
            "remote_ems_disable",
            "ess_charge",
            "ess_discharge",
            "ev_charge",
            "ev_discharge",
            "restore",
        }

    def mode_map(self) -> dict[str, tuple[str, str | None]]:
        # Flat union of both controls (see controls()); a flat override entry
        # or a legacy web command without `control` resolves by mode word,
        # searching controls() in declaration order (ess first).
        return {
            "charge": ("ess_charge", "power_w"),        # value in W
            "discharge": ("ess_discharge", "power_w"),  # value in W
            "charger_on": ("charger_start", None),      # no value
            "charger_off": ("charger_stop", None),
            "remote_ems": ("remote_ems_enable", None),
        }

    def controls(self) -> dict[str, dict[str, Any]]:
        # The SigenStor bundles an ESS and a DC EV charger behind one IP but on
        # fully independent register sets: the ESS is plant-level (uid 247:
        # 40029/40031/40001) while the DC charger is device-level (uid 1:
        # 41000 start/stop, 41002/41004 max charge/discharge power — V2.9).
        # Both controls may therefore be active simultaneously.
        # NOTE: 41002/41004 are *limits* (max power), not targets — there is no
        # direct vehicle power setpoint in the protocol (docs/B49_sigen_modbus.md).
        return {
            "ess": {
                "label": "Batterie ESS (charge/décharge W)",
                "modes": {
                    "charge": ("ess_charge", "power_w"),
                    "discharge": ("ess_discharge", "power_w"),
                    "remote_ems": ("remote_ems_enable", None),
                },
            },
            "ev": {
                "label": "Borne DC (limites charge/décharge W)",
                "modes": {
                    "charge": ("ev_charge", "power_w"),
                    "discharge": ("ev_discharge", "power_w"),
                    "charger_on": ("charger_start", None),
                    "charger_off": ("charger_stop", None),
                },
            },
        }

    def execute(self, command: str, params: dict[str, Any]) -> str:
        if command == "charger_start":
            self.bus.write_single(self._uid, 41000, 0)
            return "DC charger start command sent (41000=0)"
        if command == "charger_stop":
            self.bus.write_single(self._uid, 41000, 1)
            return "DC charger stop command sent (41000=1)"
        if command == "remote_ems_enable":
            self.bus.write_single(self._plant_uid, 40029, 1)
            self.bus.write_single(self._plant_uid, 40031, 0)
            return "Remote EMS enabled (40029=1, 40031=PCS remote)"
        if command == "remote_ems_disable":
            self.bus.write_single(self._plant_uid, 40029, 0)
            return "Remote EMS disabled (40029=0)"
        if command == "ess_charge":
            power_kw = params.get("power_kw")
            if power_kw is None:
                power_kw = float(params.get("power_w", 0)) / 1000.0
            else:
                power_kw = float(power_kw)
            self.bus.write_single(self._plant_uid, 40029, 1)
            self.bus.write_single(self._plant_uid, 40031, 3)
            if self._ess_setpoint_limit:
                self.bus.write_sigen_s32(
                    self._plant_uid, 40032, int(round(power_kw * 1000)),
                )
                return f"ESS charge mode (40031=3) ceiling {power_kw:.3f} kW via 40032"
            self.bus.write_sigen_s32(
                self._plant_uid, 40001, int(round(power_kw * 1000))
            )
            return f"ESS charge mode (40031=3) target {power_kw:.3f} kW via 40001"
        if command == "ess_discharge":
            power_kw = params.get("power_kw")
            if power_kw is None:
                power_kw = float(params.get("power_w", 0)) / 1000.0
            else:
                power_kw = float(power_kw)
            self.bus.write_single(self._plant_uid, 40029, 1)
            # Mode 6 = « Command discharging, ESS FIRST » — le mode qui
            # correspond à l'usage (couvrir la charge du site, la batterie
            # d'abord). ⚠ Établi au banc puis sur une session voiture RÉELLE
            # le 2026-08-31 (docs/B49_strategy_review_2026-08.md §4.1) : CE
            # firmware n'exécute AUCUNE décharge remote-EMS — 10 variantes
            # (modes 0/5/6, cibles plant 40001 ± et device 41501 ±, plafonds
            # 40034/40036) laissées à 0 W, même face à un appel de 9,5 kW.
            # La décharge ne suit que la logique propre du plant, contrôle
            # relâché (40029=0). La CHARGE (import) n'est pas concernée.
            # Le Sigenstack B52, lui, décharge en mode 5 : voir
            # self._ess_discharge_mode (options.ess_discharge_mode).
            mode = self._ess_discharge_mode
            self.bus.write_single(self._plant_uid, 40031, mode)
            if mode == 6:
                label = "40031=6, ESS first"
                caveat = (" — ⚠ non suivi par ce firmware (décharge remote-EMS "
                          "ignorée, bench 31/08 : la décharge ne suit que la "
                          "logique propre du plant, contrôle relâché)")
            else:
                label, caveat = f"40031={mode}", ""
            if self._ess_setpoint_limit:
                self.bus.write_sigen_s32(
                    self._plant_uid, 40034, int(round(power_kw * 1000)),
                )
                return f"ESS discharge mode ({label}) ceiling {power_kw:.3f} kW via 40034{caveat}"
            self.bus.write_sigen_s32(
                self._plant_uid, 40001, int(round(-power_kw * 1000))
            )
            return f"ESS discharge mode ({label}) target {power_kw:.3f} kW via 40001{caveat}"
        if command in ("ev_charge", "ev_discharge") and self._ev_power_w(params) == 0:
            return self._ev_pause()
        if command == "ev_charge":
            # DC charger: cap FIRST (41002 is a MAX limit, gain 1000 kW —
            # protocol V2.9; see docs/B49_sigen_modbus.md), then ask for a
            # session. Both halves of that order are deliberate: see
            # _try_start_session().
            power_w = self._ev_power_w(params)
            self.bus.write_sigen_s32(self._uid, 41002, power_w)
            return f"DC charge: max {power_w} W (41002){self._try_start_session()}"
        if command == "ev_discharge":
            # V2G: same shape on the discharge limit (41004, V2.9).
            power_w = self._ev_power_w(params)
            self.bus.write_sigen_s32(self._uid, 41004, power_w)
            return f"DC discharge (V2G): max {power_w} W (41004){self._try_start_session()}"
        if command == "restore":
            return self._restore(str(params.get("control") or ""))
        return super().execute(command, params)

    def _try_start_session(self) -> str:
        """Ask the DC charger to open a session — once per order. Reports,
        never raises.

        Only the first execution of an order sends 41000; the hold's re-sends
        (every ~30 s) rewrite the limit alone. Until 2026-12-11 every re-send
        asked for a session again, so a participant who ended a session with
        the badge, car still plugged in, could see it reopened half a minute
        later without a badge — which is why the 3–4 Dec 2026 smart-charging
        test capped the DC chargers with one-shot 41002 writes from outside
        the EMS. A pause (0 W) or a release re-arms the start.

        41000 means "start". A charger whose session a badge has already
        opened refuses a second start with **exception 4** — measured on B52
        DC 5 on 2026-10-07 with a car plugged in and charging. Until this was
        split out, that exception propagated out of ``ev_charge`` *before*
        41002 was written, so the power limit the operator asked for never
        reached the charger and the whole control looked dead. The limit is
        the point of the command; the session start is a convenience for an
        idle charger, and is written second so the ceiling is already in place
        when charging begins.
        """
        if self._ev_start_sent:
            return ""
        self._ev_start_sent = True      # refused or not: asked once is enough
        try:
            self.bus.write_single(self._uid, 41000, 0)
            return ", session started (41000=0)"
        except modbus.ModbusError as exc:
            log.info("%s: session start refused (%s) — limit applied anyway",
                     self.device.dkey, exc)
            return f", session not started (41000 refused: {exc})"

    def _ev_pause(self) -> str:
        """0 W on the DC charger: both limits at 0, no session start.

        What the slider's 0 means on a control declared `zero: hold`
        (devices.<site>.yaml): neither charge nor V2G — not a release, which
        hands the car the full rated power. No 41000 start: opening a session
        only to cap it at nothing would bypass the badge, and the hold
        re-sends this every ~30 s. Whether a car keeps its session open at
        0 W or ends it is not yet measured (docs/charging_procedure.md §3.4).
        """
        self._ev_start_sent = False
        self.bus.write_sigen_s32(self._uid, 41002, 0)
        self.bus.write_sigen_s32(self._uid, 41004, 0)
        return "DC pause: max 0 W both ways (41002=0, 41004=0)"

    @staticmethod
    def _ev_power_w(params: dict[str, Any]) -> int:
        power_w = params.get("power_w")
        if power_w is None and params.get("power_kw") is not None:
            power_w = float(params["power_kw"]) * 1000.0
        power_w = int(power_w or 0)
        if power_w < 0:
            raise ValueError("power_w must be >= 0")
        return power_w

    def _restore(self, control: str = "") -> str:
        """Release one control (``ess`` / ``ev``) or the whole device.

        ``ess``: disable remote EMS (40029=0) — only touches the plant-level
        ESS path, so an active DC-charger control is unaffected.
        ``ev``: raise the 41002/41004 power limits back to rated (read from
        telemetry 31523/31525) — always, whoever wrote them: a limit outlives
        a Pi restart and can come from outside the EMS (README §9.22). Until
        2026-11-09 only a limit this process had written was raised.
        Legacy note: firmware V2.8 deleted the old dispatch-enable 41500 —
        it is intentionally NOT written anymore (docs/B49_sigen_modbus.md).
        """
        parts: list[str] = []
        do_ess = control in ("", "ess")
        do_ev = control in ("", "ev")
        if do_ess:
            self.bus.write_single(self._plant_uid, 40029, 0)
            parts.append("remote EMS released (40029=0)")
        if do_ev:
            self._ev_start_sent = False
            rated = self._ev_rated_w()
            if rated:
                self.bus.write_sigen_s32(self._uid, 41002, rated[0])
                self.bus.write_sigen_s32(self._uid, 41004, rated[1])
                parts.append(f"DC limits restored to rated ({rated[0]}/{rated[1]} W)")
            else:
                log.warning(
                    "%s: EV rated power unreadable (31523/31525) — 41002/41004 "
                    "limits left in place, raise them manually",
                    self.device.dkey,
                )
                parts.append("DC limits left in place (rated power unreadable)")
        if not parts:
            parts.append("nothing to restore")
        return "Sigen restore: " + "; ".join(parts)

    def release_always(self, control: str) -> bool:
        # The DC limits live in the charger, not in this process.
        return control == "ev"

    def _ev_rated_w(self) -> tuple[int, int] | None:
        """Rated (max) charge/discharge power of the DC charger, in W."""
        try:
            chg = self._read_ro(31523, 2)
            dis = self._read_ro(31525, 2)
            if chg is None or dis is None:
                return None
            # U32, gain 1000 — raw IS watts (field-corrected 2026-08-26:
            # B52 EVDC raw 25000 = 25 kW nameplate; the earlier gain-100
            # guess returned 10× the rated power).
            return (
                int(modbus.sigen_u32(chg)),
                int(modbus.sigen_u32(dis)),
            )
        except Exception:
            log.exception("%s: failed reading EV rated power", self.device.dkey)
            return None
