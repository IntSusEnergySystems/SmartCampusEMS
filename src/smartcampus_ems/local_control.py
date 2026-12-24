"""Orders given from the page of a local site: what can be controlled, the checks
on an order, the queue (docs/local_site.md, "The control page").

Used by status_page.py, in the page's own process. It reads the ``control:`` blocks
of the site registry and writes rows in ``data/control.sqlite``; it never talks to a
device. The EMS checks each order again before applying it (command_handler.py).
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from datetime import datetime, timezone
from typing import Any

from smartcampus_ems.command_handler import EMS_PSEUDO_DEVICE
from smartcampus_ems.config import AppConfig, control_items
from smartcampus_ems.drivers import create_driver
from smartcampus_ems.local_store import CommandQueue
from smartcampus_ems.strategy.model import (
    KIND_MODE,
    KIND_POWER,
    KIND_SWITCH,
    KIND_TEMPERATURE,
    PILOT_AUTO,
    PILOT_MANUAL,
    ControlInfo,
    mode_word,
    setpoint_value,
)
from smartcampus_ems.strategy.registry import build_control_index
from smartcampus_ems.thermostats import Settings

MAX_DELAY_S = 7 * 86400         # how far ahead an order can be planned
MAX_DURATION_S = 31 * 86400
HISTORY = 30
SWITCH_LABELS = {"on": "Marche", "off": "Arrêt"}
KEYS = {"device", "control", "mode", "value", "target_soc", "duration_s", "at", "pilot"}


class OrderRefused(Exception):
    """The order is not possible; the text is for the person at the page."""


def _number(body: dict[str, Any], key: str) -> float:
    raw = body.get(key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        raise OrderRefused(f"{key} : un nombre est attendu")
    return raw


class LocalControl:
    def __init__(self, config: AppConfig) -> None:
        self._site = config.site
        controlled = [d for d in config.devices if d.enabled and control_items(d.control)]
        # A driver opens no connection until it reads; only its list of controls is used.
        self._index = build_control_index(
            controlled, {d.dkey: create_driver(d).controls() for d in controlled})
        self._devices = {d.dkey: d for d in controlled}
        self._items = {(d.dkey, str(item.get("id") or "")): item
                       for d in controlled for item in control_items(d.control)}
        self._thermostats = Settings(
            config.root / "data" / "thermostats.yaml",
            [room.id for room in config.thermostats.rooms]) if config.thermostats else None
        self._queue = CommandQueue(config.root / "data" / "control.sqlite")

    def close(self) -> None:
        self._queue.close()

    # --------------------------------------------------- what the page shows

    def _item(self, info: ControlInfo) -> dict[str, Any]:
        # A device with a single control may leave out its id.
        return self._items.get(info.key) or self._items.get((info.device, "")) or {}

    def _choices(self, info: ControlInfo) -> list[dict[str, str]]:
        """The states of a switch or of a list of modes, in the order of the buttons."""
        if info.kind == KIND_SWITCH:
            return [{"mode": m, "label": SWITCH_LABELS[m]} for m in ("off", "on") if m in info.modes]
        if info.kind == KIND_MODE:
            listed = [m for m in self._item(info).get("modes") or [] if isinstance(m, dict)]
            return self._labelled(info, listed)
        return []

    def _actions(self, info: ControlInfo) -> list[dict[str, str]]:
        return self._labelled(info, [a for a in self._item(info).get("actions") or [] if isinstance(a, dict)])

    @staticmethod
    def _labelled(info: ControlInfo, entries: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Only the words the driver knows, and that need no value."""
        words = [(mode_word(e.get("mode")), e) for e in entries]
        return [{"mode": w, "label": str(e.get("label") or w)}
                for w, e in words if w in info.modes and info.modes[w][1] is None]

    def describe(self, history: sqlite3.Connection) -> dict[str, Any]:
        """The controls with their state, and the last orders."""
        held, pilot = self._held_and_pilot(history)
        latest = {(d, c): (v, u, t) for d, c, v, u, t in history.execute(
            "SELECT l.device, l.channel, l.value, c.unit, CAST(strftime('%s', l.ts) AS INTEGER) FROM ems_latest l"
            " LEFT JOIN ems_channels c ON c.device_dkey = l.device AND c.ckey = l.channel"
            " WHERE l.site = ?", (self._site,))}
        return {"controls": [self._describe_one(info, held, pilot, latest) for info in self._index.values()],
                "orders": self._queue.recent(self._site, HISTORY)}

    def _describe_one(self, info: ControlInfo, held: dict[str, Any], pilot: dict[str, str] | None,
                      latest: dict[tuple[str, str], tuple]) -> dict[str, Any]:
        entry = (held.get(info.device) or {}).get(info.control)
        value, unit, ts = latest.get((info.device, info.measure_channel), (None, None, None))
        item = self._item(info)
        block = item.get("temperature" if info.kind == KIND_TEMPERATURE else "power") or {}
        return {
            "device": info.device, "device_label": self._devices[info.device].label or info.device,
            "control": info.control, "label": info.label, "kind": info.kind, "unit": info.unit,
            "min": info.min, "max": info.max, "step": block.get("step") or 1,
            "two_way": info.bidirectional, "zero_releases": info.bidirectional and not info.zero_hold,
            "soc": {"min": info.soc_min, "max": info.soc_max} if info.soc_channel else None,
            "choices": self._choices(info), "actions": self._actions(info),
            "measure": None if not info.measure_channel else {
                "value": None if value is None else value * info.measure_scale, "unit": unit or "", "ts": ts},
            "held": None if not entry else {
                "mode": entry.get("mode") or "", "value": self._signed(info, entry),
                "until": entry.get("expires_at") or None, "by_strategy": entry.get("source") == "script"},
            "pilot": self._pilot_of(info, pilot),
        }

    @staticmethod
    def _signed(info: ControlInfo, entry: dict[str, Any]) -> int | float | None:
        """The value held, negative for a discharge, as on the slider."""
        value = next(iter((entry.get("params") or {}).values()), None)
        return -value if value and entry.get("mode") == info.discharge_mode else value

    @staticmethod
    def _pilot_of(info: ControlInfo, pilot: dict[str, str] | None) -> str | None:
        """None: no strategy runs on this site, everything is manual."""
        return None if pilot is None else pilot.get(info.describe(), PILOT_MANUAL)

    # -------------------------------------------------------------- orders

    def order(self, body: dict[str, Any], history: sqlite3.Connection) -> int:
        """Check an order and queue it; its number in the queue."""
        if "thermostats" in body:
            return self._thermostat_order(body)
        unknown = set(body) - KEYS
        if unknown:
            raise OrderRefused(f"champ inconnu : {', '.join(sorted(unknown))}")
        info = self._index.get((str(body.get("device") or ""), str(body.get("control") or "")))
        if info is None:
            raise OrderRefused("cette commande n'existe pas")
        params: dict[str, Any] = {"control": info.control} if info.control else {}
        now_pilot = self._pilot_of(info, self._held_and_pilot(history)[1])
        if body.get("pilot") is not None:
            if now_pilot is None:
                raise OrderRefused("aucune stratégie ne tourne")
            if body["pilot"] not in (PILOT_AUTO, PILOT_MANUAL):
                raise OrderRefused("pilotage : auto ou manual")
            return self._queue.add(self._site, info.device, "pilot", params | {"pilot": body["pilot"]})
        if now_pilot == PILOT_AUTO:
            raise OrderRefused("en automatique : passer d'abord en manuel")
        mode, value = self._mode_and_value(info, body)
        if value is not None:
            params["value"] = value
        if mode != "none":
            params |= self._limits(info, body, value)
        return self._queue.add(self._site, info.device, mode, params, self._execute_at(body))

    def _thermostat_order(self, body: dict[str, Any]) -> int:
        """``{"thermostats": {season}}`` or ``{"thermostats": {room, comfort, …}}``"""
        params = body["thermostats"]
        if self._thermostats is None or len(body) != 1 or not isinstance(params, dict):
            raise OrderRefused("aucun thermostat sur ce site" if self._thermostats is None else "ordre illisible")
        try:
            self._thermostats.plan(params)
        except ValueError as exc:
            raise OrderRefused(str(exc)) from exc
        return self._queue.add(self._site, EMS_PSEUDO_DEVICE, "thermostats", params)

    def _held_and_pilot(self, history: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, str] | None]:
        row = history.execute("SELECT setpoints FROM ems_setpoint WHERE site = ?", (self._site,)).fetchone()
        held = json.loads(row[0]) if row else {}
        return held, (held.get("_strategy") or {}).get("pilot")

    def _mode_and_value(self, info: ControlInfo, body: dict[str, Any]) -> tuple[str, int | float | None]:
        """A word (a state, an action, "none" to release), or a value within the bounds."""
        if body.get("mode") is not None:
            mode = str(body["mode"])
            if mode != "none" and mode not in {c["mode"] for c in self._choices(info) + self._actions(info)}:
                raise OrderRefused(f"« {mode} » n'est pas possible ici")
            return mode, None
        if info.kind not in (KIND_POWER, KIND_TEMPERATURE):
            raise OrderRefused("un état est attendu")
        value = setpoint_value(info.kind, _number(body, "value"))
        if not info.min <= value <= info.max:
            raise OrderRefused(f"la valeur doit être entre {info.min:g} et {info.max:g} {info.unit}")
        if info.kind == KIND_TEMPERATURE:
            return "temperature", value
        if value == 0 and info.bidirectional and not info.zero_hold:
            return "none", None             # as on the campus pages: 0 gives the control back
        mode = info.discharge_mode if value < 0 else info.charge_mode
        if mode not in info.modes:
            raise OrderRefused("cette valeur n'est pas possible ici")
        return mode, abs(value)

    @staticmethod
    def _limits(info: ControlInfo, body: dict[str, Any], value: int | float | None) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if body.get("duration_s") is not None:
            seconds = int(_number(body, "duration_s"))
            if not 60 <= seconds <= MAX_DURATION_S:
                raise OrderRefused("la durée doit être entre une minute et 31 jours")
            out["duration_s"] = seconds
        if body.get("target_soc") is not None:
            soc = int(_number(body, "target_soc"))
            if not info.soc_channel or value is None:
                raise OrderRefused("pas de limite de charge pour cette commande")
            if not info.soc_min <= soc <= info.soc_max:
                raise OrderRefused(f"la limite de charge doit être entre {info.soc_min:g} et {info.soc_max:g} %")
            out["target_soc"] = soc
        return out

    @staticmethod
    def _execute_at(body: dict[str, Any]) -> str | None:
        if body.get("at") is None:
            return None
        delay = _number(body, "at") - time.time()
        if not -60 <= delay <= MAX_DELAY_S:
            raise OrderRefused("l'heure doit être dans les 7 jours à venir")
        return datetime.fromtimestamp(body["at"], timezone.utc).isoformat()

    def cancel(self, order_id: Any) -> None:
        if isinstance(order_id, bool) or not isinstance(order_id, int) or not self._queue.cancel(self._site, order_id):
            raise OrderRefused("cet ordre n'est plus en attente")
