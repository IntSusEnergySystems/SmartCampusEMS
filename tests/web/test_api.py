#!/usr/bin/env python3
"""B5 PHP API contract tests (T-WEB-1..5); T-WEB-6 (parity) runs in run.sh.

No golden files: the fixtures are relative to the current time, so a golden
would change with the hour. The reference is the old web code instead, served
side by side and compared strictly (run.sh, T-WEB-6).
"""
from __future__ import annotations

import json
import os
import subprocess
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
URLS_FILE = ROOT / "tools" / "web_snapshot_urls.txt"

BASE_TEST = "http://127.0.0.1:8080"
BASE_NOHOOKS = "http://127.0.0.1:8081"
BASE_SC_LIKE = "http://127.0.0.1:8082"
BASE_PROD = "http://127.0.0.1:8083"

# `available: false` for one of these reasons means the page is broken, not
# that the fixtures lack data: no_db = an exception (PHP error, bad SQL).
BROKEN_REASONS = {"no_db", "unknown_action"}


def is_ocpp(path: str) -> bool:
    return "action=ocpp_" in path


def assert_works(test: unittest.TestCase, path: str, data: dict) -> None:
    test.assertIsNot(data.get("ok"), False, f"{path}: {data}")
    if data.get("available") is False:
        test.assertNotIn(data.get("reason"), BROKEN_REASONS, f"{path}: {data}")

