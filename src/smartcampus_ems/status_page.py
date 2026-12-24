"""The pages of a site with ``transport: local``:

    python -m smartcampus_ems.status_page [--port 8080] [--control]

    /                                     readings, active alerts, curves
    /api/state                            latest value of every channel, active alerts
    /api/series?device=&channel=&hours=   averaged curve (about 600 points at most)
    /jours, /api/days?days=               figures of the days that are over
    /<name>                               pages/<name>.html of the site, listed under `pages:`
    /<folder>/...                         the files of pages/<folder>/, listed there too

and only with --control (local_control.py, local_scripts.py):

    /commande                             the control page
    /api/control                          controls, what holds them, last orders
    POST /api/order, /api/cancel          queue an order, withdraw a waiting one
    POST /api/login, /api/logout          local_auth.py
    /strategie                            the editor of the site's strategy, when the site has one
    /api/script, /api/script?version=     its state and versions, one text; POST: save, or restart it

Listens on 127.0.0.1 only: reach it through SSH (``ssh -L 8080:127.0.0.1:8080 <computer>``)
or an HTTPS proxy. Reading needs no login; orders do, as soon as there is an account.
It reads ``data/history.sqlite``, adds orders to ``data/control.sqlite``, and never talks to a device nor to the EMS, which
runs in another process.
"""

from __future__ import annotations

import argparse
import json
import logging
import mimetypes
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from datetime import date, timedelta
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from smartcampus_ems.config import AppConfig, ems_root, load_config
from smartcampus_ems.local_auth import Login, LoginRefused, Origin, manage
from smartcampus_ems.local_control import LocalControl, OrderRefused
from smartcampus_ems.local_scripts import MAX_POST, LocalScripts
from smartcampus_ems.local_store import TIERS
from smartcampus_ems.thermostats import describe

log = logging.getLogger("smartcampus_ems.status_page")

STATIC = Path(__file__).resolve().parent / "static"
MAX_HOURS = 24 * 366
MAX_DAYS = 366
MIN_HOURS = 1.0
POINTS = 600
MAX_BODY = 4096
FILES = {"/": ("status.html", "text/html"), "/jours": ("days.html", "text/html"), "/page.css": ("page.css", "text/css"),
         "/page.js": ("page.js", "text/javascript")}
CONTROL_FILES = {"/commande": ("control.html", "text/html")}
SCRIPT_FILES = {"/strategie": ("strategy.html", "text/html")}
SESSION_POSTS = ("/api/login", "/api/logout")
POSTS = ("/api/order", "/api/cancel", "/api/script", *SESSION_POSTS)


def _epoch(column: str) -> str:
    return f"CAST(strftime('%s', {column}) AS INTEGER)"


