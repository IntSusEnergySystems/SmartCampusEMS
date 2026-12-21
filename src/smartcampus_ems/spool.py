"""Local SQLite spool — buffer telemetry when offline, replay on reconnect."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any


class Spool:
    def __init__(self, db_path: str) -> None:
        self._path = Path(db_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS telemetry (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payload TEXT NOT NULL,
                created_at REAL NOT NULL DEFAULT (strftime('%s','now'))
            )
            """
        )
        self._conn.commit()

    def store(self, payload: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO telemetry (payload) VALUES (?)",
            (json.dumps(payload, separators=(",", ":")),),
        )
        self._conn.commit()

    def pending(self) -> list[tuple[int, dict[str, Any]]]:
        rows = self._conn.execute(
            "SELECT id, payload FROM telemetry ORDER BY id ASC"
        ).fetchall()
        result: list[tuple[int, dict[str, Any]]] = []
        for row_id, raw in rows:
            result.append((row_id, json.loads(raw)))
        return result

    def delete(self, row_id: int) -> None:
        self._conn.execute("DELETE FROM telemetry WHERE id = ?", (row_id,))
        self._conn.commit()

    def count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM telemetry").fetchone()
        return int(row[0]) if row else 0

    def close(self) -> None:
        self._conn.close()
