"""SQLite storage of a site that runs on one computer (``transport: local``):
the history, with its averages, and the command queue.

It does what the bridge, MySQL and server/rollup.py do for the other sites, with
the same tables and columns (sqlite/*.sql). Two files, so that a long write of
the one never delays the other.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

SQL_DIR = Path(__file__).resolve().parent / "sqlite"
MANUAL_PREFIX = "manual:"
# The averages: table and seconds of one row, as in server/rollup.py.
TIERS = (("ems_readings_15m", 900), ("ems_readings_1h", 3600), ("ems_readings_1d", 86400))
# Averages are computed again over this much before the last one: telemetry kept
# in the spool arrives late.
ROLLUP_OVERLAP = timedelta(hours=2)
# As the bridge: a command nobody could take in time must not act later.
COMMAND_MAX_AGE_S = 600
# In the figures of a day, a reading counts until the next one. After a longer hole it
# counts for a minute, and the rest is missing.
MAX_GAP_S = 300
GAP_COUNTS_S = 60
POWER_UNITS = {"W": 0.001, "kW": 1.0}


def db_time(value: str | None = None) -> str:
    """'2026-12-23T08:00:00Z' (or now) -> '2026-12-23 08:00:00' UTC."""
    if value:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    else:
        moment = datetime.now(timezone.utc)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _utc(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def day_figures(rows: list[tuple[int, float | None]], end: int, unit: str) -> dict[str, float] | None:
    """One channel over one day: mean (weighted by time), min, max, hours covered; for a
    power, also the energy in each direction, in kWh. None without any value."""
    hours = total = plus = minus = 0.0
    values = []
    for i, (ts, value) in enumerate(rows):
        if value is None:
            continue
        lasts = (rows[i + 1][0] if i + 1 < len(rows) else end) - ts
        h = (lasts if lasts <= MAX_GAP_S else GAP_COUNTS_S) / 3600
        values.append(value)
        hours, total = hours + h, total + value * h
        plus, minus = plus + max(value, 0) * h, minus + max(-value, 0) * h
    if not values:
        return None
    out = {"mean": total / hours if hours else values[0], "min": min(values), "max": max(values), "hours": hours}
    if unit in POWER_UNITS:
        out |= {"plus_kwh": plus * POWER_UNITS[unit], "minus_kwh": minus * POWER_UNITS[unit]}
    return {k: round(v, 3) for k, v in out.items()}


def _open(path: Path, schema: str) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    script = (SQL_DIR / schema).read_text(encoding="utf-8")
    conn = sqlite3.connect(path, check_same_thread=False, timeout=5)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(script)
    _add_missing_columns(conn, script)
    return conn


def _add_missing_columns(conn: sqlite3.Connection, script: str) -> None:
    """A database made by an older version gets the new columns; nothing is removed."""
    wanted = sqlite3.connect(":memory:")
    try:
        wanted.executescript(script)
        for (table,) in wanted.execute("SELECT name FROM sqlite_master WHERE type = 'table'"
                                       " AND name LIKE 'ems_%'").fetchall():
            present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            for _, name, kind, *_ in wanted.execute(f"PRAGMA table_info({table})").fetchall():
                if name not in present:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    finally:
        wanted.close()


class _Database:
    """One connection used by several threads."""

    def __init__(self, path: Path, schema: str) -> None:
        self._conn = _open(path, schema)
        self._lock = threading.Lock()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._conn as conn:
            yield conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class History(_Database):
    def __init__(self, path: Path) -> None:
        super().__init__(path, "history.sql")

    def write_telemetry(self, payload: dict[str, Any]) -> None:
        """One transaction per publication (gentle on flash memory).

        Every channel is in ems_latest. A null goes into the history only when it
        follows a value (a sensor just lost), not at every reading of a channel
        with nothing connected.
        """
        site, ts = str(payload["site"]), db_time(payload.get("ts"))
        rows, units = [], []
        for r in payload.get("readings") or []:
            value = r["value"]
            rows.append((ts, site, r["device"], r["channel"], None if value is None else float(value)))
            units.append((r["device"], r["channel"], r.get("unit") or ""))
        with self._transaction() as conn:
            had_value = {(d, c) for d, c in conn.execute(
                "SELECT device, channel FROM ems_latest WHERE site = ? AND value IS NOT NULL", (site,))}
            conn.executemany(
                "INSERT INTO ems_readings (ts, site, device, channel, value) VALUES (?,?,?,?,?)"
                " ON CONFLICT DO UPDATE SET value = excluded.value",
                [r for r in rows if r[4] is not None or (r[2], r[3]) in had_value])
            # A replayed (older) payload must not overwrite a newer value.
            conn.executemany(
                "INSERT INTO ems_latest (ts, site, device, channel, value) VALUES (?,?,?,?,?)"
                " ON CONFLICT DO UPDATE SET ts = excluded.ts, value = excluded.value"
                " WHERE excluded.ts >= ems_latest.ts", rows)
            conn.executemany(
                "INSERT INTO ems_channels (device_dkey, ckey, unit) VALUES (?,?,?)"
                " ON CONFLICT DO UPDATE SET unit = excluded.unit WHERE unit IS NOT excluded.unit", units)
            if isinstance(payload.get("alerts"), list):
                self._write_alerts(conn, site, ts, payload["alerts"])

    @staticmethod
    def _write_alerts(conn: sqlite3.Connection, site: str, ts: str, alerts: list[Any]) -> None:
        """Same rules as the bridge (server/bridge.py, _handle_alerts)."""
        open_keys = {key for (key,) in conn.execute(
            "SELECT alert_key FROM ems_alerts WHERE site = ? AND status = 'active'", (site,))}
        present, resolved = set(), set()
        for item in alerts:
            key = str(item.get("id") or "")
            if not key:
                continue
            present.add(key)
            if item.get("status") != "active":
                resolved.add(key)
                continue
            values = (str(item.get("message") or ""), json.dumps(item.get("detail")),
                      str(item.get("severity") or "warning"), ts, site, key)
            if key in open_keys:
                conn.execute("UPDATE ems_alerts SET message = ?, detail = ?, severity = ?, updated_at = ?"
                             " WHERE site = ? AND alert_key = ? AND status = 'active'", values)
            else:
                conn.execute("INSERT INTO ems_alerts (message, detail, severity, updated_at, site,"
                             " alert_key, opened_at) VALUES (?,?,?,?,?,?,?)", values + (ts,))
        resolved |= {k for k in open_keys if k.startswith(MANUAL_PREFIX) and k not in present}
        conn.executemany("UPDATE ems_alerts SET status = 'resolved', resolved_at = ?, updated_at = ?"
                         " WHERE site = ? AND alert_key = ? AND status = 'active'",
                         [(ts, ts, site, k) for k in resolved & open_keys])

    def write_setpoint(self, payload: dict[str, Any]) -> None:
        with self._transaction() as conn:
            conn.execute(
                "INSERT INTO ems_setpoint (site, setpoints, updated_at) VALUES (?,?,?)"
                " ON CONFLICT DO UPDATE SET setpoints = excluded.setpoints, updated_at = excluded.updated_at",
                (str(payload["site"]), json.dumps(payload.get("setpoints") or {}), db_time(payload.get("ts"))))

    def write_catalogue(self, payload: dict[str, Any]) -> None:
        """Names and meaning of the devices and channels (catalogue.py). As the
        bridge: never deletes, and a null keeps what is there."""
        devices, channels = [], []
        for dkey, d in payload["devices"].items():
            devices.append((payload["site"], dkey, d.get("label") or dkey, d["type"], d.get("ip"), d.get("parent"),
                            json.dumps(d.get("roles") or [], ensure_ascii=False), payload["hash"]))
            channels += [(dkey, key, c.get("label"), c.get("unit"), c.get("kind"), c.get("sign"))
                         for key, c in d["channels"].items()]
        with self._transaction() as conn:
            conn.executemany(
                "INSERT INTO ems_devices (site, dkey, name, type, ip, parent, roles, catalogue_hash)"
                " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO UPDATE SET"
                " name = CASE WHEN excluded.name = excluded.dkey THEN name ELSE excluded.name END,"
                " type = excluded.type, ip = COALESCE(excluded.ip, ip), parent = excluded.parent,"
                " roles = excluded.roles, catalogue_hash = excluded.catalogue_hash", devices)
            conn.executemany(
                "INSERT INTO ems_channels (device_dkey, ckey, label, unit, kind, sign) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT DO UPDATE SET label = COALESCE(excluded.label, label), unit = excluded.unit,"
                " kind = excluded.kind, sign = excluded.sign", channels)

    # ------------------------------------------------------------- averages

    def update_rollups(self) -> int:
        """Bring the 15 min, 1 h and 1 day averages up to date; rows written.

        One short transaction per channel and table: the readings of the cycle
        never wait long. From nothing, it goes through the whole history.
        """
        with self._transaction() as conn:
            channels = conn.execute("SELECT site, device, channel FROM ems_latest").fetchall()
        return sum(self._roll_up(table, seconds, *channel)
                   for channel in channels for table, seconds in TIERS)

    def _roll_up(self, table: str, seconds: int, site: str, device: str, channel: str) -> int:
        bucket = f"strftime('%s', ts) / {seconds} * {seconds}"
        with self._transaction() as conn:
            (last,) = conn.execute(f"SELECT MAX(ts_bucket) FROM {table} WHERE device = ? AND channel = ?",
                                   (device, channel)).fetchone()
            return conn.execute(
                f"INSERT INTO {table} (ts_bucket, site, device, channel, avg_value, min_value, max_value, cnt)"
                f" SELECT datetime({bucket}, 'unixepoch') AS tb, ?, device, channel,"
                "         AVG(value), MIN(value), MAX(value), COUNT(*)"
                "    FROM ems_readings WHERE device = ? AND channel = ? AND ts >= ? AND value IS NOT NULL"
                "   GROUP BY tb"
                " ON CONFLICT DO UPDATE SET avg_value = excluded.avg_value, min_value = excluded.min_value,"
                " max_value = excluded.max_value, cnt = excluded.cnt",
                (site, device, channel, self._rollup_start(last, seconds))).rowcount

    # -------------------------------------------------------- figures per day

    def update_days(self, now: float | None = None) -> int:
        """Compute the days that are over and not yet there; how many were added.

        A day is a day of this computer's time zone (23 or 25 h twice a year). Never
        computed again: it waits for the late readings, like the averages.
        """
        last = datetime.fromtimestamp(now if now is not None else time.time()) - ROLLUP_OVERLAP
        with self._transaction() as conn:
            devices = conn.execute(
                "SELECT l.site, l.device, (SELECT MAX(day) FROM ems_daily_stats s WHERE s.device = l.device)"
                " FROM ems_latest l GROUP BY l.site, l.device").fetchall()
        added = 0
        for site, device, done in devices:
            day = date.fromisoformat(done) + timedelta(days=1) if done else self._first_day(device)
            while day and day < last.date():
                added += self._add_day(site, device, day)
                day += timedelta(days=1)
        return added

    def _channels(self, conn: sqlite3.Connection, device: str) -> list[str]:
        return [c for (c,) in conn.execute("SELECT channel FROM ems_latest WHERE device = ? ORDER BY channel", (device,))]

    def _first_day(self, device: str) -> date | None:
        with self._transaction() as conn:
            starts = [ts for c in self._channels(conn, device) for (ts,) in conn.execute(
                "SELECT MIN(ts) FROM ems_readings WHERE device = ? AND channel = ?", (device, c)) if ts]
        return datetime.fromisoformat(min(starts) + "+00:00").astimezone().date() if starts else None

    def _add_day(self, site: str, device: str, day: date) -> int:
        start, end = (int(datetime.combine(d, datetime.min.time()).timestamp()) for d in (day, day + timedelta(days=1)))
        with self._transaction() as conn:
            stats = {}
            for channel in self._channels(conn, device):
                rows = conn.execute(
                    "SELECT CAST(strftime('%s', ts) AS INTEGER), value FROM ems_readings"
                    " WHERE device = ? AND channel = ? AND ts >= ? AND ts < ? ORDER BY ts",
                    (device, channel, _utc(start), _utc(end))).fetchall()
                unit = conn.execute("SELECT unit FROM ems_channels WHERE device_dkey = ? AND ckey = ?",
                                    (device, channel)).fetchone()
                if figures := day_figures(rows, end, (unit or ("",))[0]):
                    stats[channel] = figures
            if not stats:
                return 0
            conn.execute("INSERT OR REPLACE INTO ems_daily_stats (device, day, site, stats, computed_at)"
                         " VALUES (?,?,?,?,?)", (device, day.isoformat(), site, json.dumps(stats), db_time()))
        return 1

    @staticmethod
    def _rollup_start(last: str | None, seconds: int) -> str:
        """Start of a bucket: a part of one would replace its average by a wrong one."""
        if last is None:
            return ""
        moment = datetime.fromisoformat(last).replace(tzinfo=timezone.utc) - ROLLUP_OVERLAP
        epoch = int(moment.timestamp()) // seconds * seconds
        return _utc(epoch)


class CommandQueue(_Database):
    def __init__(self, path: Path) -> None:
        super().__init__(path, "control.sql")

    def add(self, site: str, device: str, command: str, params: dict[str, Any] | None = None,
            execute_at: str | None = None) -> int:
        with self._transaction() as conn:
            cur = conn.execute(
                "INSERT INTO ems_commands (site, device, command, params, execute_at) VALUES (?,?,?,?,?)",
                (site, device, command, json.dumps(params or {}), execute_at and db_time(execute_at)))
            return int(cur.lastrowid or 0)

    def fail_interrupted(self, site: str) -> None:
        """Commands taken by an EMS that stopped before answering: never replayed."""
        with self._transaction() as conn:
            conn.execute("UPDATE ems_commands SET status = 'failed', result = 'EMS restarted', done_at = ?"
                         " WHERE site = ? AND status = 'sent'", (db_time(), site))

    def take_due(self, site: str) -> list[dict[str, Any]]:
        """Due commands in the order they were queued, marked `sent`; the ones
        overdue for too long (the EMS was stopped) are refused."""
        now = db_time()
        with self._transaction() as conn:
            conn.execute(
                "UPDATE ems_commands SET status = 'failed', done_at = ?, result = 'not executed: overdue'"
                " WHERE site = ? AND status = 'pending'"
                " AND strftime('%s', ?) - strftime('%s', MAX(created_at, COALESCE(execute_at, created_at))) > ?",
                (now, site, now, COMMAND_MAX_AGE_S))
            rows = conn.execute(
                "SELECT id, device, command, params FROM ems_commands WHERE site = ? AND status = 'pending'"
                " AND (execute_at IS NULL OR execute_at <= ?) ORDER BY id", (site, now)).fetchall()
            conn.executemany("UPDATE ems_commands SET status = 'sent', sent_at = ? WHERE id = ?",
                             [(now, r[0]) for r in rows])
        return [{"id": i, "device": d, "command": c, "params": json.loads(p or "{}")} for i, d, c, p in rows]

    def recent(self, site: str, count: int) -> list[dict[str, Any]]:
        """The orders still waiting, then the last ones, newest first; times in epoch.
        Without the text of the scripts: anybody who reads the page sees this list."""
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT id, device, command, params, status, result, strftime('%s', created_at),"
                " strftime('%s', execute_at) FROM ems_commands WHERE site = ?"
                " ORDER BY status = 'pending' DESC, id DESC LIMIT ?", (site, count)).fetchall()
        return [{"id": i, "device": d, "command": c, "status": s, "result": r or "",
                 "params": {} if c.startswith("script_") else json.loads(p or "{}"),
                 "created": int(created), "at": at and int(at)} for i, d, c, p, s, r, created, at in rows]

    def cancel(self, site: str, command_id: int) -> bool:
        """False when the EMS already took it."""
        with self._transaction() as conn:
            return conn.execute("UPDATE ems_commands SET status = 'cancelled', done_at = ?"
                                " WHERE id = ? AND site = ? AND status = 'pending'",
                                (db_time(), command_id, site)).rowcount == 1

    def add_script(self, site: str, body: str, sha: str, origin: str, note: str = "",
                   command_id: int | None = None) -> int:
        with self._transaction() as conn:
            return int(conn.execute(
                "INSERT INTO ems_scripts (site, body, sha256, note, command_id, origin) VALUES (?,?,?,?,?,?)",
                (site, body, sha, note or None, command_id, origin)).lastrowid or 0)

    def scripts(self, site: str, count: int) -> list[dict[str, Any]]:
        """The versions of the strategy, newest first, without their text."""
        with self._transaction() as conn:
            rows = conn.execute("SELECT id, sha256, note, origin, strftime('%s', created_at) FROM ems_scripts"
                                " WHERE site = ? ORDER BY id DESC LIMIT ?", (site, count)).fetchall()
        return [{"id": i, "sha": sha, "note": note or "", "origin": origin, "created": int(created)}
                for i, sha, note, origin, created in rows]

    def script(self, site: str, version: int) -> str | None:
        with self._transaction() as conn:
            row = conn.execute("SELECT body FROM ems_scripts WHERE site = ? AND id = ?", (site, version)).fetchone()
        return row and row[0]

    def finish(self, command_id: int, status: str, result: str) -> None:
        with self._transaction() as conn:
            conn.execute("UPDATE ems_commands SET status = ?, result = ?, done_at = ? WHERE id = ?",
                         (status, result, db_time(), command_id))
