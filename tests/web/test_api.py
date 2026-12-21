#!/usr/bin/env python3
"""B5 PHP API contract tests (T-WEB-1..4)."""
from __future__ import annotations

import json
import os
import re
import subprocess
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
URLS_FILE = ROOT / "tools" / "web_snapshot_urls.txt"
GOLDEN_DIR = Path(__file__).resolve().parent / "golden"

BASE_TEST = "http://127.0.0.1:8080"
BASE_NOHOOKS = "http://127.0.0.1:8081"
BASE_SC_LIKE = "http://127.0.0.1:8082"

ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)?")
ID_RE = re.compile(r'("id"\s*:\s*)\d+')
TIME_KEYS = {"now", "t0", "t1", "from", "to", "t", "mirror_age"}


def normalize_obj(obj):
    """Replace volatile timestamps and command ids deterministically."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in TIME_KEYS and isinstance(v, (int, float)):
                out[k] = "<T>"
            elif k == "id" and isinstance(v, int):
                out[k] = "<ID>"
            elif k == "ages" and isinstance(v, dict):
                out[k] = {ak: "<T>" for ak in v}
            elif k == "prices" and isinstance(v, list):
                out[k] = [["<T>", row[1]] if isinstance(row, list) and len(row) == 2 else row for row in v]
            else:
                out[k] = normalize_obj(v)
        return out
    if isinstance(obj, list):
        return [normalize_obj(x) for x in obj]
    if isinstance(obj, str):
        return ISO_RE.sub("<T>", obj)
    return obj


def normalize_raw_text(text: str) -> str:
    text = ISO_RE.sub("<T>", text)
    text = ID_RE.sub(r'\1"<ID>"', text)
    return text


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
        if mode == "status401":
            continue
        if path.startswith(("/controlb49/", "/controlb52/", "/api/monitoring.php")) and (
            ".php" in path
        ):
            out.append((mode, path))
    return out


def golden_name(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", path.strip("/")) + ".json"


class PhpApiContractTests(unittest.TestCase):
    def assert_matches_golden(self, name: str, data) -> None:
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        path = GOLDEN_DIR / name
        rendered = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        if not path.exists():
            path.write_text(rendered, encoding="utf-8")
            self.fail(f"Created new golden {path}; inspect and commit it")
        expected = path.read_text(encoding="utf-8")
        self.assertEqual(rendered, expected, f"Golden mismatch for {name}")

    def test_t_web_1_get_endpoints(self) -> None:
        urls = api_get_urls()
        self.assertGreater(len(urls), 10)
        for _mode, path in urls:
            with self.subTest(path=path):
                status, body = http_get(BASE_TEST + path)
                self.assertEqual(status, 200, f"{path}: {body[:200]}")
                data = json.loads(body)
                if os.environ.get("EMS_CHECK_GOLDENS", "0") == "1":
                    self.assert_matches_golden(golden_name(path), normalize_obj(data))
                else:
                    # Always assert valid JSON and expected top-level shape
                    self.assertIsInstance(data, dict)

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
            with self.subTest(path=path):
                status, body = http_get(BASE_SC_LIKE + path)
                self.assertEqual(status, 200, f"{path}: {body[:200]}")
                self.assertNotIn("Cannot redeclare", body)


if __name__ == "__main__":
    unittest.main()
