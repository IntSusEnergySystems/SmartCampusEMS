"""Status page of a site with ``transport: local`` (read-only):

    python -m smartcampus_ems.status_page [--port 8080]

    /                                     readings, active alerts, curves
    /api/state                            latest value of every channel, active alerts
    /api/series?device=&channel=&hours=   averaged curve (about 600 points at most)

Listens on 127.0.0.1 only and has no login: reach it through SSH
(``ssh -L 8080:127.0.0.1:8080 <computer>``). It reads ``data/history.sqlite`` and
never talks to a device nor to the EMS, which runs in another process.
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from smartcampus_ems.config import AppConfig, load_config
from smartcampus_ems.local_store import TIERS

log = logging.getLogger("smartcampus_ems.status_page")

STATIC = Path(__file__).resolve().parent / "static"
MAX_HOURS = 24 * 366
POINTS = 600


def _epoch(column: str) -> str:
    return f"CAST(strftime('%s', {column}) AS INTEGER)"


def open_history(root: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{root / 'data' / 'history.sqlite'}?mode=ro", uri=True, timeout=5)


def state(conn: sqlite3.Connection, config: AppConfig) -> dict[str, Any]:
    rows = conn.execute(
        f"SELECT l.device, COALESCE(d.name, l.device), l.channel, c.label, {_epoch('l.ts')}, l.value, c.unit"
        " FROM ems_latest l"
        " LEFT JOIN ems_devices d ON d.site = l.site AND d.dkey = l.device"
        " LEFT JOIN ems_channels c ON c.device_dkey = l.device AND c.ckey = l.channel"
        " WHERE l.site = ? ORDER BY l.device, l.channel", (config.site,)).fetchall()
    alerts = conn.execute(
        f"SELECT severity, message, {_epoch('opened_at')} FROM ems_alerts"
        " WHERE site = ? AND status = 'active' ORDER BY opened_at", (config.site,)).fetchall()
    return {
        "site": config.site,
        "now": int(time.time()),
        "poll_s": config.poll_interval_s,
        "readings": [
            {"device": d, "device_label": name, "channel": c, "label": label or "", "ts": ts, "value": v, "unit": u or ""}
            for d, name, c, label, ts, v, u in rows
        ],
        "alerts": [{"severity": s, "message": m, "since": t} for s, m, t in alerts],
    }


def series(conn: sqlite3.Connection, config: AppConfig, device: str, channel: str, hours: float) -> dict[str, Any]:
    now = int(time.time())
    start = now - int(hours * 3600)
    step = max(config.poll_interval_s, int(hours * 3600 / POINTS))
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(start))
    # The coarsest averages that are fine enough; the readings themselves for a short range.
    table = next((name for name, seconds in reversed(TIERS) if seconds <= step), None)
    ts, value, known = ("ts_bucket", "SUM(avg_value * cnt) / SUM(cnt)", "cnt > 0") if table \
        else ("ts", "AVG(value)", "value IS NOT NULL")
    points = conn.execute(
        f"SELECT {_epoch(ts)} / ? * ? AS bucket, {value} FROM {table or 'ems_readings'}"
        f" WHERE device = ? AND channel = ? AND {ts} >= ? AND {known} GROUP BY bucket ORDER BY bucket",
        (step, step, device, channel, since)).fetchall()
    return {"from": start, "to": now, "step": step, "points": [[t, round(v, 2)] for t, v in points]}


class Handler(BaseHTTPRequestHandler):
    server_version = "ems-status"
    timeout = 20
    config: AppConfig
    root: Path

    def do_GET(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        try:
            if url.path == "/":
                self._send(200, (STATIC / "status.html").read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/state":
                with closing(open_history(self.root)) as conn:
                    self._json(200, state(conn, self.config))
            elif url.path == "/api/series":
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                try:
                    hours = float(query.get("hours", "24"))
                    device, channel = query["device"], query["channel"]
                except (KeyError, ValueError):
                    self._json(400, {"error": "device, channel and hours are required"})
                    return
                if not 0 < hours <= MAX_HOURS:
                    self._json(400, {"error": f"hours must be in 0..{MAX_HOURS}"})
                    return
                with closing(open_history(self.root)) as conn:
                    self._json(200, series(conn, self.config, device, channel, hours))
            else:
                self._json(404, {"error": "not found"})
        except sqlite3.Error as exc:
            self._json(503, {"error": f"history unavailable: {exc}"})

    def _json(self, code: int, body: dict[str, Any]) -> None:
        self._send(code, json.dumps(body).encode(), "application/json")

    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug(fmt, *args)


def make_server(config: AppConfig, port: int) -> ThreadingHTTPServer:
    handler = type("BoundHandler", (Handler,), {"config": config, "root": config.root})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Status page of a site that runs on one computer (read-only).")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
    with make_server(load_config(), args.port) as server:
        log.info("status page on http://127.0.0.1:%d/", args.port)
        server.serve_forever()


if __name__ == "__main__":
    main()
