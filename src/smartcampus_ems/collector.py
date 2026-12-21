"""Main collector loop — poll devices, publish telemetry, handle commands."""

from __future__ import annotations

import json
import logging
import signal
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from smartcampus_ems.alerts import ManualAlertSource, evaluate_alerts
from smartcampus_ems.commands import utc_now_iso
from smartcampus_ems.config import (
    AggregateConfig,
    AppConfig,
    DeviceConfig,
    control_items,
    load_config,
)
from smartcampus_ems.drivers import create_driver
from smartcampus_ems.drivers.base import Driver
from smartcampus_ems import arp
from smartcampus_ems.override import OverrideManager
from smartcampus_ems.setpoint_hold import SetpointHolder
from smartcampus_ems.signals import build_household_service
from smartcampus_ems.signals import build_service as build_signal_service
from smartcampus_ems.spool import Spool
from smartcampus_ems.strategy.api import PricesView, StrategyContext
from smartcampus_ems.strategy.model import PILOT_AUTO, Request
from smartcampus_ems.strategy.pilot import PilotManager
from smartcampus_ems.strategy.registry import build_control_index, describe_index
from smartcampus_ems.strategy.runtime import StrategyRuntime, sha256
from smartcampus_ems.transport.base import Transport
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
# Republish the setpoint mirror at least this often while a strategy runs, so
# the web script console sees fresh logs / timings even when no setpoint moved.
_STRATEGY_MIRROR_S = 30
# Log lines carried in the mirror (the runtime keeps more for the journal).
_MIRROR_LOG_LINES = 30
# A telemetry publish is due when this fraction of the interval has elapsed —
# the slack keeps a 60 s publish aligned with 60 s polls instead of skipping
# every other one because of a few milliseconds of jitter.
_PUBLISH_SLACK = 0.9
# Minimum gap between two "cycle slower than the interval" warnings — a fast
# strategy cadence on a slow device would otherwise log on every cycle.
_SLOW_WARN_GAP_S = 60
# Reserved `device` value of the command queue for site-level (non-device)
# commands: the strategy script upload/fetch/reload/status verbs.
EMS_PSEUDO_DEVICE = "_ems"
# Burst (real-time mode, docs/realtime.md): after a command on a `burst: true`
# device, or a `_ems`/`burst` request (an OCPP session start/stop on one of
# them), those devices — and only those — are read every _BURST_INTERVAL_S for
# a bounded window, so the effect shows on the pages in seconds instead of at
# the next 60 s cycle. The full cycle and everything else keep their cadence.
_BURST_INTERVAL_S = 10.0
_BURST_DEFAULT_S = 120.0
_BURST_MAX_S = 600.0
# Live burst (real-time mode, `_ems`/`burst` with ``params.full``) — asked for
# by the overview pages (/controlb49/overview.html, docs/ems_overview.md): the FULL cycle
# (every device, aggregates, the strategy) runs every `interval_s` for a
# bounded window, and a compact snapshot of each cycle's readings rides the
# setpoint mirror under the reserved `_live` key — ONE UPSERTed row on the
# server, so the database grows no faster than without it. Telemetry keeps
# its own cadence (telemetry_interval_s).
_LIVE_DEFAULT_S = 300.0
_LIVE_MAX_S = 900.0
_LIVE_DEFAULT_INTERVAL_S = 5.0
_LIVE_MIN_INTERVAL_S = 3.0
_LIVE_MAX_INTERVAL_S = 30.0


def _engagement_key(snapshot: Any) -> Any:
    """What of the applied-setpoint set forces an immediate telemetry publish.

    A control engaging, releasing or changing mode (or source) is worth a
    publish right away — a plot would otherwise show a step out of nowhere.
    A *value* change is not: a self-consumption strategy retunes its setpoint
    every few seconds, and publishing telemetry on each retune would multiply
    the database write rate. The value itself rides the setpoint mirror at
    once anyway.
    """
    if not isinstance(snapshot, dict):
        return snapshot
    key = []
    for dkey in sorted(snapshot):
        controls = snapshot[dkey]
        if not isinstance(controls, dict):
            continue
        for cid in sorted(controls):
            entry = controls[cid]
            if isinstance(entry, dict):
                key.append((dkey, cid, entry.get("command"), entry.get("mode"), entry.get("source")))
    return tuple(key)


