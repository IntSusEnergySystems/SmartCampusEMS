#!/usr/bin/env python3
"""MQTT ↔ MySQL bridge for Smart Campus EMS.

Subscribes to telemetry and command feedback, inserts readings, updates commands,
and publishes pending commands to site command topics.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pymysql
import yaml
from pymysql.cursors import DictCursor

try:
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover
    print("paho-mqtt is required: pip install -r requirements.txt", file=sys.stderr)
    sys.exit(1)

LOG = logging.getLogger("smartcampus-ems-bridge")

CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"
TELEMETRY_TOPIC = "smartcampus/+/telemetry"
FEEDBACK_TOPIC = "smartcampus/+/command/feedback"
SETPOINT_TOPIC = "smartcampus/+/setpoint"
CATALOGUE_TOPIC = "smartcampus/+/catalogue"
CATALOGUE_FORMAT = 1


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Missing config file: {path} (copy config.sample.yaml)")
    with path.open(encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    if not isinstance(cfg, dict):
        raise ValueError("Config root must be a mapping")
    return cfg


def parse_iso_ts(ts_str: str) -> datetime:
    """Parse ISO8601 UTC timestamp to naive UTC datetime for MySQL DATETIME."""
    normalized = ts_str.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


# `new.name` is the dkey for a device without a label: good enough to create the
# row, not to replace a name.
CATALOGUE_DEVICE_SQL = """
    INSERT INTO ems_devices (site, dkey, name, type, ip, parent, roles, catalogue_hash)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s) AS new
    ON DUPLICATE KEY UPDATE
      name = IF(new.name = new.dkey, ems_devices.name, new.name),
      type = new.type, ip = COALESCE(new.ip, ems_devices.ip),
      parent = new.parent, roles = new.roles, catalogue_hash = new.catalogue_hash
"""
CATALOGUE_CHANNEL_SQL = """
    INSERT INTO ems_channels (device_dkey, ckey, label, unit, kind, sign, source)
    VALUES (%s, %s, %s, %s, %s, %s, 'catalogue') AS new
    ON DUPLICATE KEY UPDATE
      label = COALESCE(new.label, ems_channels.label), unit = new.unit,
      kind = new.kind, sign = new.sign, source = new.source
