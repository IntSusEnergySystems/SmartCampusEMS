#!/usr/bin/env python3
"""T-LOGIN: accounts, sessions, and who may give orders on the pages of a local site.

Run: PYTHONPATH=src python3 -m unittest tests.test_local_auth -v
"""

from __future__ import annotations

import http.client
import json
import logging
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_local_control as control  # noqa: E402
from test_local_site import ChoiceTest  # noqa: E402

from smartcampus_ems import local_auth  # noqa: E402
from smartcampus_ems.local_auth import Accounts, Login, LoginRefused, manage  # noqa: E402

PASSWORD = "correct horse battery"
PUBLIC = "energy.example.org"
OUTSIDE = {"Host": PUBLIC, "Origin": f"https://{PUBLIC}", "X-Forwarded-For": "203.0.113.9"}
ORDER = {**control.PUMP, "mode": "on"}


class LoginTest(control.ServerTest):
    """The checks of the page without account (ServerTest) run here too, unchanged."""

    def setUp(self) -> None:
        super().setUp()
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.config.web_names = (PUBLIC,)

    def add(self, name: str = "anne", password: str = PASSWORD) -> None:
        Accounts(self.root).add(name, password)

    def ask(self, port: int, path: str, body=None, cookie: str = "", **headers) -> tuple[int, dict, str]:
        """Status, answer, and the cookie as a browser would send it back."""
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(conn.close)
        sent = {"X-Requested-With": "XMLHttpRequest"} | headers | ({"Cookie": cookie} if cookie else {})
        conn.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), sent)
        reply = conn.getresponse()
        return reply.status, json.loads(reply.read()), reply.headers.get("Set-Cookie") or ""

    def login(self, port: int, name: str = "anne", password: str = PASSWORD, **headers) -> tuple[int, dict, str]:
        return self.ask(port, "/api/login", {"name": name, "password": password}, **headers)

    def test_from_outside_reading_is_open_and_orders_need_a_login(self) -> None:
        port = self.serve()
        self.assertEqual(self.ask(port, "/api/state", **OUTSIDE)[1]["login"], {"needed": True, "name": None})
        for path, body in (("/api/order", ORDER), ("/api/cancel", {"id": 1})):
            self.assertEqual(self.ask(port, path, body, **OUTSIDE)[0], 401)     # without any account too
        self.assertEqual(self.login(port, **OUTSIDE)[0], 403)
        self.add()
        status, _, cookie = self.login(port, **OUTSIDE)
        self.assertEqual(status, 200)
        for word in ("HttpOnly", "SameSite=Strict", "Secure", "Path=/"):
            self.assertIn(word, cookie)
        cookie = cookie.split(";")[0]
        self.assertEqual(self.ask(port, "/api/state", cookie=cookie, **OUTSIDE)[1]["login"], {"needed": True, "name": "anne"})
        self.assertEqual(self.ask(port, "/api/order", ORDER, cookie, **OUTSIDE)[0], 200)
        # A session does not make another web site trusted.
        for headers in (OUTSIDE | {"Origin": "https://example.org"}, OUTSIDE | {"Origin": f"http://{PUBLIC}"},
                        OUTSIDE | {"X-Requested-With": "x"}, {"Host": "example.org"}):
            self.assertEqual(self.ask(port, "/api/order", ORDER, cookie, **headers)[0], 403)
        self.assertEqual(len(self.queue()), 1)
        self.assertEqual(self.ask(port, "/api/logout", {}, cookie, **OUTSIDE)[0], 200)
        self.assertEqual(self.ask(port, "/api/order", ORDER, cookie, **OUTSIDE)[0], 401)

    def test_on_the_computer_a_login_is_needed_once_there_is_an_account(self) -> None:
        port = self.serve()
        self.assertEqual(self.ask(port, "/api/state")[1]["login"], {"needed": False, "name": None})
        self.assertEqual(self.ask(port, "/api/order", ORDER)[0], 200)
        self.add()
        self.assertEqual(self.ask(port, "/api/order", ORDER)[0], 401)
        cookie = self.login(port)[2]
        self.assertNotIn("Secure", cookie)                      # http://127.0.0.1
        self.assertEqual(self.ask(port, "/api/order", ORDER, cookie.split(";")[0])[0], 200)

    def test_a_proxy_that_hides_the_public_name(self) -> None:
        """Everybody would look local: refused, account or not."""
        port = self.serve()
        self.assertEqual(self.ask(port, "/api/order", ORDER, **{"X-Forwarded-For": "203.0.113.9"})[0], 403)

    def test_forged_cookies(self) -> None:
        self.add()
        port = self.serve()
        self.login(port)
        for cookie in ("ems_session=", "ems_session=anne", "ems_session", "x=1; =;;", "ems_session=" + "A" * 43):
            with self.subTest(cookie):
                self.assertEqual(self.ask(port, "/api/order", ORDER, cookie)[0], 401)

    def test_a_removed_account_or_a_new_password_ends_the_session(self) -> None:
        port = self.serve()
        for change in (lambda: self.add(password=PASSWORD + "2"), lambda: Accounts(self.root).remove("anne")):
            self.add()
            self.add("bob")
            cookie = self.login(port)[2].split(";")[0]
            self.assertEqual(self.ask(port, "/api/order", ORDER, cookie)[0], 200)
            change()
            self.assertEqual(self.ask(port, "/api/order", ORDER, cookie)[0], 401)

    def test_nothing_secret_is_shown(self) -> None:
        self.add()
        port = self.serve()
        for path in ("/api/state", "/api/control"):
            self.assertNotIn("scrypt", json.dumps(self.ask(port, path)[1]))
        self.assertEqual(self.ask(port, "/data/web_accounts.json")[0], 404)
        self.assertIsNone(self.ask(self.serve(control=False), "/api/state")[1]["login"])


