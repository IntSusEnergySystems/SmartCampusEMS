"""When the collector does what: the main loop, the full poll cycle, and the
faster windows of the real-time mode (burst, live).

Part of :class:`smartcampus_ems.collector.Collector`, which owns the state.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from concurrent.futures import Executor
from typing import Any

from smartcampus_ems.alerts import evaluate_alerts
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver
from smartcampus_ems.heartbeat import Heartbeat, Watchdog
from smartcampus_ems.publisher import build_telemetry_payload
from smartcampus_ems.readings import apply_aggregates, collect_readings, device_health

log = logging.getLogger(__name__)

# Minimum gap between two "cycle slower than the interval" warnings — a fast
# strategy cadence on a slow device would otherwise log on every cycle.
_SLOW_WARN_GAP_S = 60
# Burst (real-time mode, docs/realtime.md): after a command on a `burst: true`
# device, or a `_ems`/`burst` request (an OCPP session start/stop on one of
# them), those devices — and only those — are read every _BURST_INTERVAL_S for
# a bounded window, so the effect shows on the pages in seconds instead of at
# the next 60 s cycle. The full cycle and everything else keep their cadence.
_BURST_INTERVAL_S = 10.0
_BURST_DEFAULT_S = 120.0
_BURST_MAX_S = 600.0
# Live burst (real-time mode, `_ems`/`burst` with ``params.full``) — asked for
# by the overview pages (/control<site>/overview.html, docs/ems_overview.md): the FULL cycle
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
# Gap between two summaries of the read times in the journal.
_READ_STATS_EVERY_S = 3600.0
# A cycle may start slightly early or late: a device with `interval_s: 300` is
# read by the cycle at 299.8 s, not by the next one.
_INTERVAL_MARGIN_S = 0.5


class SchedulerMixin:
    """Cadence of the full cycle, bursts and live mode."""

    # Real-time mode (docs/realtime.md) is off unless __init__ reads it from
    # the config — whatever builds a collector otherwise gets the old EMS.
    _realtime = False
    _burst_drivers: tuple[tuple[DeviceConfig, Driver], ...] = ()
    # One worker per bus; None (a single bus): everything on the main thread.
    _bus_pool: Executor | None = None
    # Nothing to beat, nobody to tell, unless __init__ finds otherwise.
    _heartbeat = Heartbeat()
    _watchdog = Watchdog({})

    def _live_active(self) -> bool:
        return time.monotonic() < self._live_until

    def _cycle_interval(self) -> float:
        """Length of the current full cycle: the strategy's (or configured)
        interval, shortened while a live burst runs."""
        if self._live_active():
            return min(self._interval, self._live_interval)
        return self._interval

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
        readings, _ = self._read_devices(self._burst_drivers)
        if not readings:
            return
        self._remember_values(readings)
        self._snapshot_after_burst(readings)
        payload = build_telemetry_payload(self.config.site, readings)
        if not self._deliver_telemetry(payload):
            self._spool.store(payload)

    # --------------------------------------------------------- device reads

    def _init_reads(self) -> None:
        # Devices with `interval_s`: when they were last read, and what they said.
        self._read_at: dict[str, float] = {}
        self._held: dict[str, tuple[list[dict[str, Any]], bool]] = {}
        # Read times since the last summary: cycles, seconds, longest, one-by-one seconds.
        self._read_stats = [0, 0.0, 0.0, 0.0]
        self._read_stats_at = time.monotonic()
        self._bus_seconds: dict[str, float] = {}         # last read of each bus

    def _read_devices(
        self, drivers: Any, bus_seconds: dict[str, float] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, bool]]:
        now = time.monotonic()
        readings, polled = collect_readings(drivers, self._bus_pool, bus_seconds)
        for device, _ in drivers:
            if device.interval_s and device.enabled:
                self._read_at[device.dkey] = now
                self._held[device.dkey] = (
                    [r for r in readings if r["device"] == device.dkey], polled[device.dkey])
        return readings, polled

    def _read_due(self, device: DeviceConfig) -> bool:
        last = self._read_at.get(device.dkey)
        if not device.interval_s or last is None:
            return True
        return time.monotonic() - last >= device.interval_s - _INTERVAL_MARGIN_S

    def _read_cycle(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, bool], set[str]]:
        """Read the devices that are due and compute the aggregates.

        Returns the readings to publish, the last readings of the devices
        skipped this time (`interval_s`), the health of all, and the skipped
        dkeys. The aggregates and the health use the last known readings of a
        skipped device; its own channels are not published again.
        """
        due = [(d, dr) for d, dr in self._drivers if self._read_due(d)]
        skipped = {d.dkey for d, _ in self._drivers} - {d.dkey for d, _ in due}
        bus_seconds: dict[str, float] = {}
        started = time.monotonic()
        fresh, polled = self._read_devices(due, bus_seconds)
        self._note_read_time(time.monotonic() - started, bus_seconds)
        self._bus_seconds.update(bus_seconds)
        held: list[dict[str, Any]] = []
        for dkey in sorted(skipped):
            rows, polled[dkey] = self._held[dkey]
            held.extend(rows)
        n = len(fresh)
        every = apply_aggregates(fresh + held, self.config.aggregates)
        return every[:n] + every[n + len(held):], held, polled, skipped

    def _note_read_time(self, seconds: float, bus_seconds: dict[str, float]) -> None:
        """Hourly summary: how long the reads take, and what they would take
        one bus after the other."""
        stats = self._read_stats
        stats[0] += 1
        stats[1] += seconds
        stats[2] = max(stats[2], seconds)
        stats[3] += sum(bus_seconds.values())
        now = time.monotonic()
        if now - self._read_stats_at < _READ_STATS_EVERY_S:
            return
        log.info(
            "Device reads: %d cycles, %.1f s on average, longest %.1f s "
            "(one bus after the other: %.1f s); last cycle: %s",
            stats[0], stats[1] / stats[0], stats[2], stats[3] / stats[0],
            ", ".join(f"{bus} {s:.1f} s" for bus, s in bus_seconds.items()),
        )
        self._read_stats, self._read_stats_at = [0, 0.0, 0.0, 0.0], now

    # ------------------------------------------------------------ main loop

    def _poll_once(self) -> None:
        started = time.monotonic()
        readings, held, polled, skipped = self._read_cycle()
        readings.extend(self._signal_readings())
        readings.extend(self._thermostats.update(readings + held))
        self._remember_values(readings)
        if self._live_active():
            self._live_block = self._live_snapshot(readings + held)
            self._live_pending = True
        # Decide the strategy's setpoints from the readings just taken, then
        # arbitrate with the manual layer and apply (auto-clear on SoC target).
        self._run_strategy()
        self._apply_override(self._soc_map(readings + held))
        self._setpoint_hold.refresh_due(self._driver_map)
        self._maybe_re_resolve(readings, skipped)
        health = device_health(self.config, self._driver_map, polled)
        labels = {d.dkey: (d.label or d.dkey) for d in self.config.devices if d.enabled}
        enabled = [d.dkey for d in self.config.devices if d.enabled]
        alerts = evaluate_alerts(
            self.config.alerts, health, enabled_dkeys=enabled, labels=labels
        )
        alerts.extend(self._manual_alerts.active())
        alerts.extend(self._strategy_alerts())
        alerts.extend(self._thermostats.alerts())
        alerts.extend(self._heartbeat.alerts())
        duration = time.monotonic() - started
        self._snapshot_after_cycle(readings, health, alerts, duration)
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
            self._publish_catalogue()
        else:
            self._spool.store(payload)
            log.warning("Telemetry spooled (%d pending)", self._spool.count())

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self._handle_signal)
        signal.signal(signal.SIGINT, self._handle_signal)

        self._start_services()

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
                self._heartbeat.cycle_ok = True
            except Exception:
                self._heartbeat.cycle_ok = False
                log.exception("Poll cycle error")
            self._give_signs_of_life()      # here too: slow cycles may leave no pause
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
                self._give_signs_of_life()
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
                waits = [remaining_poll, self._setpoint_hold.next_sleep_s(self._driver_map),
                         self._heartbeat.wait_s(), self._watchdog.wait_s()]
                if self._realtime:
                    waits.append(self._burst_wait_s())
                chunk = min(w for w in waits if w is not None)
                if chunk <= 0:
                    continue
                # Interruptible sleep: an MQTT control command sets the wake
                # event → applied within ~ms (web control interface).
                if self._wake.wait(chunk):
                    self._wake.clear()

        self._stop_services()

    def _give_signs_of_life(self) -> None:
        self._watchdog.feed()
        self._heartbeat.tend()

    def _start_services(self) -> None:
        self._mqtt.connect()
        if self._ssh:
            self._ssh.connect()
        self._dayahead.start()
        self._household.start()
        if self._fast_requests:
            self._fast_requests.start()

    def _stop_services(self) -> None:
        if self._fast_requests:
            self._fast_requests.stop()
        self._dayahead.stop()
        self._household.stop()
        self._mqtt.disconnect()
        if self._ssh:
            self._ssh.disconnect()
        self._spool.close()
        if self._bus_pool:
            self._bus_pool.shutdown()
        self._remove_snapshot()

    def _handle_signal(self, signum: int, frame: object) -> None:
        log.info("Received signal %s, shutting down", signum)
        self._running = False
        # Wake the loop, or it stops only at the end of its sleep (up to a
        # cycle). From a thread: this handler may have interrupted the main
        # thread inside the event itself, whose lock is not reentrant.
        threading.Thread(target=self._wake.set, daemon=True).start()
