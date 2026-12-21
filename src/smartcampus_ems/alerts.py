"""YAML-defined reachability alerts + optional operator file (``data/alerts.yaml``).

Reachability rules live in ``devices.<site>.yaml`` under ``alerts:``. The only
check implemented today is ``reachability``: count how many of a device list
answered the last poll. A tripped SolarEdge follower, a DHCP-lost charger
or a dead meter all look the same — ``reachable is False``.

Message templates use ``str.format`` placeholders:

* ``{unreachable}`` / ``{ok}`` / ``{total}`` — counts
* ``{names}`` — comma-separated labels of the unreachable devices

Operators can also inject free-text alerts from ``data/alerts.yaml`` (see
``config/alerts.sample.yaml``). Those keys are prefixed ``manual:`` so the
bridge can resolve them when the file entry disappears or expires.

The collector publishes the result on the telemetry payload (``alerts`` key);
the MQTT bridge upserts ``ems_alerts`` (active / resolved). See
``docs/B52_solaredge_modbus.md`` and ``EMS/README.md``.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

log = logging.getLogger(__name__)

# Prefix for operator-file alerts. The MQTT bridge resolves any active
# ``manual:*`` row that is absent from the current telemetry payload.
MANUAL_PREFIX = "manual:"
_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")

_DEFAULT_MESSAGE = "{unreachable} of {total} devices are unreachable"


@dataclass
class AlertRule:
    """One YAML alert rule."""

    id: str
    check: str = "reachability"
    devices: str | list[str] = "all"  # "all" or explicit dkeys
    severity: str = "warning"
    message: str = _DEFAULT_MESSAGE
    exclude: list[str] = field(default_factory=list)


def parse_alert_rules(raw: Sequence[Any] | None) -> list[AlertRule]:
    """Parse the ``alerts:`` list from a device registry YAML."""
    rules: list[AlertRule] = []
    for item in raw or []:
        if not isinstance(item, dict) or not item.get("id"):
            log.warning("Skipping alert rule without id: %s", item)
            continue
        devices = item.get("devices", "all")
        exclude = item.get("exclude") or []
        if isinstance(exclude, str):
            exclude = [exclude]
        rules.append(
            AlertRule(
                id=str(item["id"]),
                check=str(item.get("check", "reachability")),
                devices=devices if isinstance(devices, (str, list)) else "all",
                severity=str(item.get("severity", "warning")),
                message=str(item.get("message") or _DEFAULT_MESSAGE),
                exclude=[str(x) for x in exclude],
            )
        )
    return rules


def _members(rule: AlertRule, enabled_dkeys: Sequence[str]) -> list[str]:
    exclude = {d.lower() for d in rule.exclude}
    enabled = list(enabled_dkeys)
    enabled_set = set(enabled)
    if rule.devices == "all" or rule.devices is None:
        chosen = enabled
    elif isinstance(rule.devices, str):
        chosen = [rule.devices]
    else:
        chosen = [str(d) for d in rule.devices]
    # Disabled devices (e.g. SolarEdge off while using an Eniris PV fallback)
    # must not keep a reachability alert active.
    return [d for d in chosen if d.lower() not in exclude and d in enabled_set]


def format_message(template: str, *, unreachable: int, total: int, names: Sequence[str]) -> str:
    kwargs = {
        "unreachable": unreachable,
        "ok": max(total - unreachable, 0),
        "total": total,
        "names": ", ".join(names),
    }
    try:
        return template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return f"{template} ({unreachable}/{total})"


def evaluate_alerts(
    rules: Sequence[AlertRule],
    health: Mapping[str, bool],
    *,
    enabled_dkeys: Sequence[str],
    labels: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Return one snapshot dict per rule (status ``active`` or ``ok``).

    ``health`` maps dkey → reachable. Devices listed in a rule but missing
    from ``health`` count as unreachable (driver failed to start).
    """
    labels = labels or {}
    out: list[dict[str, Any]] = []
    for rule in rules:
        if rule.check != "reachability":
            log.warning("Alert %s: unknown check %r — skipped", rule.id, rule.check)
            continue
        members = _members(rule, enabled_dkeys)
        if not members:
            continue
        down = [d for d in members if not health.get(d, False)]
        up = [d for d in members if health.get(d, False)]
        names = [labels.get(d, d) for d in down]
        payload = {
            "id": rule.id,
            "status": "active" if down else "ok",
            "severity": rule.severity,
            "message": format_message(
                rule.message, unreachable=len(down), total=len(members), names=names
            ),
            "detail": {
                "check": "reachability",
                "total": len(members),
                "ok": len(up),
                "unreachable": down,
            },
        }
        out.append(payload)
    return out


