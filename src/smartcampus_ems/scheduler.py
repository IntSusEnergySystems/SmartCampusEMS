"""When the collector does what: the main loop, the full poll cycle, and the
faster windows of the real-time mode (burst, live).

Part of :class:`smartcampus_ems.collector.Collector`, which owns the state.
"""

from __future__ import annotations

import logging
import signal
import time

from smartcampus_ems.alerts import evaluate_alerts
from smartcampus_ems.config import DeviceConfig
from smartcampus_ems.drivers.base import Driver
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


class SchedulerMixin:
    """Cadence of the full cycle, bursts and live mode."""

    # Real-time mode (docs/realtime.md) is off unless __init__ reads it from
    # the config — whatever builds a collector otherwise gets the old EMS.
    _realtime = False
    _burst_drivers: tuple[tuple[DeviceConfig, Driver], ...] = ()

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
        readings, _ = collect_readings(self._burst_drivers)
        if not readings:
            return
        self._remember_values(readings)
        payload = build_telemetry_payload(self.config.site, readings)
        if not self._deliver_telemetry(payload):
            self._spool.store(payload)

    # ------------------------------------------------------------ main loop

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