def build_telemetry_payload(
    site: str,
    readings: list[dict[str, Any]],
    alerts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "site": site,
        "ts": utc_now_iso(),
        "readings": readings,
    }
    if alerts is not None:
        payload["alerts"] = alerts
    return payload


def collect_readings(
    drivers: list[tuple[DeviceConfig, Driver]],
) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    """Poll every enabled driver.

    Returns ``(readings, health)`` where ``health[dkey]`` is True iff the
    device answered this cycle. Used by the YAML alert rules.
    """
    out: list[dict[str, Any]] = []
    health: dict[str, bool] = {}
    for device, driver in drivers:
        if not device.enabled:
            continue
        try:
            rows = driver.read()
        except Exception:
            log.exception("Unexpected error reading %s", device.dkey)
            health[device.dkey] = False
            continue
        for channel, value, unit in rows:
            out.append(
                {
                    "device": device.dkey,
                    "channel": channel,
                    "value": value,
                    "unit": unit,
                }
            )
        flag = driver.reachable()
        if flag is None:
            flag = any(value is not None for _, value, _ in rows)
        health[device.dkey] = bool(flag)
    return out, health


def device_health(
    config: AppConfig,
    driver_map: dict[str, Driver],
    polled: dict[str, bool],
) -> dict[str, bool]:
    """Reachability for every *enabled* config device, including those whose
    driver failed to start (counted unreachable)."""
    health: dict[str, bool] = {}
    for dev in config.devices:
        if not dev.enabled:
            continue
        if dev.dkey not in driver_map:
            health[dev.dkey] = False
        else:
            health[dev.dkey] = bool(polled.get(dev.dkey, False))
    return health


def apply_aggregates(
    readings: list[dict[str, Any]], aggregates: list[AggregateConfig]
) -> list[dict[str, Any]]:
    """Inject cross-device derived channels (e.g. eniris_b52.charger_dc = Σ DC chargers).

    Aggregates are evaluated in file order and may reference the output of
    earlier aggregates (chained sums — e.g. ``building_demand`` builds on the
    ``grid`` / ``pv`` / ``battery`` / ``charger_dc`` aggregates), so order in
    the YAML matters.

    Per-source options (see AggregateSource):
      - ``sign``: ±1 coefficient (subtraction for residual computations).
      - ``required: true``: a missing source nulls the whole aggregate — for
        essential inputs where absent ≠ 0 (the TGBT meters feeding ``grid``).

    Otherwise the previous semantics hold: sources that produced no reading
    this cycle (device disabled / unreadable) are treated as absent, not zero
    — the aggregate is emitted as long as at least one source has a value, so
    a single dropped device does not zero out the total (PV over tripped
    inverters); if NO source has a value, null is published so ``ems_latest``
    does not keep a stale total.
    """
    if not aggregates:
        return readings
    index: dict[tuple[str, str], Any] = {}
    for r in readings:
        index[(r["device"], r["channel"])] = r["value"]
    for agg in aggregates:
        if agg.compute != "sum":
            continue
        if not agg.sources:
            continue
        total = 0.0
        any_val = False
        missing_required = False
        for src in agg.sources:
            v = index.get((src.device, src.channel))
            if v is None:
                if src.required:
                    missing_required = True
                continue
            try:
                total += float(v) * src.sign
            except (TypeError, ValueError):
                continue
            any_val = True
        value: float | None = None if (missing_required or not any_val) else total
        readings.append(
            {
                "device": agg.target_device,
                "channel": agg.target_channel,
                "value": value,
                "unit": agg.unit,
            }
        )
        # Update the index so later aggregates can chain on this result
        # (a null result is seen as "missing" by required downstream terms).
        index[(agg.target_device, agg.target_channel)] = value
    return readings


