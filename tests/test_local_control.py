#!/usr/bin/env python3
"""T-LOCAL-CTRL: orders from the page of a local site (ROADMAP E2): what is accepted,
what is refused, who may send one, and what the device receives.

The simulated devices of the demo site, the real collector and the real page server,
without broker.

Run: PYTHONPATH=src python3 -m unittest tests.test_local_control -v
"""

from __future__ import annotations

import http.client
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
SITE = ROOT / "tests" / "fixtures" / "sites" / "demo"
sys.path[:0] = [str(ROOT / "src"), str(SITE)]

from smartcampus_ems.collector import Collector  # noqa: E402
from smartcampus_ems.config import load_config  # noqa: E402
from smartcampus_ems.drivers import DRIVER_TYPES  # noqa: E402
from smartcampus_ems.local_control import LocalControl, OrderRefused  # noqa: E402
from smartcampus_ems.local_store import History  # noqa: E402
from smartcampus_ems.status_page import make_server, open_history  # noqa: E402

# The simulated device types exist during these tests only: others go through all types.
with mock.patch.dict(DRIVER_TYPES):
    from house import HOUSE
    SIMULATED = {name: cls for name, cls in DRIVER_TYPES.items() if name.startswith("demo_")}

BATTERY = {"device": "demo_store", "control": "battery"}
PUMP = {"device": "demo_boiler", "control": "pump"}
ROOM = {"device": "demo_boiler", "control": "room"}
PROGRAM = {"device": "demo_boiler", "control": "program"}


