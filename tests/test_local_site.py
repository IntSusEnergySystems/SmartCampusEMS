#!/usr/bin/env python3
"""T-LOCAL, whole site: the EMS and its status page as two real processes, on a
fake LOGO!, without broker, server nor MQTT library (tests/fixtures/sites/local).

Run: PYTHONPATH=src python3 -m unittest tests.test_local_site -v
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

from fake_logo import FakeLogo  # noqa: E402

from smartcampus_ems.config import load_config  # noqa: E402

SITE = ROOT / "tests" / "fixtures" / "sites" / "local"
# `python -m <module>` on a computer without paho-mqtt.
RUN = "import runpy, sys; sys.modules['paho'] = None; sys.argv = sys.argv[1:]; runpy.run_module(sys.argv[0], run_name='__main__')"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(what, timeout: float = 20):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            result = what()
            if result:
                return result
        except (OSError, sqlite3.Error):
            pass
        time.sleep(0.1)
    raise AssertionError("timeout")


class LocalSiteTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(SITE, self.root, dirs_exist_ok=True)
        self.logo = FakeLogo()
        self.addCleanup(self.logo.close)
        self.logo.set_sensor(1, 19.25)
        self.logo.memory[1064] = 0b110              # Q2 left on by a crash; Q3 is not ours
        registry = self.root / "config" / "devices.local.yaml"
        devices = yaml.safe_load(registry.read_text(encoding="utf-8"))
        devices["devices"][0]["port"], devices["devices"][1]["port"] = self.logo.port, free_port()
        registry.write_text(yaml.safe_dump(devices), encoding="utf-8")
        self.web_port = free_port()

    def start(self, *command: str) -> subprocess.Popen:
        with open(self.root / f"{command[0]}.log", "wb") as log:
            process = subprocess.Popen(
                [sys.executable, "-W", "ignore", "-c", RUN, *command], stdout=log, stderr=log,
                env={**os.environ, "SMARTCAMPUS_EMS_ROOT": str(self.root), "PYTHONPATH": str(ROOT / "src")})
        self.addCleanup(process.wait)
        self.addCleanup(process.terminate)
        return process

    def get(self, path: str):
        with urllib.request.urlopen(f"http://127.0.0.1:{self.web_port}{path}", timeout=5) as reply:
            return json.load(reply)

    def status(self, command_id: int) -> tuple:
        conn = sqlite3.connect(self.root / "data" / "control.sqlite")
        try:
            return conn.execute("SELECT status, result FROM ems_commands WHERE id = ?", (command_id,)).fetchone()
        finally:
            conn.close()

    def order(self, command: str, control: str) -> int:
        conn = sqlite3.connect(self.root / "data" / "control.sqlite", timeout=5)
        try:
            with conn:
                return conn.execute("INSERT INTO ems_commands (site, device, command, params) VALUES ('local', 'base1', ?, ?)",
                                    (command, json.dumps({"control": control}))).lastrowid
        finally:
            conn.close()

    def test_readings_commands_page_and_console(self) -> None:
        ems = self.start("smartcampus_ems")
        wait_for(lambda: (self.root / "data" / "history.sqlite").exists())
        self.start("smartcampus_ems.status_page", "--control", "--port", str(self.web_port))
        state = wait_for(lambda: (s := self.get("/api/state"))["readings"] and s)

        shown = {(r["device"], r["channel"]): r for r in state["readings"]}
        self.assertEqual(sorted(shown), [("base1", "am1"), ("base1", "am2"), ("base1", "am3"),
                                         ("base1", "q2"), ("base2", "am8"),
                                         *(("thermostats", c) for c in ("attic_open", "attic_present", "attic_setpoint",
                                                                        "attic_temperature", "living_open", "living_setpoint"))])
        tank = shown["base1", "am1"]
        self.assertEqual((tank["label"], tank["device_label"], tank["unit"]), ("Ballon tampon", "Base 1", "°C"))
        self.assertAlmostEqual(tank["value"], 19.7, delta=0.06)        # with its offset
        self.assertEqual(shown["base1", "q2"]["value"], 0)
        self.assertIsNone(shown["base2", "am8"]["value"])
        self.assertEqual([a["message"] for a in state["alerts"]], ["1 base(s) sur 2 : Base 2"])
        self.assertEqual(self.logo.memory[1064], 0b100)

        for hours in (6, 24 * 7):                   # the readings, then the averages
            series = wait_for(lambda h=hours: (s := self.get(f"/api/series?device=base1&channel=am1&hours={h}"))["points"] and s)
            self.assertAlmostEqual(series["points"][0][1], tank["value"], places=2)
        for path, code in (("/api/series?device=base1&channel=am1&hours=0", 400), ("/etc/passwd", 404)):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                self.get(path)
            self.assertEqual(refused.exception.code, code)
            refused.exception.close()

        on = self.order("on", "q2")
        wait_for(lambda: self.logo.memory[1064] == 0b110)
        wait_for(lambda: self.status(on)[0] == "done")
        refused_id = self.order("on", "q3")         # not in `outputs`
        wait_for(lambda: self.status(refused_id)[0] == "failed")
        # Given back from the page; the relay nobody declared is not on it.
        self.assertEqual([(c["label"], c["held"]["mode"]) for c in self.get("/api/control")["controls"]],
                         [("Circulateur", "on")])
        order = urllib.request.Request(
            f"http://127.0.0.1:{self.web_port}/api/order", headers={"X-Requested-With": "XMLHttpRequest"},
            data=json.dumps({"device": "base1", "control": "q2", "mode": "none"}).encode())
        with urllib.request.urlopen(order, timeout=5) as reply:
            off = json.load(reply)["id"]
        wait_for(lambda: self.status(off)[0] == "done")
        wait_for(lambda: self.logo.memory[1064] == 0b100)

        # The rooms: decided and shown, a setting changed from the page, no relay moved.
        rooms = {r["id"]: r for r in self.get("/api/state")["thermostats"]["rooms"]}
        self.assertEqual([(r["temperature"], r["open"], r["setpoint"], r["simulated"]) for r in rooms.values()],
                         [(tank["value"], tank["value"] <= 19.7, 20.0, False), (15.0, True, 20.0, True)])
        with urllib.request.urlopen(f"http://127.0.0.1:{self.web_port}/rooms", timeout=5) as reply:
            self.assertIn(b"s.thermostats.rooms", reply.read())
        self.assertEqual(self.get("/api/state")["pages"], [{"path": "/rooms", "title": "Pièces"}])
        order.data = json.dumps({"thermostats": {"room": "living", "comfort": 40}}).encode()
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(order, timeout=5)
        self.assertEqual(refused.exception.code, 400)
        refused.exception.close()
        order.data = json.dumps({"thermostats": {"season": "summer"}}).encode()
        with urllib.request.urlopen(order, timeout=5) as reply:
            season = json.load(reply)["id"]
        wait_for(lambda: self.status(season) == ("done", "saison : summer"))
        wait_for(lambda: [r["open"] for r in self.get("/api/state")["thermostats"]["rooms"]] == [False, False])
        self.assertEqual(self.logo.memory[1064], 0b100)

        console = subprocess.run(
            [sys.executable, ROOT / "scripts" / "ems-top", "--once", "--file", self.root / "run" / "snapshot.json"],
            capture_output=True, text=True, timeout=20, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(console.returncode, 0, console.stdout + console.stderr)
        self.assertIn("Ballon tampon", console.stdout)
        self.assertIn("Séjour : consigne", console.stdout)

        ems.terminate()
        self.assertEqual(ems.wait(timeout=10), 0)
        journal = (self.root / "smartcampus_ems.log").read_text(encoding="utf-8")
        self.assertNotIn("Traceback", journal)


class ChoiceTest(unittest.TestCase):
    def load(self, line: str):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "config").mkdir()
            (Path(tmp) / "config" / "config.yaml").write_text(f"site: x\n{line}\n", encoding="utf-8")
            (Path(tmp) / "config" / "devices.x.yaml").write_text("devices: []\n", encoding="utf-8")
            with unittest.mock.patch.dict(os.environ, SMARTCAMPUS_EMS_ROOT=tmp):
                return load_config()

    def test_mqtt_unless_told_otherwise(self) -> None:
        self.assertEqual(self.load("").transport, "mqtt")
        self.assertEqual(self.load("transport: local").transport, "local")

    def test_an_unknown_transport_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "transport: sqlite.*mqtt, local"):
            self.load("transport: sqlite")

    def test_mqtt_without_its_library_says_so(self) -> None:
        from smartcampus_ems.transport import mqtt_transport
        with unittest.mock.patch.object(mqtt_transport, "mqtt", None), \
                self.assertRaisesRegex(RuntimeError, "paho-mqtt"):
            mqtt_transport.MqttTransport("x", None)


if __name__ == "__main__":
    unittest.main()