class Collector:
    # Real-time mode (docs/realtime.md) is off unless __init__ reads it from
    # the config — whatever builds a collector otherwise gets the old EMS.
    _realtime = False
    _burst_drivers: tuple[tuple[DeviceConfig, Driver], ...] = ()

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._running = True
        self._drivers: list[tuple[DeviceConfig, Driver]] = []
        self._driver_map: dict[str, Driver] = {}
        for dev in config.devices:
            if not dev.enabled:
                continue
            try:
                driver = create_driver(dev)
                self._drivers.append((dev, driver))
                self._driver_map[dev.dkey] = driver
            except Exception:
                log.exception("Failed to create driver for %s", dev.dkey)

        self._mqtt = MqttTransport(config.site, config.mqtt, realtime=config.realtime)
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
        self._soc_channels: dict[tuple[str, str], str] = {}
        for dev in config.devices:
            if not dev.enabled:
                continue
            for item in control_items(dev.control):
                channel = (item.get("soc") or {}).get("channel")
                cid = str(item.get("id") or "")
                if channel:
                    self._soc_channels[(dev.dkey, cid)] = str(channel)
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
        if config.strategy.enabled:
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

        # ---- external variables (day-ahead prices, …) ---------------------
        root = config.root
        if str(root) in ("", "."):        # Path() defaults to '.', which is truthy
            root = config.config_path.parent.parent
        self._dayahead = build_signal_service((config.signals or {}).get("dayahead"), root)
        self._household = build_household_service((config.signals or {}).get("household"), root)

        self._mqtt.subscribe_commands(self._on_command)
        # Consecutive polls where a device returned only nulls → triggers a
        # MAC->IP re-resolve for DHCP devices that silently moved (see arp.py).
        self._empty_streak: dict[str, int] = {}
        self._last_mac_resolve: float = 0.0
        self._resolve_mac_devices(reason="startup")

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
                if driver.update_endpoint(resolved):
                    log.info("ARP %s: %s -> %s (%s)", dev.dkey, dev.mac, resolved, reason)
            else:
                log.warning("ARP %s: %s did not answer (%s); keeping ip %s",
                            dev.dkey, dev.mac, reason, dev.ip)
        self._last_mac_resolve = time.monotonic()

    def _maybe_re_resolve(self, readings: list[dict[str, Any]]) -> None:
        """Re-resolve device MACs after silent polls OR on a periodic timer.

        Triggered two ways: (a) a device's read() yields only nulls for
        ``_RESOLVE_AFTER`` consecutive cycles (fast path — the device moved to a
        dead IP), and at most every ``_RESOLVE_MIN_GAP_S`` since the streak is
        counted in cycles and the cycle length is now variable; (b) every
        ``_MAC_REFRESH_S`` regardless (slow path — catches a shuffle where the
        old IP is answered by a *different* responsive device, which would
        otherwise be read silently mis-identified).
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

    def _transports(self) -> list[Transport]:
        transports: list[Transport] = [self._mqtt]
        if self._ssh is not None:
            transports.append(self._ssh)
        return transports

    def _deliver_telemetry(self, payload: dict[str, Any]) -> bool:
        if self._mqtt.publish_telemetry(payload):
            return True
        if self._ssh and self._ssh.connected and self._ssh.publish_telemetry(payload):
            return True
        return False

    def _apply_override(self, soc: dict[str, float | None] | None = None) -> None:
        """Reconcile the desired setpoints → setpoint hold; publish on change.

        The desired set is the manual override file **merged** with the site
        strategy's requests (``strategy/arbiter.py``, manual always wins). With
        the strategy disabled the extra arguments are empty and this is the
        original file-only reconciliation.
        """
        try:
            snapshot = self._override.sync(
                self._driver_map,
                self._setpoint_hold,
                soc=soc,
                requests=self._script_requests,
                pilot=self._pilot.load() if self._pilot else None,
                controls=self._control_index,
            )
        except Exception:
            log.exception("Override sync error")
            return

        core = (snapshot, self._strategy_core())
        now = time.monotonic()
        running = self._strategy is not None and self._pilot is not None
        # The mirror is republished on any change, and — while a strategy runs
        # — at least every _STRATEGY_MIRROR_S so the web script console keeps
        # showing fresh logs and timings without a dedicated channel.
        due = running and (now - self._last_setpoint_pub) >= _STRATEGY_MIRROR_S
        live = self._live_pending
        if core == self._last_setpoint and not due and not live:
            return
        # Only now is the full block worth building: it copies the log ring and
        # the control index, and this method runs on every reconciliation tick.
        strategy_block = self._strategy_block()
        payload_setpoints: dict[str, Any] = dict(snapshot)
        if strategy_block is not None:
            # Reserved key (leading underscore, never a dkey) so the strategy
            # status rides the EXISTING mirror — no new topic, no bridge change,
            # no migration. Consumers skip keys starting with "_".
            payload_setpoints["_strategy"] = strategy_block
        if self._live_block is not None and self._live_active():
            # Reserved key, like _strategy: the readings of the last fast
            # cycle for the overview pages (live burst) — never stored as rows.
            payload_setpoints["_live"] = self._live_block
        if self._mqtt.publish_setpoint(
            {"site": self.config.site, "ts": utc_now_iso(), "setpoints": payload_setpoints}
        ):
            # Commit only on success: if MQTT is not connected yet (startup)
            # or momentarily down, the next sync republishes — the mirror is
            # retained, so consumers always get the last applied state.
            self._last_setpoint = core
            self._last_setpoint_pub = now
            self._live_pending = False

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

    def _on_command(self, payload: dict[str, Any]) -> None:
        """Web control command → patch the override file + force an immediate
        re-read (see docs/ems_control.md).

        Runs on the paho MQTT thread. Only touches the override file, the
        read-throttle timestamp and the wake event — all Modbus writes stay
        on the main loop thread.

        Payload (published by the server bridge from the ``ems_commands``
        queue): ``{"id", "device", "command": "<override mode word>",
        "params": {"value", "target_soc", "duration_s", "note",
        "control": "<control id>"}}`` — ``command: "none"`` restores the
        control. The mode words are the generic ones from the override file
        (charge / discharge / limit / wake / charger_on / …), NOT the
        low-level driver command names. ``params.control`` selects the
        subsystem on multi-control devices (SMA battery/pv, Sigen ess/ev);
        when omitted it is resolved from the mode word, or the device's sole
        control.
        """
        cmd_id = payload.get("id")
        if not isinstance(cmd_id, int):
            cmd_id = 0  # manual mosquitto_pub test — feedback will be ignored
        device = str(payload.get("device") or "")
        mode = str(payload.get("command") or "").strip().lower()
        params = payload.get("params")
        if not isinstance(params, dict):
            params = {}

        def feedback(status: str, result: str) -> None:
            self._mqtt.publish_feedback(
                {"id": cmd_id, "ts": utc_now_iso(), "status": status, "result": result}
            )

        # Site-level pseudo-device: script upload / fetch / reload / status.
        # It rides the SAME ems_commands queue as every other command, so the
        # web editor needs no new transport and gets the audit trail and the
        # done/failed feedback for free (docs/ems_strategy.md § transport).
        if device == EMS_PSEUDO_DEVICE:
            self._on_ems_command(mode, params, feedback)
            return

        driver = self._driver_map.get(device)
        if driver is None:
            log.warning("Command rejected: unknown device %r", device)
            feedback("failed", f"unknown device {device!r}")
            return
        controls_spec = driver.controls()
        if not controls_spec:
            feedback("failed", f"device {device!r} is read-only")
            return

        # `pilot` is not a setpoint: it changes WHO may drive the control
        # (operator vs site strategy). Handled before mode resolution.
        if mode == "pilot":
            self._set_pilot(device, params, controls_spec, feedback)
            return

        # Resolve the target control: explicit params.control, else the sole
        # control, else by mode word (unique owner required).
        control = str(params.get("control") or "").strip().lower()
        if control and control not in controls_spec:
            feedback(
                "failed",
                f"device {device!r} has no control {control!r} (known: {list(controls_spec)})",
            )
            return
        if not control:
            if len(controls_spec) == 1:
                control = next(iter(controls_spec))
            else:
                owners = [
                    c for c, spec in controls_spec.items() if mode in spec["modes"]
                ]
                if len(owners) > 1:
                    feedback(
                        "failed",
                        f"mode {mode!r} is ambiguous on {device!r} (controls: "
                        f"{owners}) — specify one via params.control",
                    )
                    return
                if not owners:
                    if mode == "none":
                        feedback(
                            "failed",
                            f"device {device!r} has several controls — specify "
                            f"one of {list(controls_spec)} via params.control to clear",
                        )
                    else:
                        feedback(
                            "failed",
                            f"device {device!r} does not support mode {mode!r}",
                        )
                    return
                control = owners[0]

        value: int | None = None
        if mode != "none":
            mapping = controls_spec[control]["modes"].get(mode)
            if mapping is None:
                log.warning(
                    "Command rejected on %s/%s: unsupported mode %r", device, control, mode
                )
                feedback(
                    "failed",
                    f"control {control!r} of {device!r} does not support mode {mode!r}",
                )
                return
            param_key = mapping[1]
            if param_key is not None:
                try:
                    value = int(params.get("value"))
                except (TypeError, ValueError):
                    feedback("failed", f"mode {mode!r} requires an integer value")
                    return
                if value < 0:
                    feedback("failed", "value must be >= 0")
                    return

        target_soc: int | None = None
        if params.get("target_soc") not in (None, ""):
            try:
                target_soc = int(params["target_soc"])
            except (TypeError, ValueError):
                feedback("failed", "target_soc must be an integer (%)")
                return
            if not 0 <= target_soc <= 100:
                feedback("failed", "target_soc must be 0..100 %")
                return

        expires_at = ""
        if params.get("duration_s") is not None:
            try:
                seconds = int(params["duration_s"])
            except (TypeError, ValueError):
                feedback("failed", "duration_s must be an integer (seconds)")
                return
            if seconds > 0:
                expires_at = (datetime.now() + timedelta(seconds=seconds)).strftime(
                    "%Y-%m-%dT%H:%M:%S"
                )

        note = str(params.get("note") or "").strip()[:80]
        if not note:
            note = mode if value is None else f"{mode} {value}"

        # Exclusive devices (SMA battery/pv share the WMod register): applying
        # one control releases its siblings in the same patch.
        reset = (
            [c for c in controls_spec if c != control]
            if driver.exclusive_controls()
            else None
        )

        try:
            self._override.apply_patch(
                device,
                mode,
                value,
                expires_at,
                note,
                target_soc,
                control=control,
                controls=list(controls_spec),
                reset=reset,
            )
        except Exception as exc:
            log.exception("Override patch failed on %s", device)
            feedback("failed", f"override patch failed: {exc}")
            return

        if mode == "none":
            self._override.request_release(device, control)
        # Force the main loop to re-read the file right now (not in ~30 s).
        self._override.invalidate()
        self._wake.set()
        log.info(
            "Command %s on %s/%s: override patched (%s%s%s), applying immediately",
            cmd_id, device, control, mode, f" {value}" if value is not None else "",
            f" target_soc={target_soc}" if target_soc is not None else "",
        )
        # Real-time mode: watch the device answer the command.
        if self._realtime and any(d.dkey == device for d, _ in self._burst_drivers):
            self._start_burst(_BURST_DEFAULT_S, f"command {device}/{control} {mode}")
        feedback(
            "done",
            f"override patched: {device}/{control} {mode}"
            + (f" {value}" if value is not None else ""),
        )

    # ---------------------------------------------------- strategy commands

    def _set_pilot(
        self,
        device: str,
        params: dict[str, Any],
        controls_spec: dict[str, Any],
        feedback: Any,
    ) -> None:
        """``pilot`` command → who drives one control (manual | auto).

        Switching mode also clears that control's **manual** override entry:
        coming back from ``auto`` must not silently resurrect a setpoint the
        operator typed an hour earlier, and handing a control to the script
        while a manual setpoint is active would leave a stale entry in the
        file. Either way the control ends up released, then driven by whoever
        now owns it.
        """
        if self._pilot is None:
            feedback("failed", "la stratégie du site est désactivée (strategy.enabled)")
            return
        control = str(params.get("control") or "").strip().lower()
        if not control and len(controls_spec) == 1:
            control = next(iter(controls_spec))
        if control not in controls_spec:
            feedback(
                "failed",
                f"device {device!r} has no control {control!r} "
                f"(known: {list(controls_spec)})",
            )
            return
        wanted = str(params.get("pilot") or params.get("value") or "").strip().lower()
        if wanted not in ("manual", "auto"):
            feedback("failed", "params.pilot must be 'manual' or 'auto'")
            return
        if (device, control) not in self._control_index:
            feedback(
                "failed",
                f"{device}/{control} is not exposed to the strategy "
                "(missing control: block in the device YAML?)",
            )
            return
        try:
            applied = self._pilot.set(device, control, wanted)
        except OSError as exc:
            log.exception("Pilot file write failed")
            feedback("failed", f"écriture du fichier pilote impossible: {exc}")
            return
        try:
            self._override.apply_patch(
                device, "none", None, "",
                f"pilotage → {applied}",
                control=control,
                controls=list(controls_spec),
            )
        except Exception:
            log.exception("Override clear on pilot switch failed for %s/%s", device, control)
        self._override.invalidate()
        self._script_requests.pop((device, control), None)
        self._wake.set()
        log.info("Pilot mode of %s/%s set to %s", device, control, applied)
        feedback("done", f"pilotage {device}/{control} → {applied}")

    def _on_ems_command(self, mode: str, params: dict[str, Any], feedback: Any) -> None:
        """Site-level commands (device ``_ems``) — the strategy script verbs.

        ``script_put``     install a new script (validated before writing)
        ``script_get``     return the live script text (result field)
        ``script_reload``  re-read the file / clear a suspension
        ``script_status``  return the runtime status as JSON
        ``burst``          real-time mode only: poll the `burst: true` devices
                           fast for ``params.seconds`` (docs/realtime.md)
        """
        if mode == "burst" and self._realtime and params.get("full"):
            self._on_live_burst(params, feedback)
            return
        if mode == "burst" and self._realtime:
            if not self._burst_drivers:
                feedback("failed", "aucun appareil `burst: true` sur ce site")
                return
            try:
                seconds = float(params.get("seconds") or _BURST_DEFAULT_S)
            except (TypeError, ValueError):
                seconds = _BURST_DEFAULT_S
            seconds = max(_BURST_INTERVAL_S, min(_BURST_MAX_S, seconds))
            reason = str(params.get("reason") or "burst")
            self._start_burst(seconds, f"{reason} ({params.get('charge_box_id') or '?'})")
            feedback(
                "done",
                f"rafale : {len(self._burst_drivers)} appareil(s) toutes les "
                f"{_BURST_INTERVAL_S:.0f} s pendant {seconds:.0f} s",
            )
            return
        if self._strategy is None:
            feedback("failed", "la stratégie du site est désactivée (strategy.enabled)")
            return
        if mode == "script_put":
            body = params.get("body")
            if not isinstance(body, str) or not body.strip():
                feedback("failed", "params.body (le script) est requis")
                return
            expected = str(params.get("sha256") or "")
            if expected and sha256(body) != expected:
                feedback("failed", "sha256 ne correspond pas — transfert corrompu")
                return
            ok, message = self._strategy.install(body)
            self._script_requests = {}
            self._wake.set()
            feedback("done" if ok else "failed", message or "script installé")
            return
        if mode == "script_get":
            text = self._strategy.source()
            if not text:
                feedback("failed", f"aucun script sur l'EMS ({self._strategy.path})")
                return
            feedback("done", json.dumps({"body": text, "sha256": self._strategy.sha}))
            return
        if mode == "script_reload":
            ok, message = self._strategy.resume()
            self._script_requests = {}
            self._wake.set()
            feedback("done" if ok else "failed", message or "script rechargé")
            return
        if mode == "script_status":
            block = self._strategy_block() or {}
            feedback("done", json.dumps(block)[:60000])
            return
        feedback("failed", f"unknown site command {mode!r}")

    # ------------------------------------------- live burst (real-time mode)

    def _on_live_burst(self, params: dict[str, Any], feedback: Any) -> None:
        """``_ems``/``burst`` with ``params.full`` — the overview pages' fast mode.

        ``seconds``    window length (extends a running one; ≤ 900 s)
        ``interval_s`` full-cycle period inside the window (3–30 s)
        ``stop``       end the window now (the toggle switched off)
        """
        if params.get("stop"):
            was = self._live_active()
            self._live_until = 0.0
            self._live_block = None
            self._live_pending = was          # republish the mirror without _live
            self._wake.set()
            log.info("Live burst stopped (%s)", params.get("reason") or "?")
            feedback("done", "mode rapide arrêté")
            return
        try:
            seconds = float(params.get("seconds") or _LIVE_DEFAULT_S)
        except (TypeError, ValueError):
            seconds = _LIVE_DEFAULT_S
        try:
            interval = float(params.get("interval_s") or _LIVE_DEFAULT_INTERVAL_S)
        except (TypeError, ValueError):
            interval = _LIVE_DEFAULT_INTERVAL_S
        seconds = max(_BURST_INTERVAL_S, min(_LIVE_MAX_S, seconds))
        self._live_interval = max(_LIVE_MIN_INTERVAL_S, min(_LIVE_MAX_INTERVAL_S, interval))
        now = time.monotonic()
        self._live_until = max(self._live_until, now + seconds)
        log.info(
            "Live burst %s: full cycle every %.0f s until +%.0f s",
            params.get("reason") or "?", self._live_interval, self._live_until - now,
        )
        self._wake.set()
        feedback(
            "done",
            f"mode rapide : tout le site toutes les {self._live_interval:.0f} s "
            f"pendant {self._live_until - now:.0f} s",
        )

    def _live_active(self) -> bool:
        return time.monotonic() < self._live_until

    def _cycle_interval(self) -> float:
        """Length of the current full cycle: the strategy's (or configured)
        interval, shortened while a live burst runs."""
        if self._live_active():
            return min(self._interval, self._live_interval)
        return self._interval

    def _live_snapshot(self, readings: list[dict[str, Any]]) -> dict[str, Any]:
        """This cycle's numeric readings as ``{device: {channel: value}}``."""
        values: dict[str, dict[str, float]] = {}
        for r in readings:
            v = r.get("value")
            if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            values.setdefault(str(r["device"]), {})[str(r["channel"])] = round(float(v), 2)
        remaining = max(0.0, self._live_until - time.monotonic())
        until = datetime.now(timezone.utc) + timedelta(seconds=remaining)
        return {
            "ts": utc_now_iso(),
            "until": until.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "interval_s": self._live_interval,
            "values": values,
        }

    def _flush_spool(self) -> None:
        for row_id, payload in self._spool.pending():
            if self._deliver_telemetry(payload):
                self._spool.delete(row_id)
            else:
                break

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

    def _publish_due(self, alerts: list[dict[str, Any]]) -> bool:
        """Should this cycle's telemetry be published?

        Polling and publishing are **decoupled**: a strategy may drive the loop
        at 2 s to react quickly, which must not multiply the MQTT traffic and
        the `ems_readings` write rate by 30. Telemetry therefore goes out on
        its own cadence (``telemetry_interval_s``, default = the configured
        ``poll_interval_s``), plus immediately whenever something *changed*
        that an operator would want to see at once: an alert appearing or
        clearing, or the applied setpoint set moving.

        With the default configuration (60 s polls, no strategy) this returns
        True on every cycle — i.e. exactly the previous behaviour.
        """
        interval = self.config.telemetry_interval_s
        if interval is None:
            interval = float(self.config.poll_interval_s)
        now = time.monotonic()
        alert_key = tuple(sorted((a.get("id"), a.get("status")) for a in alerts))
        # Compare against the state as of the LAST publish, not the last cycle:
        # a change must survive until it is actually sent, otherwise a
        # transient would be noticed and then silently dropped.
        setpoint_key = _engagement_key(self._last_setpoint[0] if self._last_setpoint else None)
        due = now - self._last_publish >= interval * _PUBLISH_SLACK
        changed = alert_key != self._last_alert_key or setpoint_key != self._published_setpoint
        if not (due or changed):
            return False
        self._last_alert_key = alert_key
        self._published_setpoint = setpoint_key
        return True

    # ------------------------------------------------- burst (real-time mode)

    def _start_burst(self, seconds: float, reason: str) -> None:
        """Open (or extend) the fast window. Safe from the MQTT thread: two
        float stores and the wake event; the reads stay on the main loop."""
        now = time.monotonic()
        was_active = now < self._burst_until
        self._burst_until = max(self._burst_until, now + seconds)
        if not was_active:
            self._burst_next = now
        log.info(
            "Burst %s: %d device(s) every %.0f s until +%.0f s",
            reason, len(self._burst_drivers), _BURST_INTERVAL_S, self._burst_until - now,
        )
        self._wake.set()

    def _burst_wait_s(self) -> float | None:
        """Seconds until the next burst read, or None when no burst runs."""
        now = time.monotonic()
        if now >= self._burst_until:
            return None
        return max(0.0, self._burst_next - now)

    def _burst_tick(self) -> None:
        """Read and publish the burst devices when their turn has come.

        A partial cycle: only the `burst: true` devices, published as they
        are. Aggregates, alerts, the strategy and the MAC sweep are the full
        cycle's job — a payload without `alerts` leaves them as they are.
        """
        wait = self._burst_wait_s()
        if wait is None or wait > 0:
            return
        self._burst_next = time.monotonic() + _BURST_INTERVAL_S
        readings, _ = collect_readings(self._burst_drivers)
        if not readings:
            return
        self._remember_values(readings)
        payload = build_telemetry_payload(self.config.site, readings)
        if not self._deliver_telemetry(payload):
            self._spool.store(payload)

    def _poll_once(self) -> None:
        started = time.monotonic()
        readings, polled = collect_readings(self._drivers)
        readings = apply_aggregates(readings, self.config.aggregates)
        readings.extend(self._signal_readings())
        self._remember_values(readings)
        if self._live_active():
            self._live_block = self._live_snapshot(readings)
            self._live_pending = True
        # Decide the strategy's setpoints from the readings just taken, then
        # arbitrate with the manual layer and apply (auto-clear on SoC target).
        self._run_strategy()
        self._apply_override(self._soc_map(readings))
        self._setpoint_hold.refresh_due(self._driver_map)
        self._maybe_re_resolve(readings)
        health = device_health(self.config, self._driver_map, polled)
        labels = {d.dkey: (d.label or d.dkey) for d in self.config.devices if d.enabled}
        enabled = [d.dkey for d in self.config.devices if d.enabled]
        alerts = evaluate_alerts(
            self.config.alerts, health, enabled_dkeys=enabled, labels=labels
        )
        alerts.extend(self._manual_alerts.active())
        alerts.extend(self._strategy_alerts())
        duration = time.monotonic() - started
        now = time.monotonic()
        if duration > self._cycle_interval() and (now - self._last_slow_warn) >= _SLOW_WARN_GAP_S:
            self._last_slow_warn = now
            log.warning(
                "Poll cycle took %.1f s, longer than the %.0f s interval — "
                "the loop is running back-to-back", duration, self._cycle_interval(),
            )
        if not self._publish_due(alerts):
            return
        self._last_publish = time.monotonic()
        payload = build_telemetry_payload(self.config.site, readings, alerts)
        if self._deliver_telemetry(payload):
            self._flush_spool()
        else:
            self._spool.store(payload)
            log.warning("Telemetry spooled (%d pending)", self._spool.count())

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

        self._mqtt.connect()
        if self._ssh:
            self._ssh.connect()
        self._dayahead.start()
        self._household.start()

        log.info(
            "Collector started site=%s interval=%ss devices=%d override=%s strategy=%s",
            self.config.site,
            self._interval,
            len(self._drivers),
            self._override._path,
            self.config.strategy.path if self._strategy else "off",
        )

        while self._running:
            started = time.monotonic()
            try:
                self._poll_once()
            except Exception:
                log.exception("Poll cycle error")
            # The interval is read AFTER the cycle: a strategy that called
            # ems.set_interval() this cycle takes effect on the very next
            # sleep (see docs/ems_strategy.md § cadence). It is re-read on
            # every wake-up too, so a live burst requested mid-sleep shortens
            # the current wait instead of waiting out the old interval.
            if self._realtime:
                # The full cycle just read the burst devices too.
                self._burst_next = time.monotonic() + _BURST_INTERVAL_S
            while self._running and time.monotonic() < started + self._cycle_interval():
                deadline = started + self._cycle_interval()
                self._apply_override()
                self._setpoint_hold.refresh_due(self._driver_map)
                if self._realtime:
                    try:
                        self._burst_tick()
                    except Exception:
                        log.exception("Burst read error")
                remaining_poll = deadline - time.monotonic()
                if remaining_poll <= 0:
                    break
                nxt = self._setpoint_hold.next_sleep_s(self._driver_map)
                if self._realtime:
                    burst = self._burst_wait_s()
                    if burst is not None:
                        nxt = burst if nxt is None else min(nxt, burst)
                chunk = remaining_poll if nxt is None else min(nxt, remaining_poll)
                if chunk <= 0:
                    continue
                # Interruptible sleep: an MQTT control command sets the wake
                # event → applied within ~ms (web control interface).
                if self._wake.wait(chunk):
                    self._wake.clear()

        self._dayahead.stop()
        self._household.stop()
        self._mqtt.disconnect()
        if self._ssh:
            self._ssh.disconnect()
        self._spool.close()

    def _handle_signal(self, signum: int, frame: object) -> None:
        log.info("Received signal %s, shutting down", signum)
        self._running = False


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    config = load_config()
    Collector(config).run()


if __name__ == "__main__":
    main()