def open_history(root: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{root / 'data' / 'history.sqlite'}?mode=ro", uri=True, timeout=5)


def state(conn: sqlite3.Connection, config: AppConfig, control: bool = False) -> dict[str, Any]:
    rows = conn.execute(
        f"SELECT l.device, COALESCE(d.name, l.device), l.channel, c.label, {_epoch('l.ts')}, l.value, c.unit"
        " FROM ems_latest l"
        " LEFT JOIN ems_devices d ON d.site = l.site AND d.dkey = l.device"
        " LEFT JOIN ems_channels c ON c.device_dkey = l.device AND c.ckey = l.channel"
        " WHERE l.site = ? ORDER BY l.device, l.channel", (config.site,)).fetchall()
    alerts = conn.execute(
        f"SELECT severity, message, {_epoch('opened_at')} FROM ems_alerts"
        " WHERE site = ? AND status = 'active' ORDER BY opened_at", (config.site,)).fetchall()
    body = {
        "site": config.site,
        "now": int(time.time()),
        "poll_s": config.poll_interval_s,
        "control": control,
        "pages": [{"path": "/" + name.removesuffix(".html"), "title": title} for name, title in config.pages],
        "readings": [
            {"device": d, "device_label": name, "channel": c, "label": label or "", "ts": ts, "value": v, "unit": u or ""}
            for d, name, c, label, ts, v, u in rows
        ],
        "alerts": [{"severity": s, "message": m, "since": t} for s, m, t in alerts],
    }
    if config.thermostats:
        row = conn.execute("SELECT setpoints FROM ems_setpoint WHERE site = ?", (config.site,)).fetchone()
        mirror = json.loads(row[0]).get("_thermostats") if row else None
        body["thermostats"] = describe(config.thermostats, mirror or {}, {(r[0], r[2]): (r[5], r[4]) for r in rows})
    return body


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


def days(conn: sqlite3.Connection, config: AppConfig, count: int) -> dict[str, Any]:
    """The last `count` days: for each channel, [day, figures] (local_store.day_figures).
    An open input gives a false reading now and then: a channel without a single day of
    MIN_HOURS is only named, in `left_out`."""
    yesterday = date.today() - timedelta(days=1)
    first = yesterday - timedelta(days=count - 1)
    known = {(d, c): (name, label or "", unit or "", kind or "") for d, name, c, label, unit, kind in conn.execute(
        "SELECT d.dkey, d.name, c.ckey, c.label, c.unit, c.kind FROM ems_channels c"
        " JOIN ems_devices d ON d.dkey = c.device_dkey WHERE d.site = ?", (config.site,))}
    found: dict[tuple[str, str], list[Any]] = {}
    for device, day, stats in conn.execute(
            "SELECT device, day, stats FROM ems_daily_stats WHERE site = ? AND day >= ? ORDER BY device, day",
            (config.site, first.isoformat())):
        for channel, figures in json.loads(stats).items():
            found.setdefault((device, channel), []).append([day, figures])
    out, left_out = [], []
    for (device, channel), rows in sorted(found.items()):
        name, label, unit, kind = known.get((device, channel), (device, "", "", ""))
        if all(figures["hours"] < MIN_HOURS for _, figures in rows):
            left_out.append(f"{name} · {channel}")
            continue
        out.append({"device": device, "device_label": name, "channel": channel, "label": label,
                    "unit": unit, "kind": kind, "days": rows})
    return {"from": first.isoformat(), "to": yesterday.isoformat(), "channels": out, "left_out": left_out}


class Handler(BaseHTTPRequestHandler):
    server_version = "ems-status"
    timeout = 20
    config: AppConfig
    root: Path
    control: LocalControl | None = None         # None: read-only
    login: Login | None = None                  # with control only
    scripts: LocalScripts | None = None         # with control, on a site with a strategy

    def do_GET(self) -> None:  # noqa: N802
        url = urlsplit(self.path)
        try:
            files = FILES | (CONTROL_FILES if self.control else {}) | (SCRIPT_FILES if self.scripts else {})
            if url.path in files:
                name, kind = files[url.path]
                self._send(200, (STATIC / name).read_bytes(), f"{kind}; charset=utf-8")
            elif (name := f"{url.path[1:]}.html") in dict(self.config.pages):
                self._site_page(name)
            elif f"{url.path[1:].partition('/')[0]}/" in dict(self.config.pages):
                self._folder_file(url.path)
            elif url.path == "/api/state":
                with closing(open_history(self.root)) as conn:
                    self._json(200, state(conn, self.config, self.control is not None)
                               | {"login": self._who(), "strategy": self.scripts is not None})
            elif url.path == "/api/control" and self.control:
                with closing(open_history(self.root)) as conn:
                    self._json(200, self.control.describe(conn))
            elif url.path == "/api/script" and self.scripts:
                self._script(self.scripts, parse_qs(url.query).get("version", [""])[0])
            elif url.path == "/api/days":
                asked = parse_qs(url.query).get("days", ["30"])[0]
                if not asked.isdecimal() or not 0 < int(asked[:9]) <= MAX_DAYS:
                    self._json(400, {"error": f"days must be in 1..{MAX_DAYS}"})
                    return
                with closing(open_history(self.root)) as conn:
                    self._json(200, days(conn, self.config, int(asked)))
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

    def _script(self, scripts: LocalScripts, version: str) -> None:
        """Its text may say more about the site than its readings: for who is logged in."""
        if self.login is None or not self.login.name(self.headers):
            self._json(401, {"error": "se connecter d'abord"})
            return
        try:
            if version:
                self._json(200, scripts.text(version))
                return
            with closing(open_history(self.root)) as conn:
                self._json(200, scripts.describe(conn))
        except OrderRefused as exc:
            self._json(400, {"error": str(exc)})

    def _site_page(self, name: str) -> None:
        try:
            page = (self.root / "pages" / name).read_bytes()
        except OSError:
            self._json(404, {"error": f"pages/{name} is missing"})
            return
        self._send(200, page, "text/html; charset=utf-8")

    def _folder_file(self, path: str) -> None:
        """A file of a folder of the site, as it is on disk (technical notes, photos, PDF):
        nothing outside that folder, no hidden file, no list of its content."""
        folder, _, inside = path[1:].partition("/")
        base = (self.root / "pages" / folder).resolve()
        try:
            wanted = base / unquote(inside)
            file = wanted.resolve()
            if not file.is_relative_to(base) or any(p.startswith(".") for p in file.relative_to(base).parts):
                raise FileNotFoundError
            if file.is_dir():
                if not path.endswith("/"):          # relative links need the final /
                    self.send_response(301)
                    self.send_header("Location", f"{path}/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                file /= "index.html"
            elif path.endswith("/"):
                raise FileNotFoundError
            with file.open("rb") as content:
                info = file.stat()
                date = formatdate(info.st_mtime, usegmt=True)
                known = self.headers.get("If-Modified-Since") == date
                kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
                self.send_response(304 if known else 200)
                if not known:
                    self.send_header("Content-Type", f"{kind}; charset=utf-8" if kind.startswith("text/") else kind)
                    self.send_header("Content-Length", str(info.st_size))
                self.send_header("Last-Modified", date)
                self._common_headers("no-cache")    # kept by the browser, asked again each time
                if not known:
                    shutil.copyfileobj(content, self.wfile)
        except (OSError, ValueError) as exc:
            if isinstance(exc, (ConnectionError, TimeoutError)):
                raise                               # the reader left; no second answer
            self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        self.close_connection = True            # whatever is left of a refused body
        if self.control is None or self.login is None or self.path not in POSTS:
            self._json(404, {"error": "not found"})
            return
        origin = Origin(self.headers, self.config.web_names)
        if not origin.trusted:
            self._json(403, {"error": "ordre refusé : il ne vient pas de cette page"})
            return
        # A script is code that this computer will run: nobody changes it without a login.
        needed = self.path == "/api/script" or self.login.needed(origin.public)
        if self.path not in SESSION_POSTS and needed and not self.login.name(self.headers):
            self._json(401, {"error": "se connecter d'abord"})
            return
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= (MAX_POST if self.path == "/api/script" else MAX_BODY):
                raise ValueError
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:                      # JSON and UTF-8 errors too
            self._json(400, {"error": "ordre illisible"})
            return
        if self.path in SESSION_POSTS:
            self._session(self.login, body, origin.public)
            return
        try:
            if self.path == "/api/cancel":
                self.control.cancel(body.get("id"))
                self._json(200, {"ok": True})
            elif self.path == "/api/script":
                if self.scripts is None:
                    raise OrderRefused("aucune stratégie sur ce site (strategy.enabled)")
                self._json(200, {"id": self.scripts.change(body)})
            else:
                with closing(open_history(self.root)) as conn:
                    self._json(200, {"id": self.control.order(body, conn)})
        except OrderRefused as exc:
            self._json(400, {"error": str(exc)})
        except sqlite3.Error as exc:
            self._json(503, {"error": f"base indisponible : {exc}"})

    def _session(self, login: Login, body: dict[str, Any], public: bool) -> None:
        if self.path == "/api/logout":
            login.close(self.headers)
            self._json(200, {"ok": True}, cookie=login.cookie("", public))
            return
        try:
            token = login.open(str(body.get("name") or ""), str(body.get("password") or ""), public)
        except LoginRefused as exc:
            self._json(403, {"error": str(exc)})
            return
        self._json(200, {"ok": True}, cookie=login.cookie(token, public))

    def _who(self) -> dict[str, Any] | None:
        """None: no order can be given here, so no login."""
        if self.login is None:
            return None
        public = Origin(self.headers, self.config.web_names).public
        return {"needed": self.login.needed(public), "name": self.login.name(self.headers)}

    def _json(self, code: int, body: dict[str, Any], cookie: str = "") -> None:
        self._send(code, json.dumps(body).encode(), "application/json", cookie)

    def _send(self, code: int, body: bytes, kind: str, cookie: str = "") -> None:
        self.send_response(code)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self._common_headers("no-store")
        self.wfile.write(body)

    def _common_headers(self, cache: str) -> None:
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Robots-Tag", "noindex, nofollow")   # should a proxy publish the pages
        self.end_headers()

    def log_message(self, fmt: str, *args: Any) -> None:
        log.debug(fmt, *args)


def make_server(config: AppConfig, port: int, control: bool = False) -> ThreadingHTTPServer:
    orders = LocalControl(config) if control else None
    handler = type("BoundHandler", (Handler,), {
        "config": config, "root": config.root, "control": orders,
        "login": Login(config.root) if control else None,
        "scripts": LocalScripts(config, orders.queue) if orders and config.strategy.enabled else None})
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def main() -> None:
    parser = argparse.ArgumentParser(description="Pages of a site that runs on one computer.")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--control", action="store_true", help="also serve the control page (default: read-only)")
    parser.add_argument("--add-account", metavar="NAME", help="create an account, or change its password, and stop")
    parser.add_argument("--remove-account", metavar="NAME", help="remove an account and stop")
    args = parser.parse_args()
    if args.add_account or args.remove_account:
        sys.exit(manage(ems_root(), args.add_account, args.remove_account))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s [%(name)s] %(message)s")
    with make_server(load_config(), args.port, args.control) as server:
        log.info("status page on http://127.0.0.1:%d/ (%s)", args.port,
                 "with control" if args.control else "read-only")
        server.serve_forever()


if __name__ == "__main__":
    main()
