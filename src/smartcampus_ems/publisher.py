"""What the collector sends: telemetry (or its spool), the setpoint mirror, the
catalogue of the site.

Part of :class:`smartcampus_ems.collector.Collector`, which owns the state.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from smartcampus_ems.catalogue import build_catalogue
from smartcampus_ems.commands import utc_now_iso
from smartcampus_ems.transport.base import Transport

log = logging.getLogger(__name__)

# Republish the setpoint mirror at least this often while a strategy runs, so
# the web script console sees fresh logs / timings even when no setpoint moved.
_STRATEGY_MIRROR_S = 30
# A telemetry publish is due when this fraction of the interval has elapsed —
# the slack keeps a 60 s publish aligned with 60 s polls instead of skipping
# every other one because of a few milliseconds of jitter.
_PUBLISH_SLACK = 0.9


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


class PublisherMixin:
    """Telemetry cadence and delivery, spool, setpoint mirror, catalogue."""

    _catalogue_done = False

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

    def _flush_spool(self) -> None:
        for row_id, payload in self._spool.pending():
            if self._deliver_telemetry(payload):
                self._spool.delete(row_id)
            else:
                break

    def _publish_catalogue(self) -> None:
        """Once per start: the registry is only read at the start. Tried again
        with each telemetry until the server has it; never stops the cycle."""
        if self._catalogue_done:
            return
        # A site's own transport may be older than the catalogue.
        publish = getattr(self._mqtt, "publish_catalogue", None)
        try:
            self._catalogue_done = publish is None or publish(
                build_catalogue(self.config, self._driver_map, (self._dayahead, self._household, self._thermostats)))
        except Exception:
            self._catalogue_done = True
            log.exception("Catalogue not published")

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

        if self._thermostats.enabled:
            self._thermostats.decide()          # a setting may just have changed
        rooms = self._thermostats.block()
        core = (snapshot, self._strategy_core(), rooms)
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
        if rooms is not None:
            payload_setpoints["_thermostats"] = rooms       # reserved key, like _strategy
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
        self._write_snapshot()          # a command shows at once in ems-top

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