"""


def catalogue_rows(site: str, digest: str, devices: dict[str, Any]) -> tuple[list[tuple], list[tuple]]:
    """The parameters of the two statements above, cut to the size of the columns."""
    def text(value: Any, size: int) -> str | None:
        return None if value is None else str(value)[:size]

    device_rows, channel_rows = [], []
    for dkey, d in devices.items():
        device_rows.append((site, dkey, text(d.get("label") or dkey, 120), text(d["type"], 40),
                            text(d.get("ip"), 64), d.get("parent"),
                            json.dumps(d.get("roles") or [], ensure_ascii=False), digest))
        for ckey, c in d["channels"].items():
            channel_rows.append((dkey, ckey, text(c.get("label"), 120), text(c.get("unit"), 16),
                                 text(c.get("kind"), 16), text(c.get("sign"), 32)))
    return device_rows, channel_rows


class EmsBridge:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self._stop = threading.Event()
        self._readings_lock = threading.Lock()
        self._readings_buffer: deque[tuple] = deque()
        # Re-entrant: a single pymysql connection is shared by the MQTT network
        # thread (feedback), the poll thread and the flush thread; pymysql
        # connections are NOT thread-safe, so every DB section runs under this
        # lock (and _ensure_db may re-acquire it on the same thread).
        self._db_lock = threading.RLock()
        self._db: pymysql.connections.Connection | None = None

        mqtt_cfg = cfg["mqtt"]
        self._mqtt_username = mqtt_cfg["username"]
        self._mqtt_password = mqtt_cfg["password"]
        self._poll_interval = float(cfg.get("bridge", {}).get("poll_interval_sec", 3))
        self._batch_size = int(cfg.get("bridge", {}).get("batch_size", 100))
        self._batch_flush_sec = float(cfg.get("bridge", {}).get("batch_flush_sec", 2))
        self._command_max_age_s = float(cfg.get("bridge", {}).get("command_max_age_s", 600))
        self._alerts_table_missing = False
        self._setpoint_table_missing = False
        self._catalogue_columns_missing = False
        self._manual_prefix = "manual:"

        client_id = f"smartcampus-ems-bridge-{int(time.time())}"
        try:
            self.client = mqtt.Client(
                callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
                client_id=client_id,
            )
        except AttributeError:
            self.client = mqtt.Client(client_id=client_id)

        if mqtt_cfg.get("tls", True):
            ca_file = mqtt_cfg.get("ca_file") or None
            self.client.tls_set(ca_certs=ca_file)

        self.client.username_pw_set(self._mqtt_username, self._mqtt_password)
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message
        self.client.on_disconnect = self._on_disconnect
        self.client.reconnect_delay_set(min_delay=1, max_delay=60)

    def connect_db(self) -> pymysql.connections.Connection:
        db_cfg = self.cfg["db"]
        conn = pymysql.connect(
            host=db_cfg["host"],
            user=db_cfg["user"],
            password=db_cfg["pass"],
            database=db_cfg["name"],
            charset="utf8mb4",
            autocommit=False,
            cursorclass=DictCursor,
        )
        return conn

    def _ensure_db(self) -> pymysql.connections.Connection:
        with self._db_lock:
            if self._db is None or not self._db.open:
                self._db = self.connect_db()
            else:
                try:
                    self._db.ping(reconnect=True)
                except pymysql.Error:
                    self._db = self.connect_db()
            return self._db

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code != 0 and getattr(mqtt, "ReasonCode", None) and hasattr(reason_code, "is_failure"):
            if reason_code.is_failure:
                LOG.error("MQTT connect failed: %s", reason_code)
                return
        elif isinstance(reason_code, int) and reason_code != 0:
            LOG.error("MQTT connect failed: rc=%s", reason_code)
            return

        LOG.info("MQTT connected, subscribing to telemetry and feedback")
        client.subscribe(TELEMETRY_TOPIC, qos=1)
        client.subscribe(FEEDBACK_TOPIC, qos=1)
        client.subscribe(SETPOINT_TOPIC, qos=1)
        client.subscribe(CATALOGUE_TOPIC, qos=1)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        LOG.warning("MQTT disconnected (reason=%s), will reconnect", reason_code)

    def _on_message(self, client, userdata, msg) -> None:
        topic = msg.topic
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            LOG.warning("Ignoring non-JSON payload on %s: %s", topic, exc)
            return

        if not isinstance(payload, dict):
            LOG.warning("Ignoring non-object payload on %s", topic)
            return

        if topic.endswith("/telemetry"):
            self._handle_telemetry(payload)
        elif topic.endswith("/command/feedback"):
            self._handle_feedback(payload)
        elif topic.endswith("/setpoint"):
            self._handle_setpoint(payload)
        elif topic.endswith("/catalogue"):
            self._handle_catalogue(payload)
        else:
            LOG.debug("Unhandled topic %s", topic)

    def _handle_telemetry(self, payload: dict[str, Any]) -> None:
        site = payload.get("site")
        ts_str = payload.get("ts")
        readings = payload.get("readings")
        if not site or not ts_str or not isinstance(readings, list):
            LOG.warning("Invalid telemetry payload (missing site/ts/readings): %s", payload)
            return

        try:
            ts = parse_iso_ts(str(ts_str))
        except ValueError as exc:
            LOG.warning("Invalid telemetry timestamp %r: %s", ts_str, exc)
            return

        rows: list[tuple] = []
        for item in readings:
            if not isinstance(item, dict):
                continue
            device = item.get("device")
            channel = item.get("channel")
            if not device or not channel:
                continue
            value = item.get("value")
            if value is not None:
                try:
                    value = float(value)
                except (TypeError, ValueError):
                    LOG.warning("Skipping non-numeric value for %s/%s", device, channel)
                    continue
            rows.append((ts, site, device, channel, value))

        if rows:
            with self._readings_lock:
                self._readings_buffer.extend(rows)

        alerts = payload.get("alerts")
        if isinstance(alerts, list):
            self._handle_alerts(str(site), ts, alerts)

    def _flush_readings(self) -> None:
        with self._readings_lock:
            if not self._readings_buffer:
                return
            batch: list[tuple] = []
            while self._readings_buffer and len(batch) < self._batch_size:
                batch.append(self._readings_buffer.popleft())

        sql = """
            INSERT INTO ems_readings (ts, site, device, channel, value)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE value = VALUES(value)
        """
        try:
            with self._db_lock:
                conn = self._ensure_db()
                with conn.cursor() as cur:
                    cur.executemany(sql, batch)
                conn.commit()
            LOG.debug("Flushed %d reading(s) to MySQL", len(batch))
        except pymysql.Error as exc:
            LOG.error("Failed to flush readings: %s", exc)
            with self._readings_lock:
                for row in reversed(batch):
                    self._readings_buffer.appendleft(row)

    def _handle_alerts(self, site: str, ts: datetime, alerts: list[Any]) -> None:
        """Upsert YAML-defined and operator-file alerts into ems_alerts.

        A missing table (migration 014 not applied yet) is logged once and
        ignored so telemetry ingest never stalls. Operator-file keys
        (``manual:*``) absent from this payload are marked resolved.
        """
        if self._alerts_table_missing:
            return
        try:
            with self._db_lock:
                conn = self._ensure_db()
                with conn.cursor() as cur:
                    seen_manual: list[str] = []
                    for item in alerts:
                        if not isinstance(item, dict):
                            continue
                        key = item.get("id")
                        if not key:
                            continue
                        key_s = str(key)
                        status = item.get("status") or "ok"
                        if status == "active":
                            self._activate_alert(cur, site, ts, item)
                        else:
                            self._resolve_alert(cur, site, ts, key_s)
                        if key_s.startswith(self._manual_prefix):
                            seen_manual.append(key_s)
                    self._resolve_missing_manual(cur, site, ts, seen_manual)
                conn.commit()
        except pymysql.Error as exc:
            if getattr(exc, "args", None) and exc.args[0] == 1146:
                # Table doesn't exist yet.
                self._alerts_table_missing = True
                LOG.warning("ems_alerts table missing — apply sql/migrations/014_ems_alerts.sql")
            else:
                LOG.error("Failed to persist alerts: %s", exc)

    def _resolve_missing_manual(
        self, cur, site: str, ts: datetime, present: list[str]
    ) -> None:
        """Resolve operator-file alerts that left ``data/alerts.yaml`` or expired."""
        sql = (
            "UPDATE ems_alerts"
            "   SET status = 'resolved', resolved_at = %s, updated_at = %s"
            " WHERE site = %s AND status = 'active'"
            "   AND alert_key LIKE %s"
        )
        args: list[Any] = [ts, ts, site, self._manual_prefix + "%"]
        if present:
            sql += " AND alert_key NOT IN (" + ",".join(["%s"] * len(present)) + ")"
            args.extend(present)
        cur.execute(sql, args)
        if cur.rowcount:
            LOG.info("Resolved %d stale manual alert(s) for %s", cur.rowcount, site)

    def _activate_alert(self, cur, site: str, ts: datetime, item: dict[str, Any]) -> None:
        key = str(item["id"])
        severity = str(item.get("severity") or "warning")[:16]
        message = str(item.get("message") or "")[:512]
        detail = item.get("detail")
        detail_json = json.dumps(detail) if detail is not None else None
        cur.execute(
            """
            UPDATE ems_alerts
               SET message = %s, detail = %s, severity = %s, updated_at = %s
             WHERE site = %s AND alert_key = %s AND status = 'active'
            """,
            (message, detail_json, severity, ts, site, key),
        )
        if cur.rowcount:
            return
        cur.execute(
            """
            INSERT INTO ems_alerts
                (site, alert_key, status, severity, message, detail, opened_at, updated_at)
            VALUES (%s, %s, 'active', %s, %s, %s, %s, %s)
            """,
            (site, key, severity, message, detail_json, ts, ts),
        )
        LOG.info("Alert %s/%s ACTIVE: %s", site, key, message)

    def _resolve_alert(self, cur, site: str, ts: datetime, key: str) -> None:
        cur.execute(
            """
            UPDATE ems_alerts
               SET status = 'resolved', resolved_at = %s, updated_at = %s
             WHERE site = %s AND alert_key = %s AND status = 'active'
            """,
            (ts, ts, site, key),
        )
        if cur.rowcount:
            LOG.info("Alert %s/%s resolved", site, key)

    def _handle_setpoint(self, payload: dict[str, Any]) -> None:
        """Mirror the active override (smartcampus/<site>/setpoint) into MySQL.

        One row per site (UPSERT). Read by the web control interface to show
        the authoritative active setpoint — whatever wrote the override file
        (web UI, sc.py, nano on the Pi). A missing table (migration 016 not
        applied yet) is logged once and ignored so telemetry ingest never stalls.
        """
        if self._setpoint_table_missing:
            return
        site = payload.get("site")
        setpoints = payload.get("setpoints")
        if not site or not isinstance(setpoints, dict):
            LOG.warning("Invalid setpoint payload: %s", payload)
            return
        sql = """
            INSERT INTO ems_setpoint (site, setpoints, updated_at)
            VALUES (%s, %s, UTC_TIMESTAMP())
            ON DUPLICATE KEY UPDATE
              setpoints = VALUES(setpoints), updated_at = UTC_TIMESTAMP()
        """
        try:
            with self._db_lock:
                conn = self._ensure_db()
                with conn.cursor() as cur:
                    cur.execute(sql, (str(site), json.dumps(setpoints)))
                conn.commit()
            LOG.debug("Mirrored setpoint for %s", site)
        except pymysql.Error as exc:
            if getattr(exc, "args", None) and exc.args[0] == 1146:
                self._setpoint_table_missing = True
                LOG.warning("ems_setpoint table missing — apply sql/migrations/016_ems_setpoint.sql")
            else:
                LOG.error("Failed to persist setpoint: %s", exc)

    def _handle_catalogue(self, payload: dict[str, Any]) -> None:
        """Describe the devices and channels of a site in ems_devices and
        ems_channels (smartcampus/<site>/catalogue, src/smartcampus_ems/catalogue.py).

        Never deletes: a device taken out of the registry keeps its rows and its
        history. A null name, label or address leaves the one in the database.
        The message is retained, so it comes again at each connection.
        """
        site, devices = payload.get("site"), payload.get("devices")
        if payload.get("format") != CATALOGUE_FORMAT or not site or not isinstance(devices, dict):
            LOG.warning("Catalogue of %s ignored: not of format %d", site, CATALOGUE_FORMAT)
            return
        if self._catalogue_columns_missing:
            return
        try:
            device_rows, channel_rows = catalogue_rows(str(site), str(payload["hash"]), devices)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            LOG.warning("Catalogue of %s ignored: %r", site, exc)
            return
        try:
            with self._db_lock:
                conn = self._ensure_db()
                try:
                    with conn.cursor() as cur:
                        cur.executemany(CATALOGUE_DEVICE_SQL, device_rows)
                        cur.executemany(CATALOGUE_CHANNEL_SQL, channel_rows)
                    conn.commit()
                except pymysql.Error:
                    conn.rollback()         # all of it or nothing
                    raise
            LOG.info("Catalogue of %s: %d device(s), %d channel(s)", site,
                     len(device_rows), len(channel_rows))
        except pymysql.Error as exc:
            if getattr(exc, "args", None) and exc.args[0] in (1054, 1146):
                self._catalogue_columns_missing = True
                LOG.warning("Catalogue ignored — apply sql/mysql/migrations/ems-0100-catalogue.sql,"
                            " then restart the bridge")
            else:
                LOG.error("Failed to store the catalogue of %s: %s", site, exc)

    def _handle_feedback(self, payload: dict[str, Any]) -> None:
        cmd_id = payload.get("id")
        status = payload.get("status")
        result = payload.get("result")
        ts_str = payload.get("ts")

        if cmd_id is None or status not in ("done", "failed"):
            LOG.warning("Invalid command feedback: %s", payload)
            return

        done_at = datetime.utcnow()
        if ts_str:
            try:
                done_at = parse_iso_ts(str(ts_str))
            except ValueError:
                LOG.warning("Invalid feedback timestamp %r, using now()", ts_str)

        sql = """
            UPDATE ems_commands
            SET status = %s, result = %s, done_at = %s
            WHERE id = %s AND status IN ('pending', 'sent')
        """
        try:
            with self._db_lock:
                conn = self._ensure_db()
                with conn.cursor() as cur:
                    cur.execute(sql, (status, result, done_at, int(cmd_id)))
                    rowcount = cur.rowcount
                conn.commit()
            if rowcount:
                LOG.info("Command %s marked %s", cmd_id, status)
            else:
                LOG.warning("Command %s feedback ignored (not pending/sent)", cmd_id)
        except pymysql.Error as exc:
            LOG.error("Failed to update command %s: %s", cmd_id, exc)

    def _publish_pending_commands(self) -> None:
        # The age counts from the due time of a scheduled command, and never
        # from before the command was queued.
        sql_select = """
            SELECT id, site, device, command, params,
                   TIMESTAMPDIFF(SECOND,
                                 GREATEST(created_at, COALESCE(execute_at, created_at)),
                                 UTC_TIMESTAMP()) AS overdue_s
            FROM ems_commands
            WHERE status = 'pending'
              AND (execute_at IS NULL OR execute_at <= UTC_TIMESTAMP())
            ORDER BY id
            LIMIT 20
        """
        with self._db_lock:
            try:
                conn = self._ensure_db()
                with conn.cursor() as cur:
                    cur.execute(sql_select)
                    pending = cur.fetchall()
                # End the read transaction. The connection runs with autocommit
                # off, so under REPEATABLE READ this SELECT kept seeing the same
                # snapshot until some other write committed — a command queued
                # from the web stayed invisible for up to ~30 s (until the next
                # telemetry flush), measured 2026-10-20 (docs/realtime.md §6).
                conn.commit()
            except pymysql.Error as exc:
                LOG.error("Failed to poll pending commands: %s", exc)
                return

            self._dispatch_pending(conn, pending)

    def _dispatch_pending(self, conn, pending) -> None:
        for row in pending:
            cmd_id = row["id"]
            site = row["site"]
            if row["overdue_s"] > self._command_max_age_s:
                self._refuse_stale(conn, row)
                continue
            if not self.client.is_connected():
                # Leave it pending: paho keeps a publish made while disconnected
                # and would send it at the next connection, however late, once
                # per poll.
                continue
            params = row["params"]
            if isinstance(params, str):
                try:
                    params = json.loads(params)
                except json.JSONDecodeError:
                    params = {}
            if params is None:
                params = {}
            if not isinstance(params, dict):
                LOG.warning("Command %s has non-object params, skipping", cmd_id)
                continue

            message = {
                "id": cmd_id,
                "device": row["device"],
                "command": row["command"],
                "params": params,
            }
            topic = f"smartcampus/{site}/command"
            payload = json.dumps(message)
            info = self.client.publish(topic, payload, qos=1)
            if info.rc != mqtt.MQTT_ERR_SUCCESS:
                LOG.error("Failed to publish command %s to %s (rc=%s)", cmd_id, topic, info.rc)
                continue

            update_sql = """
                UPDATE ems_commands
                SET status = 'sent', sent_at = %s
                WHERE id = %s AND status = 'pending'
            """
            try:
                with conn.cursor() as cur:
                    cur.execute(update_sql, (datetime.utcnow(), cmd_id))
                conn.commit()
                LOG.info("Published command %s to %s", cmd_id, topic)
            except pymysql.Error as exc:
                LOG.error("Failed to mark command %s as sent: %s", cmd_id, exc)

    def _refuse_stale(self, conn, row) -> None:
        """Close a command the bridge could not send in time (it, the broker or
        MySQL was down): nobody expects it to act any more."""
        sql = """
            UPDATE ems_commands
            SET status = 'failed', result = %s, done_at = %s
            WHERE id = %s AND status = 'pending'
        """
        try:
            with conn.cursor() as cur:
                cur.execute(sql, ("stale", datetime.utcnow(), row["id"]))
            conn.commit()
            LOG.warning("Command %s (%s/%s %s) refused: stale, %d s overdue", row["id"],
                        row["site"], row["device"], row["command"], row["overdue_s"])
        except pymysql.Error as exc:
            LOG.error("Failed to refuse stale command %s: %s", row["id"], exc)

    def _poll_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._flush_readings()
                self._publish_pending_commands()
            except Exception as exc:  # noqa: BLE001 — keep poll loop alive
                LOG.exception("Poll loop error: %s", exc)
            self._stop.wait(self._poll_interval)

    def _flush_loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._flush_readings()
            except Exception as exc:  # noqa: BLE001
                LOG.exception("Flush loop error: %s", exc)
            self._stop.wait(self._batch_flush_sec)

    def run(self) -> None:
        mqtt_cfg = self.cfg["mqtt"]
        host = mqtt_cfg["host"]
        port = int(mqtt_cfg["port"])

        poll_thread = threading.Thread(target=self._poll_loop, name="poll", daemon=True)
        flush_thread = threading.Thread(target=self._flush_loop, name="flush", daemon=True)
        poll_thread.start()
        flush_thread.start()

        while not self._stop.is_set():
            try:
                LOG.info("Connecting to MQTT %s:%s", host, port)
                self.client.connect(host, port, keepalive=60)
                self.client.loop_forever(retry_first_connection=True)
            except Exception as exc:  # noqa: BLE001
                LOG.exception("MQTT loop error: %s", exc)
                if self._stop.is_set():
                    break
                time.sleep(5)

        self._flush_readings()
        self.client.disconnect()
        with self._db_lock:
            if self._db and self._db.open:
                self._db.close()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.client.disconnect()
        except Exception:  # noqa: BLE001
            pass


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    cfg = load_config()
    bridge = EmsBridge(cfg)

    def _shutdown(signum, frame) -> None:
        LOG.info("Signal %s received, shutting down", signum)
        bridge.stop()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    try:
        bridge.run()
    except KeyboardInterrupt:
        bridge.stop()


if __name__ == "__main__":
    main()
