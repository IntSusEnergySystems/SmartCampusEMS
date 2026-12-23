"""Pilot mode — *who* is allowed to drive each control.

Every control (a device's controllable subsystem: SMA ``battery`` / ``pv``,
Sigen ``ess`` / ``ev``, Ambibox sole control) is in exactly one of two modes:

``manual``  (default)   the operator drives it: the override file / web sliders
                        apply, exactly as before this feature existed. A
                        setpoint requested by the site strategy is **ignored**
                        and a warning is issued.
``auto``                the site strategy script drives it: the manual handles
                        of the web interface are greyed out and the override
                        file entry for that control is ignored.

The map lives in its own tiny file (``data/pilot.yaml``) rather than inside
``override.yaml`` on purpose:

* ``override.yaml`` keeps its exact pre-existing meaning (*what* the setpoint
  is), so ``sc.py`` — which regenerates that whole file from the template —
  cannot silently flip a control back to manual;
* a missing / unreadable pilot file means **everything is manual**, i.e. the
  EMS falls back to its previous, proven behaviour;
* deactivating the feature is one flag (``strategy.enabled: false``).

File format (both shapes accepted)::

    inverter:
      battery: auto
      pv: manual
    charger: auto            # single-control device — flat string

Three write paths, like the override file: ``nano`` on the Pi, the web control
page (MQTT ``pilot`` command → :meth:`PilotManager.set`), and this module's
API. Writes are atomic (tmp + rename) and regenerate the whole file — it is a
handful of lines, so there is no block-patching fragility here.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Iterable

import yaml

from smartcampus_ems.strategy.model import PILOT_AUTO, PILOT_MANUAL

log = logging.getLogger(__name__)

_HEADER = """\
# =============================================================================
#  Smart Campus EMS — pilot map (who drives each control)
# =============================================================================
#  manual : the operator drives it (override.yaml / web sliders). Default.
#  auto   : the site strategy script drives it (data/strategy.<site>.py);
#           manual handles are inactive for that control.
#
#  Manual ALWAYS wins: a control left in `manual` ignores the strategy and the
#  EMS logs a warning naming the control the script tried to drive.
#
#  Edited by hand (nano), or from the web control page (Pilotage switch).
#  Deleting this file = everything manual = pre-strategy behaviour.
# =============================================================================
"""


def normalize(value: Any) -> str:
    """Any YAML scalar → ``manual`` / ``auto`` (unknown words → manual)."""
    text = str(value or "").strip().lower()
    if text in ("auto", "script", "strategy", "automatique", "true", "1", "on"):
        return PILOT_AUTO
    return PILOT_MANUAL


class PilotManager:
    """Reads / writes ``data/pilot.yaml``; caches on mtime."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._cache: dict[tuple[str, str], str] = {}
        self._stamp: tuple[float, int] | None = None
        self._loaded = False

    @property
    def path(self) -> Path:
        return self._path

    def invalidate(self) -> None:
        self._stamp = None
        self._loaded = False

    # ------------------------------------------------------------------ read

    def load(self) -> dict[tuple[str, str], str]:
        """Current map, keyed by ``(dkey, control_id)``. Missing → manual."""
        try:
            st = self._path.stat()
            stamp = (st.st_mtime, st.st_size)
        except OSError:
            if self._loaded and self._stamp is None:
                return dict(self._cache)
            self._cache = {}
            self._stamp = None
            self._loaded = True
            return {}
        if self._loaded and stamp == self._stamp:
            return dict(self._cache)
        self._cache = self._parse()
        self._stamp = stamp
        self._loaded = True
        return dict(self._cache)

    def _parse(self) -> dict[tuple[str, str], str]:
        try:
            raw = yaml.safe_load(self._path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            log.warning("Pilot file %s unreadable (%s) — everything manual", self._path, exc)
            return {}
        if not isinstance(raw, dict):
            return {}
        out: dict[tuple[str, str], str] = {}
        for dkey, entry in raw.items():
            if isinstance(entry, dict):
                for cid, value in entry.items():
                    out[(str(dkey), str(cid))] = normalize(value)
            else:
                out[(str(dkey), "")] = normalize(entry)
        return out

    def get(self, device: str, control: str = "") -> str:
        return self.load().get((device, control), PILOT_MANUAL)

    def auto_keys(self) -> set[tuple[str, str]]:
        return {k for k, v in self.load().items() if v == PILOT_AUTO}

    # ----------------------------------------------------------------- write

    def set(self, device: str, control: str, mode: str) -> str:
        """Set one control's pilot mode and rewrite the file atomically."""
        mode = normalize(mode)
        current = self.load()
        current[(str(device), str(control))] = mode
        self._write(current)
        return mode

    def set_all(self, keys: Iterable[tuple[str, str]], mode: str) -> None:
        mode = normalize(mode)
        current = self.load()
        for key in keys:
            current[key] = mode
        self._write(current)

    def ensure(self, keys: Iterable[tuple[str, str]]) -> None:
        """Create the file (all-manual) listing ``keys`` if it does not exist.

        Gives the operator something to edit by hand and makes the current
        state explicit; never overwrites an existing file.
        """
        if self._path.is_file():
            return
        self._write({key: PILOT_MANUAL for key in keys})

    def _write(self, mapping: dict[tuple[str, str], str]) -> None:
        devices: dict[str, dict[str, str]] = {}
        for (dkey, cid), mode in mapping.items():
            devices.setdefault(dkey, {})[cid] = mode
        lines = [_HEADER]
        for dkey in sorted(devices):
            entries = devices[dkey]
            if list(entries) == [""]:
                lines.append(f"{dkey}: {entries['']}")
            else:
                lines.append(f"{dkey}:")
                for cid in sorted(entries):
                    label = cid or '""'
                    lines.append(f"  {label}: {entries[cid]}")
            lines.append("")
        text = "\n".join(lines).rstrip() + "\n"
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self._path)
        self.invalidate()