class Site(unittest.TestCase):
    def setUp(self) -> None:
        types = mock.patch.dict(DRIVER_TYPES, SIMULATED)
        types.start()
        self.addCleanup(types.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        shutil.copytree(SITE / "config", self.root / "config")
        config = {"site": "demo", "transport": "local", "poll_interval_s": 1, "realtime": True}
        (self.root / "config" / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        with mock.patch.dict(os.environ, SMARTCAMPUS_EMS_ROOT=str(self.root)):
            self.config = load_config()
        history = History(self.root / "data" / "history.sqlite")
        self.addCleanup(history.close)
        self.history = history

    def queue(self) -> list[tuple]:
        conn = sqlite3.connect(self.root / "data" / "control.sqlite")
        try:
            return [(d, c, json.loads(p), at) for d, c, p, at in conn.execute(
                "SELECT device, command, params, execute_at FROM ems_commands ORDER BY id")]
        finally:
            conn.close()


class OrderTest(Site):
    def setUp(self) -> None:
        super().setUp()
        self.control = LocalControl(self.config)
        self.addCleanup(self.control.close)
        conn = open_history(self.root)
        self.addCleanup(conn.close)
        self.conn = conn

    def order(self, target: dict, **body) -> tuple:
        self.control.order({**target, **body}, self.conn)
        return self.queue()[-1][1:3]

    def mirror(self, setpoints: dict) -> None:
        self.history.write_setpoint({"site": "demo", "setpoints": setpoints})

    def shown(self) -> dict[str, dict]:
        return {c["control"]: c for c in self.control.describe(self.conn)["controls"]}

    def test_accepted(self) -> None:
        for target, body, expected in (
            (BATTERY, {"value": 1500}, ("charge", {"control": "battery", "value": 1500})),
            (BATTERY, {"value": -5000, "target_soc": 20}, ("discharge", {"control": "battery", "value": 5000, "target_soc": 20})),
            (BATTERY, {"value": 0}, ("none", {"control": "battery"})),          # 0 gives the control back
            (BATTERY, {"mode": "none"}, ("none", {"control": "battery"})),
            (PUMP, {"mode": "on", "duration_s": 3600}, ("on", {"control": "pump", "duration_s": 3600})),
            (PUMP, {"mode": "off"}, ("off", {"control": "pump"})),              # off is a setpoint
            (ROOM, {"value": 20.5}, ("temperature", {"control": "room", "value": 20.5})),
            (PROGRAM, {"mode": "eco"}, ("eco", {"control": "program"})),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.order(target, **body), expected)

    def test_refused_and_nothing_queued(self) -> None:
        now = time.time()
        for target, body in (
            ({"device": "demo_grid", "control": ""}, {"mode": "on"}), ({"device": "nobody"}, {"mode": "none"}),
            ({"device": "demo_boiler"}, {"mode": "none"}), ({}, {}),
            (BATTERY, {"value": 5001}), (BATTERY, {"value": -5001}), (BATTERY, {"value": "1000"}),
            (BATTERY, {"value": True}), (BATTERY, {"value": float("nan")}), (BATTERY, {"value": float("inf")}),
            (BATTERY, {}), (BATTERY, {"mode": "charge"}),                       # needs its value
            (BATTERY, {"value": 100, "target_soc": 5}), (ROOM, {"value": 20, "target_soc": 50}),
            (ROOM, {"value": 25.6}), (ROOM, {"value": 4}), (ROOM, {"mode": "temperature"}),
            (PUMP, {}), (PUMP, {"mode": "eco"}), (PUMP, {"value": 1}), (PUMP, {"mode": "pump_on"}),
            (PUMP, {"mode": "on", "duration_s": 0}), (PUMP, {"mode": "on", "duration_s": 10**9}),
            (PUMP, {"mode": "on", "at": now - 3600}), (PUMP, {"mode": "on", "at": now + 8 * 86400}),
            (PUMP, {"mode": "on", "at": "18:00"}), (PUMP, {"mode": "on", "note": "x"}),
            (PUMP, {"pilot": "auto"}),                                          # no strategy here
        ):
            with self.subTest(target=target, body=body), self.assertRaises(OrderRefused):
                self.control.order({**target, **body}, self.conn)
        self.assertEqual(self.queue(), [])

    def test_no_thermostat_here(self) -> None:
        with self.assertRaisesRegex(OrderRefused, "aucun thermostat"):
            self.control.order({"thermostats": {"season": "away"}}, self.conn)

    def test_a_planned_order_waits_and_can_be_withdrawn_once(self) -> None:
        at = int(time.time()) + 3600
        number = self.control.order({**PUMP, "mode": "on", "at": at}, self.conn)
        self.assertEqual(self.queue()[0][3], time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(at)))
        orders = self.control.describe(self.conn)["orders"]
        self.assertEqual([(o["id"], o["status"], o["at"]) for o in orders], [(number, "pending", at)])
        self.control.cancel(number)
        for bad in (number, 99, "1", None, True):
            with self.subTest(bad), self.assertRaises(OrderRefused):
                self.control.cancel(bad)
        self.assertEqual(self.control.describe(self.conn)["orders"][0]["status"], "cancelled")

    def test_what_holds_a_control(self) -> None:
        self.assertIsNone(self.shown()["pump"]["held"])
        self.mirror({"demo_store": {"battery": {"command": "battery_discharge", "params": {"power_w": 800},
                                                "mode": "discharge", "expires_at": "2027-01-01T10:00:00"}},
                     "demo_boiler": {"pump": {"command": "pump_off", "params": {}, "mode": "off", "source": "script"}}})
        shown = self.shown()
        self.assertEqual(shown["battery"]["held"], {"mode": "discharge", "value": -800, "until": "2027-01-01T10:00:00", "by_strategy": False})
        self.assertEqual(shown["pump"]["held"], {"mode": "off", "value": None, "until": None, "by_strategy": True})

    def test_an_automatic_control_takes_no_manual_order(self) -> None:
        """The EMS would answer « done » and the setpoint would sleep in its file."""
        self.mirror({"_strategy": {"pilot": {"demo_boiler/pump": "auto"}}})
        self.assertEqual({k: c["pilot"] for k, c in self.shown().items()},
                         {"battery": "manual", "pump": "auto", "room": "manual", "program": "manual"})
        with self.assertRaisesRegex(OrderRefused, "automatique"):
            self.order(PUMP, mode="on")
        self.assertEqual(self.order(PUMP, pilot="manual"), ("pilot", {"control": "pump", "pilot": "manual"}))
        self.assertEqual(self.order(ROOM, value=20)[0], "temperature")
        with self.assertRaises(OrderRefused):
            self.order(PUMP, pilot="robot")

    def test_a_relay_without_control_block_is_not_offered(self) -> None:
        for device in self.config.devices:
            device.control.clear()
        control = LocalControl(self.config)
        self.addCleanup(control.close)
        self.assertEqual(control.describe(self.conn)["controls"], [])
        with self.assertRaises(OrderRefused):
            control.order({**PUMP, "mode": "on"}, self.conn)


class ServerTest(Site):
    def serve(self, control: bool = True) -> int:
        server = make_server(self.config, 0, control)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def call(self, port: int, path: str, body=None, **headers) -> tuple[int, dict | str]:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(conn.close)
        raw = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
        base = {} if body is None else {"X-Requested-With": "XMLHttpRequest"}
        sent = {k: v for k, v in {**base, **{k.replace("_", "-"): v for k, v in headers.items()}}.items() if v}
        conn.request("GET" if body is None else "POST", path, raw, sent)
        answer = conn.getresponse()
        text = answer.read().decode()
        return answer.status, json.loads(text) if "json" in answer.headers["Content-Type"] else text

    def test_read_only_unless_asked(self) -> None:
        port = self.serve(control=False)
        for path in ("/commande", "/api/control"):
            self.assertEqual(self.call(port, path)[0], 404)
        for path in ("/api/order", "/api/cancel"):
            self.assertEqual(self.call(port, path, {**PUMP, "mode": "on"})[0], 404)
        self.assertEqual(self.call(port, "/api/state")[1]["control"], False)
        self.assertFalse((self.root / "data" / "control.sqlite").exists())

    def test_pages_and_files(self) -> None:
        port = self.serve()
        for path in ("/", "/commande", "/jours", "/page.css", "/page.js"):
            self.assertEqual(self.call(port, path)[0], 200, path)
        for path in ("/control.html", "/../config/config.yaml", "/static/page.js", "/api/order",
                     "/strategie", "/api/script"):                      # no strategy on this site
            self.assertEqual(self.call(port, path)[0], 404, path)

    def test_only_our_page_can_send_an_order(self) -> None:
        port = self.serve()
        order = {**PUMP, "mode": "on"}
        for headers in (
            {"X_Requested_With": ""},                                   # a form of another site
            {"Origin": "https://example.org"}, {"Origin": "null"}, {"Origin": "http://localhost:1"},
            {"Host": "example.org"}, {"Host": f"example.org:{port}", "Origin": f"http://example.org:{port}"},
            {"Host": "127.0.0.1.example.org"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.call(port, "/api/order", order, **headers)[0], 403)
        self.assertEqual(self.queue(), [])
        for headers in ({}, {"Origin": f"http://127.0.0.1:{port}"},
                        {"Host": "localhost:9000", "Origin": "http://localhost:9000"}):    # an SSH tunnel
            with self.subTest(headers=headers):
                self.assertEqual(self.call(port, "/api/order", order, **headers)[0], 200)

    def test_figures_per_day(self) -> None:
        yesterday = datetime.combine(date.today() - timedelta(days=1), datetime.min.time())
        for minute in range(60):
            at = (yesterday + timedelta(hours=12, minutes=minute)).astimezone(timezone.utc)
            self.history.write_telemetry({"site": "demo", "ts": at.isoformat(), "readings": [
                {"device": "demo_grid", "channel": "p", "unit": "W", "value": 600.0},
                {"device": "demo_grid", "channel": "open", "unit": "°C", "value": 187.0 if minute == 9 else None}]})
        self.history.update_days((yesterday + timedelta(days=3)).timestamp())
        port = self.serve(control=False)
        status, answer = self.call(port, "/api/days?days=7")
        self.assertEqual((status, answer["to"]), (200, yesterday.date().isoformat()))
        (channel,) = answer["channels"]
        self.assertEqual((channel["device"], channel["channel"]), ("demo_grid", "p"))
        self.assertEqual([(d, f["plus_kwh"], f["hours"]) for d, f in channel["days"]],
                         [(yesterday.date().isoformat(), 0.6, 1.0)])
        self.assertEqual(answer["left_out"], ["demo_grid · open"])          # one false reading
        for bad in ("0", "367", "-1", "x", "1e3", "9" * 5000):
            self.assertEqual(self.call(port, f"/api/days?days={bad}")[0], 400, bad[:9])

    def test_bad_requests(self) -> None:
        port = self.serve()
        for body in (b"", b"{", b"[]", b"\xff", b'"x"', json.dumps({"x": "y" * 5000}).encode()):
            with self.subTest(body=body[:9]):
                self.assertEqual(self.call(port, "/api/order", body)[0], 400)
        status, answer = self.call(port, "/api/order", {**BATTERY, "value": 9999})
        self.assertEqual((status, answer), (400, {"error": "la valeur doit être entre -5000 et 5000 W"}))

    def test_from_the_page_to_the_device_and_back(self) -> None:
        ems = Collector(self.config)
        runner = threading.Thread(target=ems.run, daemon=True)
        with mock.patch("signal.signal"):
            runner.start()
            self.addCleanup(runner.join, 10)
            self.addCleanup(lambda: ems._handle_signal(15, None))
            port = self.serve()

            def until(ready) -> None:
                end = time.monotonic() + 15
                while not ready():
                    self.assertLess(time.monotonic(), end, "timeout")
                    time.sleep(0.05)

            def held(control: str) -> dict | None:
                return next(c["held"] for c in self.call(port, "/api/control")[1]["controls"] if c["control"] == control)

            for target, body, reached in (
                (PUMP, {"mode": "on"}, lambda: HOUSE.boiler["pump"] == 1),
                (ROOM, {"value": 20.5}, lambda: HOUSE.boiler["room"] == 20.5),
                (BATTERY, {"value": -2000}, lambda: HOUSE.charge == -2000),
            ):
                self.assertEqual(self.call(port, "/api/order", {**target, **body})[0], 200)
                until(reached)
                until(lambda t=target: held(t["control"]))
            self.assertEqual(held("battery")["value"], -2000)
            for target in (PUMP, ROOM, BATTERY):
                self.call(port, "/api/order", {**target, "mode": "none"})
            until(lambda: HOUSE.boiler["pump"] == 0 and HOUSE.boiler["room"] == 18.0 and HOUSE.charge == HOUSE.OWN_CHARGE)
            until(lambda: not any(held(c) for c in ("pump", "room", "battery")))
            until(lambda: {o["status"] for o in self.call(port, "/api/control")[1]["orders"]} == {"done"})


if __name__ == "__main__":
    unittest.main()
