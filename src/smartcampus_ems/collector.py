"""The collector: builds the drivers, transports and services of one site and
holds their state. The work is split over the modules it inherits from:

- ``scheduler.py``        main loop, full cycle, burst and live windows
- ``command_handler.py``  commands from the server
- ``publisher.py``        telemetry, spool, setpoint mirror
- ``readings.py``         device reads, health, aggregates (functions)
- ``heartbeat.py``        signs of life: guard relay, systemd
- ``snapshot.py``         the local state file of ``ems-top`` (optional)

Here: construction, MAC → IP follow-up, the site strategy.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Collection
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from smartcampus_ems.alerts import ManualAlertSource
from smartcampus_ems.buses import Bus, join_bus
from smartcampus_ems.command_handler import CommandHandlerMixin
from smartcampus_ems.config import (
    AppConfig,
    DeviceConfig,
    control_items,
    load_config,
)
from smartcampus_ems.drivers import create_driver
from smartcampus_ems.drivers.base import Driver
from smartcampus_ems import arp
from smartcampus_ems.heartbeat import Heartbeat, Watchdog
from smartcampus_ems.override import OverrideManager
from smartcampus_ems.publisher import PublisherMixin
from smartcampus_ems.readings import apply_aggregates  # noqa: F401 — imported from here by the tests
from smartcampus_ems.scheduler import _LIVE_DEFAULT_INTERVAL_S, SchedulerMixin
from smartcampus_ems.setpoint_hold import SetpointHolder
from smartcampus_ems.signals import build_household_service
from smartcampus_ems.signals import build_service as build_signal_service
from smartcampus_ems.snapshot import SnapshotMixin
from smartcampus_ems.spool import Spool
from smartcampus_ems.strategy.api import PricesView, StrategyContext
from smartcampus_ems.strategy.model import PILOT_AUTO, Request
from smartcampus_ems.strategy.pilot import PilotManager
from smartcampus_ems.strategy.registry import build_control_index, describe_index
from smartcampus_ems.strategy.runtime import StrategyRuntime
from smartcampus_ems.thermostats import Thermostats
from smartcampus_ems.transport.local import LocalTransport
from smartcampus_ems.transport.mqtt_transport import MqttTransport
from smartcampus_ems.transport.ssh_transport import SshTransport

log = logging.getLogger(__name__)

# Consecutive all-null polls before re-resolving device MACs (× poll interval,
# so 2 → ~2 min on the default 60 s cycle). Balances quick recovery against
# false triggers during a genuine device reboot / brief outage.
_RESOLVE_AFTER = 2
# ...but never sweep more often than this. The streak above is counted in
# CYCLES, and a strategy may drive the loop at 2 s — without this floor a
# device that is genuinely down would trigger an ARP sweep every few seconds.
_RESOLVE_MIN_GAP_S = 60
# Periodic MAC re-resolve cadence — catches a lease change even when the old IP
# is answered by a different device (silent mis-identity). Cheap: one ARP sweep.
_MAC_REFRESH_S = 300
# Log lines carried in the mirror (the runtime keeps more for the journal).
_MIRROR_LOG_LINES = 30


class Collector(SchedulerMixin, CommandHandlerMixin, PublisherMixin, SnapshotMixin):
    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._running = True
        self._init_drivers(config)

        # Named after the first transport; `transport: local` has no broker.
        self._mqtt: LocalTransport | MqttTransport = (
            LocalTransport(config.site, config.root / "data") if config.transport == "local"
            else MqttTransport(config.site, config.mqtt, realtime=config.realtime))
        self._ssh: SshTransport | None = None
        if config.ssh_fallback.enabled:
            self._ssh = SshTransport(config.site, config.ssh_fallback)
        self._spool = Spool(config.spool.path)
        self._setpoint_hold = SetpointHolder(config.setpoint_refresh_s)
        self._override = OverrideManager(
            config.override_path,
            config.setpoint_refresh_s,
            # Regeneration template — per site (one file per devices.<site>.yaml
            # registry, so a regenerated file never carries another site's dkeys).
            sample_path=config.config_path.parent
            / f"override.sample.{config.site}.yaml",
        )
        self._manual_alerts = ManualAlertSource(config.alerts_path)
        # Last PUBLISHED mirror state, as the (snapshot, strategy core) pair
        # the publish decision compares against — see _apply_override().
        self._last_setpoint: tuple[Any, Any] | None = None
        # Set by the MQTT command handler (web control interface) so the main
        # loop re-reads the override file immediately instead of sleeping to
        # the next poll/refresh deadline (latency ~ms instead of ~30 s).
        self._wake = threading.Event()
        # Telemetry channels the override SoC stop condition watches
        # (devices.*.yaml `control.items[].soc.channel`, v1 `control.soc.channel`),
        # keyed by (dkey, control_id) — each subsystem may watch its own SoC
        # (battery_soc for a battery control, vehicle_soc for an EV control).
        self._soc_channels = self._watched_soc_channels(config)
        # ---- site strategy layer (docs/ems_strategy.md) -------------------
        # Entirely optional: with `strategy.enabled: false` every attribute
        # below stays empty/None and the collector behaves exactly as it did
        # before the feature existed.
        self._control_index = build_control_index(
            config.devices, {d: dr.controls() for d, dr in self._driver_map.items()}
        )
        self._pilot: PilotManager | None = None
        self._strategy: StrategyRuntime | None = None
        self._script_requests: dict[tuple[str, str], Request] = {}
        self._interval = float(config.poll_interval_s)
        self._base_interval = float(config.poll_interval_s)
        self._last_values: dict[str, dict[str, Any]] = {}
        self._value_ts: dict[str, dict[str, float]] = {}
        # Every channel each device has ever published (null included) and the
        # unknown names a script already got warned about — see
        # StrategyContext.read().
        self._known_channels: dict[str, set[str]] = {}
        self._unknown_channels: set[tuple[str, str]] = set()
        self._last_publish = 0.0
        self._last_alert_key: Any = None
        # Applied-setpoint snapshot as of the last telemetry publish; a change
        # forces one immediately even in the middle of a slow publish cadence.
        self._published_setpoint: Any = None
        self._last_setpoint_pub = 0.0
        self._last_slow_warn = 0.0
        self._init_realtime(config)
        if config.strategy.enabled:
            self._init_strategy(config)
        self._init_signals(config)
        self._init_snapshot()
        self._heartbeat = Heartbeat(driver for _, driver in self._drivers)
        self._watchdog = Watchdog()

        self._mqtt.subscribe_commands(self._on_command)
        # Consecutive polls where a device returned only nulls → triggers a
        # MAC->IP re-resolve for DHCP devices that silently moved (see arp.py).
        self._empty_streak: dict[str, int] = {}
        self._last_mac_resolve: float = 0.0
        self._resolve_mac_devices(reason="startup")

    def _init_drivers(self, config: AppConfig) -> None:
        self._drivers: list[tuple[DeviceConfig, Driver]] = []
        self._driver_map: dict[str, Driver] = {}
        buses: list[Bus] = []
        for dev in config.devices:
            if not dev.enabled:
                continue
            try:
                driver = create_driver(dev)
                join_bus(buses, driver)
                self._drivers.append((dev, driver))
                self._driver_map[dev.dkey] = driver
            except Exception:
                log.exception("Failed to create driver for %s", dev.dkey)
        self._init_buses(buses)

    def _init_buses(self, buses: list[Bus]) -> None:
        self._init_reads()
        if len(buses) > 1:
            self._bus_pool = ThreadPoolExecutor(len(buses), thread_name_prefix="bus")
        for bus in buses:
            log.info("Bus %s: %s", bus, ", ".join(d.dkey for d in bus.devices))
        for dev, _ in self._drivers:
            if dev.interval_s and dev.interval_s < self.config.poll_interval_s:
                log.warning("%s: interval_s %.0f is shorter than the %d s poll cycle and has no effect",
                            dev.dkey, dev.interval_s, self.config.poll_interval_s)

    @staticmethod
    def _watched_soc_channels(config: AppConfig) -> dict[tuple[str, str], str]:
        channels: dict[tuple[str, str], str] = {}
        for dev in config.devices:
            if not dev.enabled:
                continue
            for item in control_items(dev.control):
                channel = (item.get("soc") or {}).get("channel")
                cid = str(item.get("id") or "")
                if channel:
                    channels[(dev.dkey, cid)] = str(channel)
        return channels

    def _init_realtime(self, config: AppConfig) -> None:
        # ---- real-time mode (docs/realtime.md) ------------------------------
        # With `realtime: false` (the default) none of this is ever used.
        self._realtime = config.realtime
        self._burst_drivers = [(d, dr) for d, dr in self._drivers if d.burst]
        self._burst_until = 0.0
        self._burst_next = 0.0
        # Live burst (full fast cycle + `_live` mirror block), monotonic deadline.
        self._live_until = 0.0
        self._live_interval = _LIVE_DEFAULT_INTERVAL_S
        self._live_block: dict[str, Any] | None = None
        self._live_pending = False

    def _init_strategy(self, config: AppConfig) -> None:
        self._pilot = PilotManager(config.strategy.pilot_path)
        self._pilot.ensure(sorted(self._control_index))
        self._strategy = StrategyRuntime(
            config.strategy.path,
            timeout_s=config.strategy.timeout_s,
            max_errors=config.strategy.max_errors,
            log_lines=config.strategy.log_lines,
            sample_path=config.config_path.parent / f"strategy.{config.site}.sample.py",
        )
        self._strategy.ensure_file()
        self._strategy.reload(force=True)
        if config.strategy.poll_interval_s:
            self._base_interval = float(config.strategy.poll_interval_s)
        self._interval = self._base_interval
        log.info(
            "Strategy enabled: %s (base interval %.0f s, %d controls: %s)",
            config.strategy.path, self._base_interval, len(self._control_index),
            ", ".join(f"{d}/{c}" if c else d for d, c in sorted(self._control_index)),
        )

    def _init_signals(self, config: AppConfig) -> None:
        # ---- external variables (day-ahead prices, …) ---------------------
        root = config.root
        if str(root) in ("", "."):        # Path() defaults to '.', which is truthy
            root = config.config_path.parent.parent
        self._dayahead = build_signal_service((config.signals or {}).get("dayahead"), root)
        self._household = build_household_service((config.signals or {}).get("household"), root)
        self._thermostats = Thermostats(config.thermostats, root / "data" / "thermostats.yaml")

    def _mac_devices(self) -> list[tuple[DeviceConfig, Driver]]:
        return [(d, dr) for d, dr in self._drivers if d.mac]

    def _resolve_mac_devices(self, *, reason: str) -> None:
        """Batch-resolve every device carrying a `mac` to its current IP.

        One ARP sweep resolves all of them. Called at startup, periodically
        (every ``_MAC_REFRESH_S``) and on failure — so a DHCP shuffle is
        caught even when the old IP is answered by a *different* device (which
        would otherwise be read silently mis-identified).
        """
        devs = self._mac_devices()
        if not devs:
            return
        hint = next((d.ip for d, _ in devs if d.ip and d.ip != "0.0.0.0"), None)
        found = arp.resolve_macs([d.mac for d, _ in devs], hint_ip=hint)
        for dev, driver in devs:
            resolved = found.get(dev.mac.lower())
            if resolved:
                # Once per bus: the other devices behind a gateway follow.
                if driver.bus.update_endpoint(resolved):
                    log.info("ARP %s: %s -> %s (%s)",
                             ", ".join(d.dkey for d in driver.bus.devices), dev.mac, resolved, reason)
            else:
                log.warning("ARP %s: %s did not answer (%s); keeping ip %s",
                            dev.dkey, dev.mac, reason, dev.ip)
        self._last_mac_resolve = time.monotonic()

    def _maybe_re_resolve(
        self, readings: list[dict[str, Any]], skipped: Collection[str] = (),
    ) -> None:
        """Re-resolve device MACs after silent polls OR on a periodic timer.

        Triggered two ways: (a) a device's read() yields only nulls for
        ``_RESOLVE_AFTER`` consecutive cycles (fast path — the device moved to a
        dead IP), and at most every ``_RESOLVE_MIN_GAP_S`` since the streak is
        counted in cycles and the cycle length is now variable; (b) every
        ``_MAC_REFRESH_S`` regardless (slow path — catches a shuffle where the
        old IP is answered by a *different* responsive device, which would
        otherwise be read silently mis-identified).

        ``skipped``: devices not read this cycle, whose streak stays as it is.
        """
        if not self._mac_devices():
            return
        now = time.monotonic()
        periodic_due = (now - self._last_mac_resolve) >= _MAC_REFRESH_S

        present: dict[str, list] = {}
        for r in readings:
            present.setdefault(r["device"], []).append(r["value"])
        any_silent = False
        for dev, _ in self._mac_devices():
            if dev.dkey in skipped:
                continue
            vals = present.get(dev.dkey)
            if vals and all(v is None for v in vals):
                streak = self._empty_streak.get(dev.dkey, 0) + 1
                self._empty_streak[dev.dkey] = streak
                if streak >= _RESOLVE_AFTER:
                    any_silent = True
            else:
                self._empty_streak[dev.dkey] = 0

        if any_silent and (now - self._last_mac_resolve) >= _RESOLVE_MIN_GAP_S:
            for dev, _ in self._mac_devices():
                if self._empty_streak.get(dev.dkey, 0) >= _RESOLVE_AFTER:
                    self._empty_streak[dev.dkey] = 0
            self._resolve_mac_devices(reason="silent reads")
        elif periodic_due:
            self._resolve_mac_devices(reason="periodic")

    # ------------------------------------------------------------- strategy

    def _prices_view(self, now: datetime) -> PricesView:
        slots, updated_at, error, resolution = self._dayahead.snapshot()
        return PricesView(
            slots,
            updated_at=updated_at,
            resolution_min=resolution,
            now=now,
            source=self._dayahead.source if self._dayahead.enabled else "",
            error=error,
        )

    def _remember_values(self, readings: list[dict[str, Any]]) -> None:
        """Keep the last non-null value (and its age) of every channel.

        A strategy reads *last known* values, not "this cycle only": one
        missed Modbus poll should not make a battery SoC vanish mid-decision.
        ``ems.age(device, channel)`` tells the script how stale a value is so
        it can refuse to act on something too old.
        """
        stamp = time.monotonic()
        for r in readings:
            # The channel EXISTS even when it reads null this cycle — that is
            # what tells a typo apart from an unreachable device.
            self._known_channels.setdefault(r["device"], set()).add(r["channel"])
            if r["value"] is None:
                continue
            self._last_values.setdefault(r["device"], {})[r["channel"]] = r["value"]
            self._value_ts.setdefault(r["device"], {})[r["channel"]] = stamp

    def _run_strategy(self) -> None:
        """Run one ``step(ems)`` and keep its requests for the arbiter."""
        if self._strategy is None or self._pilot is None:
            return
        now_local = datetime.now()
        stamp = time.monotonic()
        ages = {
            dkey: {ch: stamp - ts for ch, ts in channels.items()}
            for dkey, channels in self._value_ts.items()
        }
        ctx = StrategyContext(
            site=self.config.site,
            now=now_local,
            readings=self._last_values,
            controls=self._control_index,
            pilot=self._pilot.load(),
            applied=self._override.applied_map(),
            prices=self._prices_view(now_local),
            interval=self._interval,
            interval_bounds=(
                self.config.strategy.min_interval_s,
                self.config.strategy.max_interval_s,
            ),
            reading_ts=ages,
            known=self._known_channels,
            unknown_sink=self._unknown_channels,
            logger=log,
        )
        result = self._strategy.run(ctx)
        self._script_requests = result.requests
        # Declarative cadence: a cycle that does not call set_interval() falls
        # back to the configured base interval, so a fast mode ends by itself.
        wanted = result.interval_request or self._base_interval
        if abs(wanted - self._interval) > 1e-6:
            log.info("Strategy cycle interval: %.0f s -> %.0f s", self._interval, wanted)
            self._interval = wanted

    def _strategy_block(self) -> dict[str, Any] | None:
        """Strategy status published inside the setpoint mirror (or None)."""
        if self._strategy is None or self._pilot is None:
            return None
        # The mirror is republished every ~30 s and UPSERTed into a JSON column;
        # the full 120-line ring would be pure write amplification for a console
        # nobody scrolls that far back in.
        status = self._strategy.status(log_limit=_MIRROR_LOG_LINES)
        pilot = self._pilot.load()
        status["pilot"] = {
            f"{d}/{c}" if c else d: mode for (d, c), mode in sorted(pilot.items())
        }
        status["auto_count"] = sum(1 for mode in pilot.values() if mode == PILOT_AUTO)
        status["interval_s"] = self._interval
        status["base_interval_s"] = self._base_interval
        status["conflicts"] = list(self._override.conflicts)
        status["controls"] = describe_index(self._control_index)
        status["prices"] = self._price_status()
        return status

    def _price_status(self) -> dict[str, Any]:
        slots, updated_at, error, resolution = self._dayahead.snapshot()
        return {
            "enabled": self._dayahead.enabled,
            "source": self._dayahead.source,
            "slots": len(slots),
            "resolution_min": resolution,
            "updated_at": updated_at.strftime("%Y-%m-%dT%H:%M:%S") if updated_at else "",
            "error": error,
        }

    def _strategy_core(self) -> Any:
        """The part of the strategy status that forces an immediate republish
        (everything else — logs, timings — waits for the periodic refresh).

        Deliberately cheap: this runs on every reconciliation tick.
        """
        if self._strategy is None or self._pilot is None:
            return None
        auto = sum(1 for mode in self._pilot.load().values() if mode == PILOT_AUTO)
        return self._strategy.core() + (
            auto,
            tuple(self._override.conflicts),
            self._interval,
        )

    def _strategy_alerts(self) -> list[dict[str, Any]]:
        """Surface strategy trouble on the monitoring pages (ems_alerts).

        Two rules, both always emitted (``ok`` when healthy) so a resolved
        problem clears the banner instead of lingering.
        """
        if self._strategy is None:
            return []
        # core() rather than status(): this runs on every poll and only the
        # first line of the error is shown in a banner.
        state, sha, _errors, last_error = self._strategy.core()
        bad = state in ("error", "suspended", "missing")
        first_line = str(last_error or "").splitlines()
        detail = first_line[0] if first_line else ""
        conflicts = list(self._override.conflicts)
        return [
            {
                "id": "strategy",
                "status": "active" if bad else "ok",
                # Vocabulary of the alert system: warning | error | info
                # (config/alerts.sample.yaml). A suspended strategy has already
                # released the hardware — that is an error, not a warning.
                "severity": "error" if state == "suspended" else "warning",
                "message": (
                    f"Stratégie du site : {state}"
                    + (f" — {detail}" if detail else "")
                ),
                "detail": {"check": "strategy", "state": state, "sha": sha},
            },
            {
                "id": "strategy_conflicts",
                "status": "active" if conflicts else "ok",
                "severity": "warning",
                "message": (
                    f"{len(conflicts)} consigne(s) de la stratégie ignorée(s) "
                    f"(pilotage manuel) : " + " ; ".join(conflicts[:3])
                    if conflicts
                    else "Aucune consigne de la stratégie ignorée"
                ),
                "detail": {"check": "strategy_conflicts", "conflicts": conflicts},
            },
        ]

    def _signal_readings(self) -> list[dict[str, Any]]:
        """External variables published as ordinary telemetry channels."""
        out: list[dict[str, Any]] = []
        for service in (self._dayahead, self._household):
            device = service.publish_device
            if not device:
                continue
            out.extend(
                {"device": device, "channel": channel, "value": value, "unit": unit}
                for channel, value, unit in service.telemetry()
            )
        return out

    def _soc_map(self, readings: list[dict[str, Any]]) -> dict[tuple[str, str], float | None]:
        """Latest SoC per (device, control) for the override stop condition."""
        out: dict[tuple[str, str], float | None] = {}
        for r in readings:
            for (dkey, cid), channel in self._soc_channels.items():
                if r["device"] == dkey and r["channel"] == channel:
                    try:
                        out[(dkey, cid)] = None if r["value"] is None else float(r["value"])
                    except (TypeError, ValueError):
                        out[(dkey, cid)] = None
        return out


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    config = load_config()
    Collector(config).run()


if __name__ == "__main__":
    main()