def _alert_key(raw_id: str) -> str:
    text = str(raw_id).strip()
    if text.startswith(MANUAL_PREFIX):
        text = text[len(MANUAL_PREFIX) :]
    slug = _ID_RE.sub("_", text).strip("._-")[:48]
    if not slug:
        return ""
    return (MANUAL_PREFIX + slug)[:64]


def _parse_local_dt(value: Any, *, field: str) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        log.warning("Manual alert %s unparseable: %r", field, value)
        return None
    if dt.tzinfo is not None:
        dt = dt.replace(tzinfo=None)
    return dt


def _in_window(entry: Mapping[str, Any], now: datetime) -> bool:
    start = _parse_local_dt(entry.get("after") or entry.get("from"), field="after")
    end = _parse_local_dt(entry.get("until") or entry.get("expires_at"), field="until")
    if start is not None and now < start:
        return False
    if end is not None and now >= end:
        return False
    return True


def _iter_manual_entries(raw: Any) -> list[tuple[str, dict[str, Any]]]:
    """Accept a list of ``{id, …}`` or a mapping ``id → {…}``."""
    if raw is None:
        return []
    if isinstance(raw, dict) and "alerts" in raw:
        raw = raw["alerts"]
    if isinstance(raw, list):
        out: list[tuple[str, dict[str, Any]]] = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("id"):
                log.warning("Skipping manual alert without id: %s", item)
                continue
            out.append((str(item["id"]), item))
        return out
    if isinstance(raw, dict):
        out = []
        for key, item in raw.items():
            if not isinstance(item, dict):
                continue
            out.append((str(item.get("id") or key), item))
        return out
    log.warning("Manual alerts file root must be a list or mapping, got %s", type(raw).__name__)
    return []


def evaluate_manual_alerts(
    raw: Any,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return active payloads for the operator file (never emits ``ok``).

    Removal / expiry is resolved by the bridge: any live ``manual:*`` row
    missing from this cycle's payload is marked resolved.
    """
    now = now or datetime.now()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for raw_id, entry in _iter_manual_entries(raw):
        if entry.get("enabled", True) in (False, "false", "no", 0, "0"):
            continue
        if not _in_window(entry, now):
            continue
        message = str(entry.get("message") or entry.get("text") or "").strip()
        if not message:
            log.warning("Skipping manual alert %s: empty message", raw_id)
            continue
        key = _alert_key(raw_id)
        if not key:
            log.warning("Skipping manual alert with empty id: %s", entry)
            continue
        if key in seen:
            log.warning("Duplicate manual alert id %s — last entry wins", key)
            out = [a for a in out if a["id"] != key]
        seen.add(key)
        severity = str(entry.get("severity") or "warning")
        until = entry.get("until") or entry.get("expires_at") or None
        out.append(
            {
                "id": key,
                "status": "active",
                "severity": severity,
                "message": message[:512],
                "detail": {
                    "check": "manual",
                    "until": None if until in (None, "") else str(until),
                    "note": str(entry.get("note") or "") or None,
                },
            }
        )
    return out


class ManualAlertSource:
    """Re-read ``data/alerts.yaml`` each poll. Missing file → no manual alerts.

    A parse error keeps the last good snapshot so a typo does not flap
    active rows to resolved and back.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._last: list[dict[str, Any]] = []

    def active(self, *, now: datetime | None = None) -> list[dict[str, Any]]:
        if not self._path.is_file():
            self._last = []
            return []
        try:
            raw = yaml.safe_load(self._path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            log.warning("Manual alerts file %s unreadable: %s", self._path, exc)
            return self._last
        if raw is not None and not isinstance(raw, (list, dict)):
            log.warning("Manual alerts file %s: expected mapping or list, got %s",
                        self._path, type(raw).__name__)
            return self._last
        self._last = evaluate_manual_alerts(raw, now=now)
        return self._last
