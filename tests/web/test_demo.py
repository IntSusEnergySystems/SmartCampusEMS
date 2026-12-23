#!/usr/bin/env python3
"""T-DEMO: a site nobody wrote code for, from its devices to its pages (ROADMAP R3e).

The real collector, broker, bridge, database, PHP and page scripts; only the
devices are simulated (tests/fixtures/sites/demo/house.py). The site is three
YAML files: no SQL, no PHP, no JavaScript names it.

Started by run.sh, which gives the database and serves the pages. Needs
mosquitto and node.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "tests" / "fixtures" / "sites" / "demo"
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "server"), str(SITE)]

import bridge  # noqa: E402
import pymysql  # noqa: E402
from house import HOUSE  # noqa: E402  (registers the simulated device types)

from smartcampus_ems.collector import Collector  # noqa: E402
from smartcampus_ems.config import load_config  # noqa: E402

BASE = os.environ.get("EMS_DEMO_BASE", "http://127.0.0.1:8085")
DB = {k: os.environ[f"EMS_DB_{k.upper()}"] for k in ("host", "user", "pass", "name")}


def call(path: str, body: dict | None = None) -> dict[str, Any]:
    request = urllib.request.Request(BASE + path, headers={"X-Requested-With": "XMLHttpRequest"},
                                     data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.loads(answer.read())


def wait(what: str, ready: Callable[[], Any], seconds: float = 20) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := ready():
            return found
        time.sleep(0.1)
    raise AssertionError(f"after {seconds} s, still not: {what}")


def listening(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def draw(what: str, given: Any) -> Any:
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as fh:
        json.dump(given, fh)
        fh.flush()
        out = subprocess.run(["node", str(ROOT / "tests/web/pages/render.js"), what, str(ROOT), fh.name],
                             capture_output=True, text=True, encoding="utf-8", timeout=60)
    if out.returncode:
        raise AssertionError(out.stderr[-3000:])
    return json.loads(out.stdout)


class DemoSiteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        tmp = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        shutil.copytree(SITE / "config", tmp / "config")
        (tmp / "data").mkdir()
        cls.enterClassContext(mock.patch.dict(os.environ, SMARTCAMPUS_EMS_ROOT=str(tmp)))
        cls.enterClassContext(mock.patch("signal.signal"))      # not the main thread

        broker = shutil.which("mosquitto", path=os.environ["PATH"] + ":/usr/sbin")
        if not broker:
            raise RuntimeError("T-DEMO needs mosquitto")
        port = free_port()
        cls.start_process([broker, "-p", str(port)])
        wait("the broker listens", lambda: listening(port))

        relay = bridge.EmsBridge({"mqtt": {"host": "127.0.0.1", "port": port, "tls": False,
                                           "username": "bridge", "password": ""},
                                  "db": DB, "bridge": {"poll_interval_sec": 0.2, "batch_flush_sec": 0.2}})
        cls.start_thread(relay.run, relay.stop)

        config = load_config()
        config.mqtt.port = port
        cls.collector = Collector(config)
        cls.start_thread(cls.collector.run, cls.stop_collector)
        wait("three cycles are in the database",
             lambda: len(cls.sql("SELECT DISTINCT ts FROM ems_readings WHERE site = 'demo'")) >= 3)
        wait("the catalogue is in the database",
             lambda: cls.sql("SELECT 1 FROM ems_devices WHERE site = 'demo'"))

    @classmethod
    def stop_collector(cls) -> None:
        cls.collector._running = False
        cls.collector._wake.set()

    @classmethod
    def start_process(cls, command: list[str]) -> None:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.addClassCleanup(process.wait, 10)
        cls.addClassCleanup(process.terminate)

    @classmethod
    def start_thread(cls, run: Callable[[], None], stop: Callable[[], None]) -> None:
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 10)
        cls.addClassCleanup(stop)

    @staticmethod
    def sql(statement: str) -> tuple:
        db = pymysql.connect(host=DB["host"], user=DB["user"], password=DB["pass"], database=DB["name"])
        with db, db.cursor() as cur:
            cur.execute(statement)
            return cur.fetchall()

    # ------------------------------------------------------------- the pages

    def overview(self) -> tuple[str, dict[str, str]]:
        """The page as one line of text, and what each node of the drawing says."""
        answers = {a: call(f"/controldemo/overview-api.php?action={a}") for a in ("layout", "state", "day")}
        answers["devices"] = call("/controldemo/api.php?action=devices")
        page = draw("overview", [{"name": "demo", "site": "demo", "now": answers["state"]["now"],
                                  "answers": answers}])["demo"]
        self.assertEqual(page["toast"], "")
        self.assertEqual(len(page["charts"]), 1)
        text = " ".join(line.strip() for line in page["page"])
        self.assertNotIn("undefined", text)
        nodes = {}
        for part in text.split('class="dn dn--')[1:]:
            value, unit, caption = re.search(
                r'"dn__value"[^>]*> <tspan> (\S+) <tspan[^>]*> (\S+) <text class="dn__cap[^>]*> (.+?) <', part).groups()
            nodes[part.split('"')[0]] = f"{value} {unit} {caption}"
        return text, nodes

    def charge(self) -> float:
        return -call("/controldemo/overview-api.php?action=state")["values"]["demo_store"]["power"]

    def test_the_registry_describes_the_devices(self) -> None:
        rows = self.sql("SELECT dkey, name, parent, roles FROM ems_devices WHERE site = 'demo' ORDER BY dkey")
        held = {dkey: (name, parent, [(r["role"], r["channel"], r["sign"]) for r in json.loads(roles)])
                for dkey, name, parent, roles in rows}
        self.assertEqual(held, {
            "demo_boiler": ("Chaudière", None, []),
            "demo_grid": ("Compteur général", None, [("grid", "power", 1)]),
            "demo_kitchen": ("Cuisine", "demo_grid", [("circuit", "power", 1)]),
            "demo_solar": ("Onduleur PV", None, [("pv", "power", 1)]),
            "demo_store": ("Batterie", None, [("battery", "power", -1)])})

    def test_the_overview_shows_the_flows(self) -> None:
        text, nodes = self.overview()
        # From the roles alone, the battery's sign turned; nobody measures the house.
        self.assertEqual(nodes, {"pv": "3,00 kW production", "grid": "300 W soutirage",
                                 "battery": "1,00 kW en charge", "house": "2,30 kW consommation"})
        self.assertIn("Maison de démonstration", text)
        self.assertIn("60 % · 6,0 kWh", text)

    def test_the_monitoring_page_shows_its_dashboards(self) -> None:
        layout = call("/api/monitoring.php?action=layout")
        self.assertEqual([s["site"] for s in layout["sites"]], ["demo"])
        nav = " ".join(line.strip() for line in draw("monitoring", layout)["nav"])
        self.assertRegex(nav, r"Démo — maison .*#demo-meters.* Compteurs .*#demo-battery.* Batterie")
        latest = {(device, channel): (r["value"], r["unit"])
                  for device, channels in call("/api/monitoring.php?action=latest&site=demo")["data"].items()
                  for channel, r in channels.items()}
        self.assertEqual(latest, {("demo_grid", "power"): (300, "W"), ("demo_kitchen", "power"): (700, "W"),
                                  ("demo_solar", "power"): (3000, "W"), ("demo_store", "power"): (-1000, "W"),
                                  ("demo_store", "soc"): (60, "%"), ("demo_boiler", "room"): (18, "°C"),
                                  ("demo_boiler", "pump"): (0, "code")})
        series = call("/api/monitoring.php?action=series&device=demo_store&channels=power,soc&range=day")
        self.assertTrue(series["available"], series)

    def send(self, device: str, control: str, mode: str, **more: Any) -> dict[str, Any]:
        """A setpoint from the page, answered by the collector; its row's params."""
        queued = call("/controldemo/api.php?action=set",
                      {"device": device, "control": control, "mode": mode, **more})
        rows = wait(f"{control} {mode} is done", lambda: self.sql(
            f"SELECT params FROM ems_commands WHERE id = {int(queued['id'])} AND status = 'done'"))
        return json.loads(rows[0][0])

    def test_the_other_kinds_of_controls(self) -> None:
        """T-CTRL: decimals and on/off, through the API, database, bridge, file and back."""
        def held() -> dict[str, Any]:
            setpoints = call("/controldemo/api.php?action=setpoint").get("setpoints") or {}
            # PHP writes an empty {} as []
            return {cid: (e["mode"], e["params"] or {}) for cid, e in setpoints.get("demo_boiler", {}).items()}

        want = {"room": ("temperature", {"temperature_c": 20.5}), "pump": ("on", {}), "program": ("off", {})}
        try:
            self.assertEqual(self.send("demo_boiler", "room", "temperature", value=20.5),
                             {"control": "room", "value": 20.5})
            self.assertEqual(self.send("demo_boiler", "pump", "on"), {"control": "pump"})
            self.send("demo_boiler", "program", "off")
            wait("the three are held", lambda: held() == want)
            self.assertEqual(HOUSE.boiler, {"room": 20.5, "pump": 1, "program": "off"})
            wait("the measures follow", lambda: call("/controldemo/overview-api.php?action=state")["values"]
                 ["demo_boiler"] == {"room": 20.5, "pump": 1})
            answers = {a: call(f"/controldemo/api.php?action={a}")
                       for a in ("devices", "setpoint", "schedule", "history")}
            answers["latest"] = call("/api/monitoring.php?action=latest&site=demo")
            page = " ".join(line.strip() for line in draw("control", [{
                "name": "p", "site": "demo", "now": time.time(), "answers": answers,
                "hash": "#demo_boiler/room"}])["p"]["page"])
            self.assertIn("Séjour · Température 20,5 °C", page)
            self.assertIn("Circulateur · Marche", page)
            self.assertIn("Programme · Arrêt", page)
        finally:
            for control in want:
                self.send("demo_boiler", control, "none")
            wait("the boiler is at rest", lambda: HOUSE.boiler == type(HOUSE)().boiler and not held())

    def test_what_the_api_refuses(self) -> None:
        for control, mode, value, why in (
                ("room", "temperature", 26, "value must be 5..25.5 °C"), ("room", "temperature", 4.9, "5..25.5"),
                ("room", "temperature", "warm", "requires a numeric value"), ("room", "on", None, "not allowed"),
                ("pump", "charge", 100, "not allowed"), ("program", "turbo", None, "not allowed"),
                ("", "off", None, "ambiguous")):
            with self.subTest(control=control, mode=mode, value=value):
                with self.assertRaises(urllib.error.HTTPError) as refused:
                    call("/controldemo/api.php?action=set",
                         {"device": "demo_boiler", "control": control, "mode": mode, "value": value})
                with refused.exception as answer:
                    self.assertEqual(answer.code, 400)
                    self.assertIn(why, json.loads(answer.read())["error"])

    def test_a_setpoint_reaches_the_device_and_the_page(self) -> None:
        try:
            params = self.send("demo_store", "battery", "charge", value=2000.7)
            self.assertEqual(json.dumps(params), '{"value": 2000, "control": "battery"}')   # a power stays whole
            wait("the battery charges 2 kW", lambda: self.charge() == 2000)
            self.assertEqual(self.overview()[1], {
                "pv": "3,00 kW production", "grid": "1,30 kW soutirage",
                "battery": "2,00 kW en charge", "house": "2,30 kW consommation"})
        finally:
            self.send("demo_store", "battery", "none")
            wait("the battery is back to its own charge", lambda: self.charge() == HOUSE.OWN_CHARGE)


if __name__ == "__main__":
    unittest.main()