def http_get(url: str) -> tuple[int, str]:
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def http_post(url: str, payload: bytes | str, headers: dict[str, str] | None = None) -> tuple[int, str]:
    data = payload.encode("utf-8") if isinstance(payload, str) else payload
    req = urllib.request.Request(url, data=data, method="POST", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def query_latest_command() -> dict:
    cnf = os.environ["EMS_MYSQL_CNF"]
    db = os.environ["EMS_MYSQL_DB"]
    sql = (
        "SELECT id, site, device, command, params, status, execute_at "
        "FROM ems_commands ORDER BY id DESC LIMIT 1;"
    )
    out = subprocess.check_output(
        ["mysql", f"--defaults-extra-file={cnf}", "-B", "-N", db, "-e", sql],
        text=True,
    ).strip()
    cols = out.split("\t")
    return {
        "id": int(cols[0]),
        "site": cols[1],
        "device": cols[2],
        "command": cols[3],
        "params": json.loads(cols[4]) if cols[4] and cols[4] != "NULL" else None,
        "status": cols[5],
        "execute_at": None if cols[6] == "NULL" else cols[6],
    }


def query_command_status(cmd_id: int) -> str:
    cnf = os.environ["EMS_MYSQL_CNF"]
    db = os.environ["EMS_MYSQL_DB"]
    return subprocess.check_output(
        ["mysql", f"--defaults-extra-file={cnf}", "-N", db, "-e",
         f"SELECT status FROM ems_commands WHERE id={int(cmd_id)};"],
        text=True,
    ).strip()


def query_count(table: str) -> int:
    cnf = os.environ["EMS_MYSQL_CNF"]
    db = os.environ["EMS_MYSQL_DB"]
    return int(subprocess.check_output(
        ["mysql", f"--defaults-extra-file={cnf}", "-N", db, "-e", f"SELECT COUNT(*) FROM {table};"],
        text=True,
    ).strip())


def api_get_urls() -> list[tuple[str, str]]:
    out = []
    for line in URLS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        mode, path = line.split(None, 1)
        if mode in ("status401", "denied"):
            continue
        if path.startswith(("/controlb49/", "/controlb52/", "/api/monitoring.php")) and (
            ".php" in path
        ):
            out.append((mode, path))
    return out


class PhpApiContractTests(unittest.TestCase):
    def test_t_web_1_get_endpoints(self) -> None:
        urls = api_get_urls()
        self.assertGreater(len(urls), 10)
        for _mode, path in urls:
            if is_ocpp(path):
                continue            # no monitoring_action hook in this adapter (T-WEB-3, T-WEB-5)
            with self.subTest(path=path):
                status, body = http_get(BASE_TEST + path)
                self.assertEqual(status, 200, f"{path}: {body[:200]}")
                data = json.loads(body)
                self.assertIsInstance(data, dict)
                assert_works(self, path, data)

    def test_t_web_2_post_endpoints(self) -> None:
        hdr = {"X-Requested-With": "XMLHttpRequest", "Content-Type": "application/json"}

        # set valid
        status, body = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=set",
            json.dumps({"device": "sma_b49", "control": "battery", "mode": "charge", "value": 1200}),
            hdr,
        )
        self.assertEqual(status, 200, body)
        row = query_latest_command()
        self.assertEqual(row["site"], "b49")
        self.assertEqual(row["device"], "sma_b49")
        self.assertEqual(row["command"], "charge")
        self.assertEqual(row["params"], {"control": "battery", "value": 1200})
        self.assertEqual(row["status"], "pending")

        # set unknown mode -> 400
        status, _ = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=set",
            json.dumps({"device": "sma_b49", "control": "battery", "mode": "bogus", "value": 100}),
            hdr,
        )
        self.assertEqual(status, 400)

        # set out of bounds -> 400
        status, _ = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=set",
            json.dumps({"device": "sma_b49", "control": "battery", "mode": "charge", "value": 99999}),
            hdr,
        )
        self.assertEqual(status, 400)

        # missing X-Requested-With -> 403
        status, _ = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=set",
            json.dumps({"device": "sma_b49", "control": "battery", "mode": "charge", "value": 100}),
            {"Content-Type": "application/json"},
        )
        self.assertEqual(status, 403)

        # non-JSON body -> 400
        status, _ = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=set",
            "{not-json",
            hdr,
        )
        self.assertEqual(status, 400)

        # clear -> 200 and pending row with command 'none'
        status, body = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=clear",
            json.dumps({"device": "sma_b49", "control": "battery"}),
            hdr,
        )
        self.assertEqual(status, 200, body)
        row = query_latest_command()
        self.assertEqual(row["command"], "none")
        self.assertEqual(row["status"], "pending")

        # cancel fixture pending row (id=1) -> 200, status becomes cancelled
        status, body = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=cancel",
            json.dumps({"id": 1}),
            hdr,
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(query_command_status(1), "cancelled")

        # pilot valid on b49 -> 200
        status, body = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=pilot",
            json.dumps({"device": "sma_b49", "control": "battery", "pilot": "auto"}),
            hdr,
        )
        self.assertEqual(status, 200, body)
        row = query_latest_command()
        self.assertEqual(row["command"], "pilot")
        self.assertEqual(row["params"].get("pilot"), "auto")

        # pilot on b52 (no _strategy in fixture) -> 409
        status, _ = http_post(
            f"{BASE_TEST}/controlb52/api.php?action=pilot",
            json.dumps({"device": "sigen_b52_stack", "control": "ess", "pilot": "auto"}),
            hdr,
        )
        self.assertEqual(status, 409)

        # pilot invalid value -> 400
        status, _ = http_post(
            f"{BASE_TEST}/controlb49/api.php?action=pilot",
            json.dumps({"device": "sma_b49", "control": "battery", "pilot": "x"}),
            hdr,
        )
        self.assertEqual(status, 400)

        # script-api save -> 200 and one more ems_scripts row
        before = query_count("ems_scripts")
        status, body = http_post(
            f"{BASE_TEST}/controlb49/script-api.php?action=save",
            json.dumps({"body": "def step(ems):\n    # v3\n    pass\n", "note": "v3"}),
            hdr,
        )
        self.assertEqual(status, 200, body)
        self.assertEqual(query_count("ems_scripts"), before + 1)

        # overview-api burst -> 200 and pending row for _ems / burst with full: true
        status, body = http_post(
            f"{BASE_TEST}/controlb49/overview-api.php?action=burst",
            json.dumps({"on": True}),
            hdr,
        )
        self.assertEqual(status, 200, body)
        row = query_latest_command()
        self.assertEqual(row["device"], "_ems")
        self.assertEqual(row["command"], "burst")
        self.assertTrue(row["params"].get("full"))

    def test_t_web_3_no_hooks(self) -> None:
        status, body = http_get(f"{BASE_NOHOOKS}/controlb52/overview-api.php?action=state")
        self.assertEqual(status, 200, body)
        data = json.loads(body)
        self.assertIsNone(data["price"])
        self.assertNotIn("ocpp", data)

        status, body = http_get(f"{BASE_NOHOOKS}/api/monitoring.php?action=stats&device=sigen_b52_stack&days=7")
        self.assertEqual(status, 200, body)
        stats = json.loads(body)
        self.assertTrue(stats["available"], stats)
        for key in ("cost_in_eur", "value_out_eur", "gross_eur", "stock_eur",
                    "benefit_eur", "benefit_per_day_eur", "price_in_ct",
                    "price_out_ct", "own_cost_eur", "arbitrage_eur", "spread_ct"):
            self.assertIsNone(stats[key], f"expected {key} to be null without price hooks")

        status, body = http_get(f"{BASE_NOHOOKS}/api/monitoring.php?action=ocpp_latest&site=b52")
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body), {"available": False, "reason": "unknown_action"})

    def test_t_web_4_sc_like_host(self) -> None:
        for _mode, path in api_get_urls():
            if is_ocpp(path):
                continue
            with self.subTest(path=path):
                status, body = http_get(BASE_SC_LIKE + path)
                self.assertEqual(status, 200, f"{path}: {body[:200]}")
                self.assertNotIn("Cannot redeclare", body)
                assert_works(self, path, json.loads(body))

    def test_layouts(self) -> None:
        """What the pages show, from web.<site>.yaml; the browser part: test_web_pages.py."""
        for site in ("b49", "b52"):
            for base in (BASE_TEST, BASE_NOHOOKS, BASE_PROD):
                with self.subTest(site=site, base=base):
                    status, body = http_get(f"{base}/control{site}/overview-api.php?action=layout")
                    data = json.loads(body)
                    self.assertEqual((status, data["ok"], data["site"]), (200, True, site))
                    self.assertTrue(all(n["power"] for n in data["overview"]["nodes"]))
        for query, sites in (("", ["b52", "b49"]), ("&site=b49", ["b49"])):
            _, body = http_get(f"{BASE_TEST}/api/monitoring.php?action=layout{query}")
            data = json.loads(body)
            self.assertEqual([s["site"] for s in data["sites"]], sites)
            self.assertTrue(all(p["site"] == s["site"] for s in data["sites"] for p in s["pages"]))
        _, body = http_get(f"{BASE_TEST}/api/monitoring.php?action=layout&site=nowhere")
        self.assertEqual(json.loads(body), {"available": False, "reason": "invalid_site"})

    def test_t_web_5_production_layout(self) -> None:
        """8083: the smartcampus layout after the split (make_docroots.sh): the
        core in EMS/core, the symlinks, the example adapter found by its
        default path, smartcampus's unguarded db.php loaded first."""
        for _mode, path in api_get_urls():
            if is_ocpp(path):
                continue
            with self.subTest(path=path):
                status, body = http_get(BASE_PROD + path)
                self.assertEqual(status, 200, f"{path}: {body[:200]}")
                assert_works(self, path, json.loads(body))

        # the host hooks are wired: prices, the OCPP block, the OCPP actions
        status, body = http_get(f"{BASE_PROD}/controlb52/overview-api.php?action=state")
        data = json.loads(body)
        self.assertIsNotNone(data["price"], body[:300])
        self.assertIn("ocpp", data)
        status, body = http_get(f"{BASE_PROD}/api/monitoring.php?action=ocpp_latest&site=b52")
        self.assertEqual(json.loads(body), {"available": False, "reason": "ocpp_db_unavailable"})

        # static files through the symlinks
        for url, rel in (("/controlb49/", "control/index.html"),
                         ("/controlb52/overview.html", "control/overview.html"),
                         ("/monitoring/", "monitoring/index.html"),
                         ("/assets/js/ems-control.js", "assets/js/ems-control.js"),
                         ("/assets/css/ems-overview.css", "assets/css/ems-overview.css")):
            with self.subTest(url=url):
                status, body = http_get(BASE_PROD + url)
                self.assertEqual(status, 200)
                self.assertEqual(body, (ROOT / "web" / rel).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
