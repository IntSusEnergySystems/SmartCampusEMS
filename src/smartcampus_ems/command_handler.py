"""Commands from the server: setpoints, pilot switch, ``_ems`` site verbs.

Part of :class:`smartcampus_ems.collector.Collector`, which owns the state.
Runs on the MQTT thread: it edits files and flags and wakes the main loop, it
never talks to a device.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from typing import Any

from smartcampus_ems.commands import utc_now_iso
from smartcampus_ems.drivers.base import Driver
from smartcampus_ems.scheduler import (
    _BURST_DEFAULT_S,
    _BURST_INTERVAL_S,
    _BURST_MAX_S,
    _LIVE_DEFAULT_INTERVAL_S,
    _LIVE_DEFAULT_S,
    _LIVE_MAX_INTERVAL_S,
    _LIVE_MAX_S,
    _LIVE_MIN_INTERVAL_S,
)
from smartcampus_ems.strategy.model import KIND_POWER, KIND_TEMPERATURE, setpoint_value
from smartcampus_ems.strategy.runtime import sha256

log = logging.getLogger(__name__)

# Reserved `device` value of the command queue for site-level (non-device)
# commands: the strategy script upload/fetch/reload/status verbs.
EMS_PSEUDO_DEVICE = "_ems"


class CommandRefused(Exception):
    """A command that cannot be applied; the text is the operator's feedback."""


def _resolve_control(
    device: str, mode: str, params: dict[str, Any], controls_spec: dict[str, Any]
) -> str:
    """Target control: explicit params.control, else the sole control, else by
    mode word (unique owner required)."""
    control = str(params.get("control") or "").strip().lower()
    if control and control not in controls_spec:
        raise CommandRefused(
            f"device {device!r} has no control {control!r} (known: {list(controls_spec)})"
        )
    if control:
        return control
    if len(controls_spec) == 1:
        return next(iter(controls_spec))
    owners = [c for c, spec in controls_spec.items() if mode in spec["modes"]]
    if len(owners) > 1:
        raise CommandRefused(
            f"mode {mode!r} is ambiguous on {device!r} (controls: "
            f"{owners}) — specify one via params.control"
        )
    if not owners and mode == "none":
        raise CommandRefused(
            f"device {device!r} has several controls — specify "
            f"one of {list(controls_spec)} via params.control to clear"
        )
    if not owners:
        raise CommandRefused(f"device {device!r} does not support mode {mode!r}")
    return owners[0]


def _parse_value(
    device: str, control: str, mode: str, params: dict[str, Any], controls_spec: dict[str, Any]
) -> int | float | None:
    if mode == "none":
        return None
    mapping = controls_spec[control]["modes"].get(mode)
    if mapping is None:
        log.warning("Command rejected on %s/%s: unsupported mode %r", device, control, mode)
        raise CommandRefused(f"control {control!r} of {device!r} does not support mode {mode!r}")
    if mapping[1] is None:
        return None
    kind = controls_spec[control].get("kind") or KIND_POWER
    try:
        value = setpoint_value(kind, params.get("value"))
    except (TypeError, ValueError, OverflowError):
        what = "a number" if kind == KIND_TEMPERATURE else "an integer value"
        raise CommandRefused(f"mode {mode!r} requires {what}") from None
    if value < 0 and kind != KIND_TEMPERATURE:
        raise CommandRefused("value must be >= 0")
    return value


def _parse_target_soc(params: dict[str, Any]) -> int | None:
    if params.get("target_soc") in (None, ""):
        return None
    try:
        target_soc = int(params["target_soc"])
    except (TypeError, ValueError):
        raise CommandRefused("target_soc must be an integer (%)") from None
    if not 0 <= target_soc <= 100:
        raise CommandRefused("target_soc must be 0..100 %")
    return target_soc


def _parse_expiry(params: dict[str, Any]) -> str:
    """``duration_s`` → naive local end time, or "" for no end."""
    if params.get("duration_s") is None:
        return ""
    try:
        seconds = int(params["duration_s"])
    except (TypeError, ValueError):
        raise CommandRefused("duration_s must be an integer (seconds)") from None
    if seconds <= 0:
        return ""
    return (datetime.now() + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S")


class CommandHandlerMixin:
    """MQTT command → override file, pilot file, strategy script or burst."""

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

        try:
            control = _resolve_control(device, mode, params, controls_spec)
            value = _parse_value(device, control, mode, params, controls_spec)
            target_soc = _parse_target_soc(params)
            expires_at = _parse_expiry(params)
        except CommandRefused as exc:
            feedback("failed", str(exc))
            return
        note = str(params.get("note") or "").strip()[:80]
        if not note:
            note = mode if value is None else f"{mode} {value}"
        self._patch_and_apply(
            cmd_id, device, driver, control, mode, value, target_soc, expires_at, note, feedback
        )

    def _patch_and_apply(
        self,
        cmd_id: int,
        device: str,
        driver: Driver,
        control: str,
        mode: str,
        value: int | float | None,
        target_soc: int | None,
        expires_at: str,
        note: str,
        feedback: Any,
    ) -> None:
        """Write a validated command to the override file and wake the loop."""
        controls_spec = driver.controls()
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
        ``thermostats``    season or setpoints of the room thermostats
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
        if mode == "thermostats":
            self._on_thermostats(params, feedback)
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

    def _on_thermostats(self, params: dict[str, Any], feedback: Any) -> None:
        """``_ems``/``thermostats``: the season, or the setpoints of a room."""
        if not self._thermostats.enabled:
            feedback("failed", "aucun thermostat sur ce site")
            return
        try:
            done = self._thermostats.settings.change(params)
        except (OSError, ValueError) as exc:
            feedback("failed", str(exc))
            return
        self._wake.set()                        # decided again at once
        feedback("done", done)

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
        remaining = self._extend_live(params)
        log.info(
            "Live burst %s: full cycle every %.0f s until +%.0f s",
            params.get("reason") or "?", self._live_interval, remaining,
        )
        self._wake.set()
        feedback(
            "done",
            f"mode rapide : tout le site toutes les {self._live_interval:.0f} s "
            f"pendant {remaining:.0f} s",
        )

    def _extend_live(self, params: dict[str, Any]) -> float:
        """Open or extend the fast window, within its bounds; returns the seconds left."""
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
        return self._live_until - now
