"""Arbitration between the operator (manual) and the site strategy (script).

ONE RULE, deliberately blunt: **manual always wins.**

For each control:

===============  =========================  ==================================
pilot mode       manual override present?   applied
===============  =========================  ==================================
``manual``       yes                        the manual override (as before)
``manual``       no                         nothing (EMS base logic)
``auto``         (ignored)                  the strategy request, if any
===============  =========================  ==================================

A strategy request landing on a control left in ``manual`` is **dropped** and
reported as a *conflict* — the collector logs it (rate-limited) and surfaces it
as an alert on the monitoring page and in the script console. Nothing else
happens: the operator's setpoint is untouched. This is exactly the behaviour
asked for — a script may address three devices while only one is in ``auto``.

A control in ``auto`` for which the strategy requests **nothing** is released
(the per-control ``restore`` runs once, then the EMS base logic applies). The
strategy is therefore *declarative*: every cycle it states the full desired
state, and anything it does not state is let go. A crashed or stopped script
consequently releases the hardware instead of freezing a stale setpoint.
"""

from __future__ import annotations

import logging
from typing import Any

from smartcampus_ems.strategy.model import (
    PILOT_AUTO,
    SOURCE_MANUAL,
    SOURCE_SCRIPT,
    ControlInfo,
    Request,
    StrategyError,
)

log = logging.getLogger(__name__)

Key = tuple[str, str]
Desired = dict[Key, tuple[str, dict[str, Any]]]
Meta = dict[Key, dict[str, Any]]


def merge(
    manual: Desired,
    manual_meta: Meta,
    requests: dict[Key, Request],
    pilot: dict[Key, str],
    controls: dict[Key, ControlInfo],
) -> tuple[Desired, Meta, dict[Key, str], list[str]]:
    """Combine both layers.

    Returns ``(desired, meta, source, conflicts)``:

    * ``desired`` / ``meta`` have the exact shape :class:`OverrideManager`
      already reconciles — nothing downstream needs to know a script exists;
    * ``source[key]`` is ``"manual"`` or ``"script"`` (published in the
      setpoint mirror so the UI can say *piloté par la stratégie*);
    * ``conflicts`` is a list of human-readable strings, one per request that
      was dropped because its control is in manual mode.
    """
    desired: Desired = {}
    meta: Meta = {}
    source: dict[Key, str] = {}
    conflicts: list[str] = []

    auto = {key for key, mode in pilot.items() if mode == PILOT_AUTO}

    # 1. Manual layer — every control NOT in auto keeps today's behaviour.
    for key, entry in manual.items():
        if key in auto:
            continue  # the script owns this control; the file entry sleeps
        desired[key] = entry
        meta[key] = dict(manual_meta.get(key) or {})
        source[key] = SOURCE_MANUAL

    # 2. Script layer — only on controls explicitly handed over.
    for key, req in requests.items():
        info = controls.get(key)
        if info is None:
            conflicts.append(f"{key[0]}/{key[1]}: contrôle inconnu (ignoré)")
            continue
        if key not in auto:
            conflicts.append(
                f"{info.describe()} est en pilotage manuel — consigne "
                f"« {req.summary()} » ignorée"
            )
            continue
        try:
            command, params = req.resolve(info)
        except StrategyError as exc:
            conflicts.append(str(exc))
            continue
        desired[key] = (command, params)
        meta[key] = {
            "mode": req.mode,
            "expires_at": "",
            "note": req.note or f"stratégie: {req.summary()}",
            "target_soc": req.target_soc if req.target_soc is not None else "",
        }
        source[key] = SOURCE_SCRIPT

    return desired, meta, source, conflicts