class AttemptsTest(control.Site):
    def setUp(self) -> None:
        super().setUp()
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)
        Accounts(self.root).add("anne", PASSWORD)
        self.login = Login(self.root)

    def refused(self, public: bool, password: str = "wrong", name: str = "anne") -> str:
        with self.assertRaises(LoginRefused) as caught:
            self.login.open(name, password, public)
        return str(caught.exception)

    def test_wrong_passwords_make_wait_longer_and_longer(self) -> None:
        with mock.patch("time.monotonic", return_value=0.0) as clock:
            for _ in range(5):
                self.assertIn("incorrect", self.refused(True))
            self.assertIn("attendre 2 s", self.refused(True, PASSWORD))         # even the right one
            self.login.open("anne", PASSWORD, False)                            # not on the computer itself
            for _ in range(12):
                clock.return_value += 300
                self.assertIn("incorrect", self.refused(True, name="nobody"))
            self.assertIn("attendre 300 s", self.refused(True))
            clock.return_value += 300
            self.login.open("anne", PASSWORD, True)
            self.assertIn("incorrect", self.refused(True))                      # counted from zero again

    def test_sessions_end_and_are_bounded(self) -> None:
        with mock.patch.object(local_auth, "check_hash", lambda *_: True), \
                mock.patch.object(local_auth, "MAX_SESSIONS", 3), mock.patch("time.time", return_value=1000.0) as clock:
            cookies = [{"Cookie": f"{local_auth.COOKIE}={self.login.open('anne', 'x', True)}"} for _ in range(4)]
            self.assertEqual([self.login.name(c) for c in cookies], [None, "anne", "anne", "anne"])
            clock.return_value += local_auth.SESSION_S + 1
            self.assertEqual([self.login.name(c) for c in cookies], [None] * 4)


class CommandLineTest(control.Site):
    def run_it(self, passwords: list[str], **what) -> int:
        with mock.patch("getpass.getpass", side_effect=passwords), mock.patch("builtins.print") as said:
            code = manage(self.root, what.get("add"), what.get("remove"))
        self.said = " ".join(str(c.args[0]) for c in said.call_args_list)
        return code

    def test_accounts(self) -> None:
        self.assertEqual(self.run_it([PASSWORD, PASSWORD], add="anne"), 0)
        path = Accounts(self.root).path
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn(PASSWORD, path.read_text() + self.said)
        for passwords, what in (([PASSWORD, "other"], {"add": "bob"}), (["short"] * 2, {"add": "bob"}),
                                ([PASSWORD] * 2, {"add": "Bob Smith"}), ([], {"remove": "bob"})):
            with self.subTest(what=what):
                self.assertEqual(self.run_it(passwords, **what), 1)
        self.assertEqual(list(Accounts(self.root).all()), ["anne"])
        self.assertEqual(self.run_it([], remove="anne"), 0)
        self.assertEqual(Accounts(self.root).all(), {})


class NamesTest(unittest.TestCase):
    load = ChoiceTest.load

    def test_public_names(self) -> None:
        self.assertEqual(self.load("").web_names, ())
        self.assertEqual(self.load("web: { names: [Energy.example.org] }").web_names, (PUBLIC,))
        for bad in ("localhost", "10.0.0.1", "https://x.org", "x.org:80", "'*.org'"):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "web:"):
                self.load(f"web: {{ names: [{bad}] }}")


del ChoiceTest

if __name__ == "__main__":
    unittest.main()
