"""Manual override file → setpoint hold (the operator control path).

The EMS re-reads ``data/override.yaml`` every cycle and applies the overrides
listed. Edit the file on the Pi (``nano``), from the workstation via
``scripts/sc.py`` (over SSH), or from the web control page.

**Two layers, one reconciliation.** Since the site strategy was added
(``docs/ems_strategy.md``) this module reconciles *two* sources of desired
setpoints: this file (the operator) and the strategy script. Which one applies
is decided per control by :func:`strategy.arbiter.merge` — **manual always
wins**, and a strategy request landing on a control the operator left in manual
mode is dropped and reported. Passing no ``requests``/``pilot``/``controls`` to
:meth:`OverrideManager.sync` (what happens with ``strategy.enabled: false``)
reduces this to exactly the file-only behaviour documented below.

File format (device-keyed YAML; see ``config/override.sample.yaml``).

**Single-control devices** (one controllable subsystem — e.g. the Ambibox
wallbox) keep the original flat form::

    charger:
      mode: charge        # generic mode — each driver maps it to a command
      value: 5000         # watts or percent; omit for value-less modes (e.g. wake)
      target_soc:         # optional SoC stop target (%) — EMS clears when reached
      expires_at:         # local time, e.g. 2026-06-24T10:30:00
      note: ...

**Multi-control devices** (several independent subsystems behind one dkey —
the SMA hybrid inverter has a *battery* and a *PV limit*; the SigenStor has an
*ESS* and a *DC EV charger*) use one nested entry per control::

    inverter:
      battery:
        mode: charge
        value: 1000
        ...
      pv:
        mode: limit
        value: 60
        ...

A legacy flat entry on a multi-control device still works: the control is
resolved by mode word (``limit`` → ``pv``, …), searching the driver's
``controls()`` in declaration order.

**Other kinds of controls** use the same fields: ``mode: on`` or ``mode: off`` for a
switch, ``mode: temperature`` and ``value: 20.5`` for a temperature, the mode word
alone for a choice of modes. ``mode: off`` switches off; ``mode: none`` lets go.

**Exclusive controls:** when ``driver.exclusive_controls()`` is True (SMA:
battery setpoints and the PV manual limit multiplex the same operating-mode
register), applying one control automatically resets the others to ``none``
(``apply_patch`` sibling reset) and a defensive guard in ``_read_desired``
drops any extra active control a hand edit left behind.

**Time convention:** ``expires_at`` is **naive local time** (no timezone
suffix). Compared against the EMS host clock. (DB storage and telemetry
timestamps remain UTC.)

Removing an entry, setting ``mode: none``, or letting ``expires_at`` pass
clears the override → the EMS writes ``restore`` (for that control) once and
returns to the base logic (the site strategy if that control is in ``auto``,
nothing otherwise).

Three interchangeable control paths edit this same file:
``nano`` on the Pi, ``scripts/sc.py`` over SSH, and the web control interface
(MQTT command → ``Collector._on_command``, see docs/ems_control.md). The
strategy is deliberately NOT one of them: it never writes here, so the
operator's file stays the operator's.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from smartcampus_ems.drivers.base import Driver
from smartcampus_ems.setpoint_hold import SetpointHolder
from smartcampus_ems.strategy.arbiter import merge as arbitrate
from smartcampus_ems.strategy.model import (
    KIND_POWER,
    SOURCE_MANUAL,
    SOURCE_SCRIPT,
    ControlInfo,
    Request,
    mode_word,
    setpoint_value,
)

log = logging.getLogger(__name__)

# Hand-edits often omit the space after ':' (e.g. expires_at:2026-06-28T05:00:00).
_OVERRIDE_FIELD_RE = re.compile(
    r"^(\s*(?:mode|value|target_soc|expires_at|note)):(\S)",
    re.MULTILINE,
)

_Entry = dict[str, Any]


def _normalize_override_text(text: str) -> str:
    return _OVERRIDE_FIELD_RE.sub(r"\1: \2", text)


def _yaml_note(note: str) -> str:
    """Render a free-text note as a quoted YAML scalar.

    Notes are operator free text (the web control interface passes whatever
    was typed), so they routinely contain ``:`` — and an unquoted
    ``note: test: something`` makes the whole file unparseable. That does not
    just lose the note: an unreadable override file drops EVERY override for
    EVERY device until someone rewrites it by hand. Quote it always.
    """
    return '"' + note.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _yaml_mode(mode: str) -> str:
    """A mode word, quoted when YAML would read something else (on, off)."""
    return mode if isinstance(yaml.safe_load(mode), str) else f'"{mode}"'


def _entry_lines(
    mode: str,
    value: int | float | None,
    expires_at: str,
    note: str,
    target_soc: int | None = None,
    indent: str = "  ",
) -> list[str]:
    lines = [f"{indent}mode: {_yaml_mode(mode)}"]
    if value is not None:
        lines.append(f"{indent}value: {value}")
    if target_soc is not None:
        lines.append(f"{indent}target_soc: {int(target_soc)}")
    lines.append(f"{indent}expires_at: {expires_at}" if expires_at else f"{indent}expires_at:")
    lines.append(f"{indent}note: {_yaml_note(note)}")
    return lines


def format_override_block(
    device: str,
    mode: str,
    value: int | float | None,
    expires_at: str,
    note: str,
    target_soc: int | None = None,
) -> str:
    """Render one *flat* device block exactly in the documented file format."""
    return "\n".join(
        [f"{device}:"] + _entry_lines(mode, value, expires_at, note, target_soc)
    )


def format_control_block(
    device: str,
    controls: list[str],
    entries: dict[str, _Entry],
) -> str:
    """Render one *nested* device block: one entry per control id.

    ``entries[cid]`` carries ``mode/value/target_soc/expires_at/note`` for each
    control; a control without an entry renders as ``mode: none``.
    """
    lines = [f"{device}:"]
    for cid in controls:
        e = entries.get(cid) or {}
        lines.append(f"  {cid}:")
        lines.extend(
            _entry_lines(
                mode_word(e.get("mode")) or "none",
                e.get("value"),
                str(e.get("expires_at") or ""),
                str(e.get("note") or ""),
                e.get("target_soc"),
                indent="    ",
            )
        )
    return "\n".join(lines)


def patch_override_text(
    text: str,
    device: str,
    mode: str,
    value: int | float | None,
    expires_at: str,
    note: str,
    target_soc: int | None = None,
) -> str:
    """Replace one device block in ``text`` (flat format), keeping every other
    block/comment.

    If the device block is absent (hand-mangled file), the text is returned
    unchanged so the caller can fall back to regenerating from the template.
    """
    block = format_override_block(
        device, mode, value, expires_at, note.replace('"', "'"), target_soc
    )
    return _replace_block(text, device, block)


def _block_pattern(device: str) -> str:
    return rf"(?ms)^{re.escape(device)}:\n.*?(?=^[a-z][a-z0-9_]*:|^# ---|\Z)"


def _has_block(text: str, device: str) -> bool:
    return re.search(_block_pattern(device), text) is not None


def _replace_block(text: str, device: str, block: str) -> str:
    """Swap the whole device block (flat or nested) for ``block``.

    Returns ``text`` unchanged when the device key is absent.
    """
    return re.sub(_block_pattern(device), lambda _: block + "\n", text, count=1)


def _readable(text: str) -> bool:
    """Is it an override file at all: a YAML mapping?"""
    try:
        return isinstance(yaml.safe_load(_normalize_override_text(text)), dict)
    except yaml.YAMLError:
        return False


def _parse_device_entries(text: str, device: str) -> dict[str, _Entry]:
    """Raw per-control entries of ``device`` from the file text.

    Flat form → ``{"": entry}``; nested form → ``{control_id: entry}``.
    Unreadable / absent → ``{}``.
    """
    try:
        raw = yaml.safe_load(_normalize_override_text(text)) or {}
    except yaml.YAMLError:
        return {}
    if not isinstance(raw, dict):
        return {}
    entry = raw.get(device)
    if not isinstance(entry, dict):
        return {}
    if "mode" in entry or not any(isinstance(v, dict) for v in entry.values()):
        return {"": entry}
    return {str(k): v for k, v in entry.items() if isinstance(v, dict)}


class OverrideManager:
    def __init__(
        self,
        path: Path,
        refresh_s: float,
        sample_path: Path | None = None,
    ) -> None:
        self._path = path
        self._refresh_s = refresh_s
        self._sample_path = sample_path
        self._last_read: float | None = None
        # Active holds keyed by (dkey, control_id) — one entry per CONTROL,
        # so a device with several subsystems (SMA battery+PV, Sigen ESS+EV)
        # can hold one override per subsystem simultaneously.
        self._current: dict[tuple[str, str], tuple[str, dict[str, Any]] | None] = {}
        self._meta: dict[tuple[str, str], dict[str, Any]] = {}
        self._soc: dict[tuple[str, str], float | None] = {}
        # Manual layer, cached between file reads (the file is re-read at most
        # every `refresh_s`, but sync() runs far more often — see sync()).
        self._manual: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
        self._manual_meta: dict[tuple[str, str], dict[str, Any]] = {}
        # Who produced each applied setpoint ("manual" / "script") and which
        # pilot mode each control is in — published in the setpoint mirror.
        self._source: dict[tuple[str, str], str] = {}
        self._pilot: dict[tuple[str, str], str] = {}
        # Strategy requests dropped because their control is in manual mode.
        self.conflicts: list[str] = []
        # Ordered control ids per dkey, captured from the drivers during the
        # last parse — lets apply_patch() render nested blocks outside sync().
        self._device_controls: dict[str, list[str]] = {}
        # Explicit releases asked for since the last sync(), restored even if
        # nothing is held here (Driver.release_always). Filled from the MQTT
        # thread, drained on the main loop — hence the lock.
        self._releases: set[tuple[str, str]] = set()
        self._releases_lock = threading.Lock()

    def request_release(self, device: str, control: str) -> None:
        """Mark one control as explicitly released by the operator.

        The next :meth:`sync` restores it even when this process holds
        nothing on it, if its driver asks for that (``release_always``).
        Without this a release is a no-op whenever ``want == have == None``:
        after a Pi restart, an override that expired while the EMS was down,
        or a limit written from outside the EMS — README §9.22.
        """
        with self._releases_lock:
            self._releases.add((device, control))

    def invalidate(self) -> None:
        """Force the next ``sync()`` to re-read the file immediately.

        Called after an external edit (web control interface / sc.py) so the
        new override applies within milliseconds instead of at the next
        ~30 s file read.
        """
        self._last_read = None

    def apply_patch(
        self,
        device: str,
        mode: str,
        value: int | float | None,
        expires_at: str,
        note: str,
        target_soc: int | None = None,
        control: str = "",
        controls: list[str] | None = None,
        reset: list[str] | None = None,
    ) -> str:
        """Patch one control block in the live file (atomic tmp + rename).

        ``controls`` is the device's ordered control-id list from
        ``driver.controls()``: ``None`` or ``[""]`` → flat single-control
        format (legacy devices); otherwise the nested per-control format.
        ``reset`` lists sibling controls to force back to ``mode: none``
        (exclusive devices — SMA battery/pv). Keeps all other blocks and
        comments as-is (unlike ``sc.py``, which regenerates the whole file
        from the template). A device without a block gets one at the end: the
        setpoints of the others stay. Only a missing or unreadable file is
        regenerated from the commented template (all devices ``mode: none``).
        Returns the new file content.
        """
        text = ""
        if self._path.is_file():
            try:
                text = self._path.read_text(encoding="utf-8")
            except OSError as exc:
                log.warning("Override file %s unreadable: %s", self._path, exc)

        if not _has_block(text, device):
            if not _readable(text):
                if self._sample_path is None or not self._sample_path.is_file():
                    raise FileNotFoundError(f"override template not found ({self._sample_path})")
                text = self._sample_path.read_text(encoding="utf-8")
                log.info("Override file regenerated from template (missing or unreadable)")
            if not _has_block(text, device):
                text = f"{text.rstrip()}\n\n{device}:\n"      # filled in below

        multi = bool(controls) and list(controls) != [""]
        patched = self._patch_text(
            text, device, mode, value, expires_at, note, target_soc,
            control, controls, reset, multi,
        )
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(patched, encoding="utf-8")
        os.replace(tmp, self._path)
        return patched

    def _patch_text(
        self,
        text: str,
        device: str,
        mode: str,
        value: int | float | None,
        expires_at: str,
        note: str,
        target_soc: int | None,
        control: str,
        controls: list[str] | None,
        reset: list[str] | None,
        multi: bool,
    ) -> str:
        note = note.replace('"', "'")
        if not multi:
            block = format_override_block(device, mode, value, expires_at, note, target_soc)
            return _replace_block(text, device, block)
        entries = _parse_device_entries(text, device)
        entries.pop("", None)  # legacy flat residue is superseded by the patch
        patched_entry: _Entry = {
            "mode": mode,
            "value": value,
            "expires_at": expires_at,
            "note": note,
            "target_soc": target_soc,
        }
        for cid in list(entries):
            if cid not in (controls or []):
                entries.pop(cid, None)  # control no longer offered by the driver
        entries[control] = patched_entry
        for cid in reset or []:
            if cid != control:
                entries[cid] = {
                    "mode": "none",
                    "value": None,
                    "expires_at": "",
                    "note": "relâché (contrôles exclusifs)",
                    "target_soc": None,
                }
        block = format_control_block(device, list(controls or []), entries)
        return _replace_block(text, device, block)

    def sync(
        self,
        driver_map: dict[str, Driver],
        holder: SetpointHolder,
        *,
        now: datetime | None = None,
        soc: dict[tuple[str, str], float | None] | None = None,
        requests: dict[tuple[str, str], Request] | None = None,
        pilot: dict[tuple[str, str], str] | None = None,
        controls: dict[tuple[str, str], ControlInfo] | None = None,
    ) -> dict[str, Any]:
        """Reconcile active holds with the override file; return a snapshot of
        the currently-applied overrides (for MQTT publish / display).

        ``soc`` carries the latest SoC readings per (dkey, control) — each
        control watches its own channel (battery_soc vs vehicle_soc, …);
        an override carrying a ``target_soc`` is auto-cleared once that SoC
        reaches it (charge: >=, discharge: <=).

        ``requests`` / ``pilot`` / ``controls`` bring in the **site strategy**
        layer (docs/ems_strategy.md). They are optional: with none of them the
        method behaves exactly as before — the manual override file is the
        only input. When they are given, :func:`strategy.arbiter.merge`
        decides per control, and **manual always wins**.
        """
        # Store the fresh SoC BEFORE the read throttle can short-circuit.
        # Only _poll_once() passes a soc map (once per poll_interval_s); the
        # main loop calls sync() with soc=None far more often — every
        # hold-refresh tick, i.e. every 2 s while an Ambibox hold is active.
        # Those frequent no-soc calls keep resetting _last_read, so the
        # throttle almost always fires on the one call that *does* carry SoC.
        # Returning early first therefore threw the real reading away and left
        # _apply_soc_stop() working off a stale (or never-set) value.
        if soc is not None:
            self._soc = dict(soc)

        # The FILE is re-read at most every `refresh_s` (unchanged), but the
        # reconciliation below now runs on every call: a strategy request may
        # arrive between two file reads and must not wait for the throttle.
        # With no strategy layer this is a no-op — `want == have` for every
        # control, so not a single Modbus write is issued.
        if self._last_read is None or time.monotonic() - self._last_read >= self._refresh_s:
            self._last_read = time.monotonic()
            self._manual, self._manual_meta = self._read_desired(
                now or datetime.now(), driver_map
            )

        if pilot is not None:
            self._pilot = dict(pilot)

        desired, meta, source, conflicts = arbitrate(
            self._manual,
            self._manual_meta,
            requests or {},
            self._pilot,
            controls or {},
        )
        self.conflicts = conflicts
        self._meta = meta
        self._source = source
        self._apply_soc_stop(desired, meta, source)

        with self._releases_lock:
            releases, self._releases = self._releases, set()

        for dkey, driver in driver_map.items():
            for cid in driver.controls():
                key = (dkey, cid)
                want = desired.get(key)
                have = self._current.get(key)
                if want == have:
                    if want is None and key in releases and driver.release_always(cid):
                        try:
                            result = driver.execute("restore", {"control": cid})
                            log.info("Release on %s/%s with nothing held: %s", dkey, cid, result)
                        except Exception:
                            log.exception("Release restore failed on %s/%s", dkey, cid)
                    continue
                if want is None:
                    holder.deactivate(key)
                    try:
                        driver.execute("restore", {"control": cid})
                    except Exception:
                        log.exception("Override restore failed on %s/%s", dkey, cid)
                    log.info("Override cleared on %s/%s", dkey, cid)
                else:
                    command, params = want
                    if driver.supports(command):
                        holder.activate(key, command, params)
                        log.info("Override applied on %s/%s: %s %s", dkey, cid, command, params)
                    else:
                        log.warning("Override %s not supported by %s", command, dkey)
                self._current[key] = want

        return self.snapshot()

    def _read_desired(
        self, now: datetime, driver_map: dict[str, Driver]
    ) -> tuple[
        dict[tuple[str, str], tuple[str, dict[str, Any]]],
        dict[tuple[str, str], dict[str, Any]],
    ]:
        """Parse the file → (desired holds, per-control display metadata),
        both keyed by (dkey, control_id)."""
        if not self._path.is_file():
            return {}, {}
        try:
            text = _normalize_override_text(self._path.read_text(encoding="utf-8"))
            raw = yaml.safe_load(text) or {}
        except (yaml.YAMLError, OSError) as exc:
            log.warning("Override file %s unreadable: %s", self._path, exc)
            return {}, {}
        if not isinstance(raw, dict):
            return {}, {}

        out: dict[tuple[str, str], tuple[str, dict[str, Any]]] = {}
        meta: dict[tuple[str, str], dict[str, Any]] = {}
        for dkey, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            driver = driver_map.get(str(dkey))
            if driver is None:
                log.warning("Override %s: unknown device (not in registry)", dkey)
                continue
            controls_spec = driver.controls()
            if not controls_spec:
                continue
            self._device_controls[str(dkey)] = list(controls_spec)

            # Collect the raw sub-entries of this device: one for a flat
            # (legacy) block — control resolved by mode word — or one per
            # nested control key.
            sub_entries: list[tuple[str, dict[str, Any]]] = []
            if "mode" in entry:
                word = mode_word(entry.get("mode"))
                cid = next(
                    (c for c, spec in controls_spec.items() if word in spec["modes"]),
                    None,
                )
                if word not in ("", "none", "null") and cid is None:
                    log.warning("Override %s: mode %r not supported", dkey, word)
                    continue
                if cid is not None:
                    sub_entries.append((cid, entry))
            else:
                for cid, sub in entry.items():
                    if not isinstance(sub, dict):
                        continue
                    if str(cid) not in controls_spec:
                        log.warning(
                            "Override %s: unknown control %r (known: %s)",
                            dkey, cid, list(controls_spec),
                        )
                        continue
                    sub_entries.append((str(cid), sub))

            for cid, sub in sub_entries:
                mode = mode_word(sub.get("mode"))
                if mode in ("", "none", "null"):
                    continue
                mapping = controls_spec[cid]["modes"].get(mode)
                if mapping is None:
                    log.warning("Override %s/%s: mode %r not supported", dkey, cid, mode)
                    continue
                expires_at = str(sub.get("expires_at") or "").strip()
                if self._expired(expires_at, now):
                    continue
                command, param_key = mapping
                if param_key is None:
                    params: dict[str, Any] = {}
                else:
                    try:
                        kind = controls_spec[cid].get("kind") or KIND_POWER
                        params = {param_key: setpoint_value(kind, sub["value"])}
                    except (KeyError, TypeError, ValueError, OverflowError):
                        log.warning(
                            "Override %s/%s: missing/invalid value for %s", dkey, cid, mode
                        )
                        continue
                key = (str(dkey), cid)
                out[key] = (command, params)
                target_soc = sub.get("target_soc")
                if target_soc not in (None, ""):
                    try:
                        target_soc = int(target_soc)
                    except (TypeError, ValueError):
                        log.warning("Override %s: invalid target_soc %r", dkey, target_soc)
                        target_soc = None
                    else:
                        if not 0 <= target_soc <= 100:
                            log.warning(
                                "Override %s: target_soc %r out of range", dkey, target_soc
                            )
                            target_soc = None
                else:
                    target_soc = None
                meta[key] = {
                    "mode": mode,
                    "expires_at": expires_at,
                    "note": str(sub.get("note") or "").strip(),
                    "target_soc": target_soc or "",
                }

            # Exclusive devices (SMA): a hand-edited file may carry several
            # active controls — keep the first in driver declaration order,
            # drop the rest (the hardware multiplexes one operating-mode
            # register; the patch path prevents this in the first place).
            if driver.exclusive_controls():
                active = [c for c in controls_spec if (str(dkey), c) in out]
                for c in active[1:]:
                    log.warning(
                        "Override %s: controls %s are exclusive — dropping %r "
                        "(kept %r)",
                        dkey, active, c, active[0],
                    )
                    out.pop((str(dkey), c), None)
                    meta.pop((str(dkey), c), None)

        return out, meta

    def _apply_soc_stop(
        self,
        desired: dict[tuple[str, str], tuple[str, dict[str, Any]]],
        meta: dict[tuple[str, str], dict[str, Any]],
        source: dict[tuple[str, str], str] | None = None,
    ) -> None:
        """Auto-clear setpoints whose ``target_soc`` has been reached.

        The SoC stop condition is EMS-side (the devices expose no SoC-target
        register): while charging, clear when SoC >= target; while
        discharging, clear when SoC <= target. Controls without a usable SoC
        reading are skipped — the hold then simply runs to ``expires_at``.

        Manual entries are cleared by **patching the override file** (so the
        operator sees the stop in the file and in the web UI). Strategy
        entries are only dropped for this cycle: the script owns its own
        decision and will simply not ask again — writing into the operator's
        file for a script decision would blur the two layers.
        """
        source = source or {}
        for key in list(desired):
            dkey, cid = key
            m = meta.get(key) or {}
            target = m.get("target_soc")
            mode = m.get("mode")
            if not target or mode not in ("charge", "discharge"):
                continue
            soc = self._soc.get(key)
            if soc is None:
                continue
            reached = soc >= float(target) if mode == "charge" else soc <= float(target)
            if not reached:
                continue
            if source.get(key) == SOURCE_SCRIPT:
                desired.pop(key, None)
                log.info(
                    "Strategy setpoint dropped on %s/%s: SoC cible %s %% atteint (%.0f %%)",
                    dkey, cid, target, soc,
                )
                continue
            note = f"SoC cible {target} % atteint ({soc:.0f} %) — override auto-clear"
            try:
                self.apply_patch(
                    dkey,
                    "none",
                    None,
                    "",
                    note,
                    control=cid,
                    controls=self._device_controls.get(dkey),
                )
            except Exception:
                log.exception("SoC stop patch failed on %s/%s", dkey, cid)
                continue
            desired.pop(key, None)
            # Drop it from the cached manual layer too, otherwise the entry is
            # re-proposed (and re-patched) on every call until the next file
            # read — up to `refresh_s` of pointless writes.
            self._manual.pop(key, None)
            self._manual_meta.pop(key, None)
            m.update(mode="none", target_soc="")
            log.info("Override auto-cleared on %s/%s: %s", dkey, cid, note)

    @staticmethod
    def _expired(expires_at: Any, now_local: datetime) -> bool:
        text = str(expires_at or "").strip()
        if not text:
            return False
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            log.warning("Override expires_at unparseable: %r", expires_at)
            return False
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)  # site-local naive; ignore any suffix
        return now_local >= dt

    def applied_map(self) -> dict[tuple[str, str], dict[str, Any]]:
        """Currently applied setpoints keyed by (dkey, control) — handed to the
        strategy so a script can read what is actually in force."""
        out: dict[tuple[str, str], dict[str, Any]] = {}
        for key, ov in self._current.items():
            if not ov:
                continue
            command, params = ov
            out[key] = {
                "command": command,
                "params": dict(params),
                "source": self._source.get(key, SOURCE_MANUAL),
            }
        return out

    def snapshot(self) -> dict[str, Any]:
        """Active overrides as ``{dkey: {control_id: entry}}`` — the web UI
        and the ``ems_setpoint`` mirror consume this shape."""
        snap: dict[str, Any] = {}
        for (dkey, cid), ov in self._current.items():
            if not ov:
                continue
            command, params = ov
            entry: dict[str, Any] = {"command": command, "params": params, "control": cid}
            meta = self._meta.get((dkey, cid))
            if meta:
                # Display metadata (expires_at / note / target_soc) for the
                # web control UI.
                entry["expires_at"] = meta["expires_at"]
                entry["note"] = meta["note"]
                # The GENERIC mode word (charge / discharge / limit …) next to
                # the driver-level command. The control page reasons in mode
                # words — they are what the YAML sliders declare — so without
                # this it could not tell a charge setpoint from a discharge one
                # and the « Maintenant » slider never parked on the active
                # override. Kept alongside `command` for older consumers.
                if meta.get("mode"):
                    entry["mode"] = meta["mode"]
                if meta.get("target_soc"):
                    entry["target_soc"] = meta["target_soc"]
            src = self._source.get((dkey, cid), SOURCE_MANUAL)
            if src != SOURCE_MANUAL:
                # Only stamped when it is NOT the historical manual path, so a
                # pre-strategy consumer sees exactly the payload it used to.
                entry["source"] = src
            snap.setdefault(dkey, {})[cid] = entry
        return snap
