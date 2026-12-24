"""LocalTransport: everything on one computer, no broker and no server
(``transport: local`` in config.yaml).

Telemetry goes straight to ``data/history.sqlite``; commands come from the queue
in ``data/control.sqlite``, looked at once per second (local_store.py).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from smartcampus_ems.local_store import CommandQueue, History
from smartcampus_ems.transport.base import Transport

log = logging.getLogger(__name__)

POLL_S = 1.0
ROLLUP_S = 900.0


class LocalTransport(Transport):
    def __init__(self, site: str, data_dir: Path) -> None:
        self._site = site
        self._history = History(data_dir / "history.sqlite")
        self._queue = CommandQueue(data_dir / "control.sqlite")
        self._callback: Callable[[dict[str, Any]], None] | None = None
        self._last_setpoints: dict[str, Any] | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._command_loop, name="commands", daemon=True)
        self._rollups = threading.Thread(target=self._rollup_loop, name="rollups", daemon=True)

    def connect(self) -> None:
        self._queue.fail_interrupted(self._site)
        self._thread.start()
        self._rollups.start()

    def disconnect(self) -> None:
        self._stop.set()
        for thread in (self._thread, self._rollups):
            if thread.is_alive():
                thread.join(timeout=5)
        self._queue.close()
        self._history.close()

    @property
    def connected(self) -> bool:
        return self._thread.is_alive()

    def subscribe_commands(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._callback = callback

    def publish_telemetry(self, payload: dict[str, Any]) -> bool:
        return self._store(self._history.write_telemetry, payload)

    def publish_catalogue(self, payload: dict[str, Any]) -> bool:
        return self._store(self._history.write_catalogue, payload)

    def publish_setpoint(self, payload: dict[str, Any]) -> bool:
        """Written only when it changes. The readings of « Mode rapide » (`_live`,
        every few seconds) stay out: ems-top has them in memory, and flash memory
        wears out."""
        setpoints = {k: v for k, v in (payload.get("setpoints") or {}).items() if k != "_live"}
        if setpoints == self._last_setpoints:
            return True
        stored = self._store(self._history.write_setpoint, {**payload, "setpoints": setpoints})
        if stored:
            self._last_setpoints = setpoints
        return stored

    def publish_feedback(self, payload: dict[str, Any]) -> bool:
        return self._store(lambda p: self._queue.finish(p["id"], p["status"], p["result"]), payload)

    @staticmethod
    def _store(write: Callable[[dict[str, Any]], None], payload: dict[str, Any]) -> bool:
        """False on a database error: the collector then spools the telemetry."""
        try:
            write(payload)
            return True
        except sqlite3.Error as exc:
            log.error("SQLite write failed: %s", exc)
            return False

    def _command_loop(self) -> None:
        while not self._stop.wait(POLL_S):
            try:
                commands = self._queue.take_due(self._site)
            except sqlite3.Error as exc:
                log.error("Command queue unreadable: %s", exc)
                continue
            for command in commands:
                try:
                    if self._callback:
                        self._callback(command)
                except Exception as exc:
                    log.exception("Command %s failed", command["id"])
                    self.publish_feedback({"id": command["id"], "status": "failed", "result": str(exc)})

    def _rollup_loop(self) -> None:
        wait = POLL_S                               # the first ones soon after the start
        while not self._stop.wait(wait):
            wait = ROLLUP_S
            try:
                self._history.update_rollups()
                self._history.update_days()
            except sqlite3.Error as exc:
                log.error("Averages not updated: %s", exc)
