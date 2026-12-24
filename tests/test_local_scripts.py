#!/usr/bin/env python3
"""T-LOCAL-SCRIPT: the strategy of a local site from its page: who may see and change it,
its versions, and a new text that reaches the running EMS.

Run: PYTHONPATH=src python3 -m unittest tests.test_local_scripts -v
"""

from __future__ import annotations

import logging
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_local_auth as auth  # noqa: E402
import test_local_control as control  # noqa: E402

from smartcampus_ems.collector import Collector  # noqa: E402
from smartcampus_ems.config import StrategyConfig  # noqa: E402
from smartcampus_ems.local_auth import Accounts  # noqa: E402
from smartcampus_ems.strategy.runtime import sha256  # noqa: E402

FIRST = "def step(ems):\n    pass  # à la main\n"
PUMP_ON = 'def step(ems):\n    ems.log("pompe")\n    ems.control("demo_boiler", "pump").on()\n'


class ScriptTest(control.Site):
    serve = control.ServerTest.serve
    ask = auth.LoginTest.ask

    def setUp(self) -> None:
        super().setUp()
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.config.web_names = (auth.PUBLIC,)
        self.path = self.root / "data" / "strategy.demo.py"
        self.config.strategy = StrategyConfig(enabled=True, path=self.path, pilot_path=self.root / "data" / "pilot.yaml")
        self.path.write_text(FIRST, encoding="utf-8")
        self.port = self.serve()
        Accounts(self.root).add("anne", auth.PASSWORD)
        self.cookie = self.ask(self.port, "/api/login", {"name": "anne", "password": auth.PASSWORD})[2].split(";")[0]

    def call(self, path: str, body=None, cookie: str | None = None, **headers) -> tuple[int, dict]:
        return self.ask(self.port, path, body, self.cookie if cookie is None else cookie, **headers)[:2]

    def test_only_for_who_is_logged_in(self) -> None:
        good = {"body": PUMP_ON, "base": sha256(FIRST)}
        for remove in (False, True):            # also without any account, on the computer itself
            if remove:
                Accounts(self.root).remove("anne")
            for path, body in (("/api/script", None), ("/api/script?version=live", None),
                               ("/api/script", good), ("/api/script", {"reload": True})):
                for headers in ({}, auth.OUTSIDE):
                    with self.subTest(path=path, body=body, account=not remove, headers=headers):
                        status, answer = self.call(path, body, "" if not remove else self.cookie, **headers)
                        self.assertEqual((status, set(answer)), (401, {"error"}))
        self.assertEqual(self.queue(), [])

    def test_from_another_web_site(self) -> None:
        self.assertEqual(self.call("/api/script", {"reload": True}, Origin="https://example.org")[0], 403)

    def test_save_keeps_what_was_there(self) -> None:
        status, seen = self.call("/api/script")
        self.assertEqual((status, seen["file"], seen["sha"], seen["versions"]), (200, "strategy.demo.py", sha256(FIRST), []))
        self.assertEqual(self.call("/api/script?version=live")[1], {"body": FIRST, "sha": sha256(FIRST)})
        status, answer = self.call("/api/script", {"body": PUMP_ON, "note": " pompe ", "base": seen["sha"]})
        self.assertEqual((status, answer), (200, {"id": 1}))
        self.assertEqual(self.queue()[0][:3], ("_ems", "script_put", {"body": PUMP_ON, "sha256": sha256(PUMP_ON)}))
        versions = self.call("/api/script")[1]["versions"]
        self.assertEqual([(v["id"], v["origin"], v["note"], v["sha"]) for v in versions],
                         [(2, "web", "pompe", sha256(PUMP_ON)), (1, "ems", "trouvé sur l'EMS", sha256(FIRST))])
        self.assertEqual(self.call("/api/script?version=1")[1]["body"], FIRST)
        self.assertEqual(self.path.read_text(encoding="utf-8"), FIRST)          # the EMS writes it, not the page
        # Anybody who reads the page sees the list of orders: without the text.
        orders = self.ask(self.port, "/api/control")[1]["orders"]
        self.assertEqual([(o["command"], o["params"]) for o in orders], [("script_put", {})])

    def test_refused(self) -> None:
        base = sha256(FIRST)
        for body, reason in (({"body": PUMP_ON, "base": "old"}, "changé entre-temps"), ({"body": PUMP_ON}, "changé"),
                             ({"body": " \n", "base": base}, "vide"), ({"body": 3, "base": base}, "illisible"),
                             ({"body": "x" * 200_001, "base": base}, "volumineux"), ({"body": "\ud800", "base": base}, "caractère"),
                             ({"body": PUMP_ON, "base": base, "path": "/x"}, "illisible"), ({"reload": "yes"}, "illisible"),
                             ({"body": PUMP_ON, "base": base, "note": 1}, "illisible")):
            with self.subTest(reason=reason, body=str(body)[:40]):
                status, answer = self.call("/api/script", body)
                self.assertEqual(status, 400)
                self.assertIn(reason, answer["error"])
        for version in ("9", "x", "-1", "..", "1" * 5000):
            self.assertEqual(self.call(f"/api/script?version={version}")[0], 400, version[:9])
        self.assertEqual(self.queue(), [])
        self.assertEqual(self.call("/api/order", {**control.PUMP, "note": "x" * 5000})[0], 400)     # only scripts are long

    def test_a_site_without_strategy(self) -> None:
        self.config.strategy = StrategyConfig()
        self.port = self.serve()
        cookie = self.ask(self.port, "/api/login", {"name": "anne", "password": auth.PASSWORD})[2].split(";")[0]
        self.assertFalse(self.call("/api/state")[1]["strategy"])
        self.assertEqual(self.call("/api/script", {"reload": True}, cookie)[0], 400)

    def test_from_the_page_to_the_running_strategy(self) -> None:
        ems = Collector(self.config)
        runner = threading.Thread(target=ems.run, daemon=True)
        with mock.patch("signal.signal"):
            runner.start()
            self.addCleanup(runner.join, 10)
            self.addCleanup(lambda: ems._handle_signal(15, None))

            def until(ready) -> None:
                end = time.monotonic() + 15
                while not ready():
                    self.assertLess(time.monotonic(), end, "timeout")
                    time.sleep(0.05)

            def answer(number: int) -> tuple[str, str]:
                order = next(o for o in self.call("/api/control")[1]["orders"] if o["id"] == number)
                return order["status"], order["result"]

            pump = control.HOUSE.boiler
            until(lambda: self.call("/api/script")[1]["status"])
            pilot = self.call("/api/order", {**control.PUMP, "pilot": "auto"})[1]["id"]
            until(lambda: answer(pilot)[0] == "done")
            save = self.call("/api/script", {"body": PUMP_ON, "base": sha256(FIRST)})[1]["id"]
            until(lambda: pump["pump"] == 1)
            self.assertEqual(answer(save)[0], "done")
            until(lambda: "pompe" in [line["msg"] for line in self.call("/api/script")[1]["status"]["logs"]])

            # A mistake: said with its line, and the good script goes on.
            bad = self.call("/api/script", {"body": "def step(ems):\n    ems.(\n", "base": sha256(PUMP_ON)})[1]["id"]
            until(lambda: answer(bad)[0] == "failed")
            self.assertIn("ligne 2", answer(bad)[1])
            self.assertEqual(self.path.read_text(encoding="utf-8"), PUMP_ON)
            restart = self.call("/api/script", {"reload": True})[1]["id"]
            until(lambda: answer(restart)[0] == "done")
            self.assertEqual(self.call("/api/script")[1]["status"]["state"], "ok")


if __name__ == "__main__":
    unittest.main()
