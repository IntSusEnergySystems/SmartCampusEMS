"""The strategy script of a local site, from its page: read it, keep its versions, send a
new one (docs/local_site.md, "The strategy page").

Used by status_page.py, in the page's own process. It writes no script: the new text goes
through the command queue, and the EMS compiles it before it replaces the old one
(strategy/runtime.py). What was edited on the computer itself is kept as a version too.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from smartcampus_ems.command_handler import EMS_PSEUDO_DEVICE
from smartcampus_ems.config import AppConfig
from smartcampus_ems.local_control import OrderRefused
from smartcampus_ems.local_store import CommandQueue
from smartcampus_ems.strategy.runtime import MAX_SCRIPT_BYTES, sha256

VERSIONS = 50
MAX_NOTE = 160
# JSON writes some characters with several bytes.
MAX_POST = 3 * MAX_SCRIPT_BYTES


class LocalScripts:
    def __init__(self, config: AppConfig, queue: CommandQueue) -> None:
        self._site = config.site
        self._path = config.strategy.path
        self._queue = queue

    def _live(self) -> str:
        """The script the EMS runs; empty when there is none yet."""
        try:
            return self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""
        except (OSError, UnicodeDecodeError) as exc:
            raise OrderRefused(f"{self._path.name} illisible : {exc}") from exc

    def describe(self, history: sqlite3.Connection) -> dict[str, Any]:
        row = history.execute("SELECT setpoints FROM ems_setpoint WHERE site = ?", (self._site,)).fetchone()
        return {"file": self._path.name, "sha": sha256(self._live()),
                "status": (json.loads(row[0]) if row else {}).get("_strategy"),
                "versions": self._queue.scripts(self._site, VERSIONS)}

    def text(self, version: str) -> dict[str, Any]:
        """``live``, or the number of a version."""
        body = self._live() if version == "live" else \
            self._queue.script(self._site, int(version)) if version.isdecimal() and len(version) < 10 else None
        if body is None:
            raise OrderRefused("cette version n'existe pas")
        return {"body": body, "sha": sha256(body)}

    def change(self, body: dict[str, Any]) -> int:
        """``{"reload": true}``, or ``{"body", "note", "base"}``: `base` is the script that
        was open in the page. The number of the order in the queue."""
        if body == {"reload": True}:
            return self._queue.add(self._site, EMS_PSEUDO_DEVICE, "script_reload")
        text, note = body.get("body"), body.get("note") or ""
        if set(body) - {"body", "note", "base"} or not isinstance(text, str) or not isinstance(note, str):
            raise OrderRefused("ordre illisible")
        if not text.strip():
            raise OrderRefused("le script est vide")
        try:
            size = len(text.encode("utf-8"))
        except UnicodeEncodeError:
            raise OrderRefused("le script contient un caractère illisible") from None
        if size > MAX_SCRIPT_BYTES:
            raise OrderRefused(f"script trop volumineux (plus de {MAX_SCRIPT_BYTES // 1000} ko)")
        live = self._live()
        if body.get("base") != sha256(live):
            raise OrderRefused("le script de l'EMS a changé entre-temps : le relire d'abord")
        known = self._queue.scripts(self._site, VERSIONS)
        if live and sha256(live) not in {v["sha"] for v in known}:
            self._queue.add_script(self._site, live, sha256(live), "ems", "trouvé sur l'EMS")
        sha = sha256(text)
        order = self._queue.add(self._site, EMS_PSEUDO_DEVICE, "script_put", {"body": text, "sha256": sha})
        self._queue.add_script(self._site, text, sha, "web", note.strip()[:MAX_NOTE], order)
        return order
