"""T-R3-pages: what the overview and monitoring pages of B49 and B52 show.

The page scripts run in node on a small simulated browser (tests/web/pages/),
with the layouts PHP makes of config/web.<site>.yaml.
The references in tests/fixtures/pages/ were recorded on 2026-12-23 from the
code that still held the two sites in its scripts (ROADMAP R3d): the pages must
not change when their definitions move elsewhere.

A page changed on purpose? Look at the differences the test prints, then:
    EMS_PAGES_RECORD=1 PYTHONPATH=src python3 -m unittest tests.test_web_pages
"""

from __future__ import annotations

import difflib
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "tests" / "web" / "pages"
REFERENCE = ROOT / "tests" / "fixtures" / "pages"
RECORD = os.environ.get("EMS_PAGES_RECORD") == "1"

sys.path.insert(0, str(PAGES))
import scenarios  # noqa: E402


def render(what: str, given: Any = None) -> Any:
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8") as fh:
        json.dump(given, fh)
        fh.flush()
        done = subprocess.run(["node", str(PAGES / "render.js"), what, str(ROOT), fh.name],
                              capture_output=True, text=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError(done.stderr[-3000:])
    return json.loads(done.stdout)


def layouts() -> dict[str, Any]:
    done = subprocess.run(["php", str(PAGES / "layout.php"), str(ROOT / "config")],
                          capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
    return json.loads(done.stdout)


def lines(value: Any) -> list[str]:
    return json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True).splitlines()


@unittest.skipUnless(shutil.which("node") and shutil.which("php"), "needs node and php")
class PagesTest(unittest.TestCase):
    maxDiff = None

    def assert_same(self, name: str, reference: Any, now: Any) -> None:
        if reference != now:
            diff = list(difflib.unified_diff(lines(reference), lines(now), "reference", "now", lineterm="", n=2))
            self.fail(f"{name} changed:\n" + "\n".join(diff[:60]))

    def test_overview_pages(self) -> None:
        overview = layouts()["overview"]
        given = scenarios.build()
        for s in given:
            s["answers"]["layout"] = {"ok": True, "site": s["site"], "overview": overview[s["site"]]}
        now = render("overview", given)
        path = REFERENCE / "overview.json.gz"
        if RECORD:
            path.write_bytes(gzip.compress(json.dumps(now, ensure_ascii=False).encode(), mtime=0))
        reference = json.loads(gzip.decompress(path.read_bytes()))
        self.assertEqual(list(reference), list(now))
        for name in reference:
            with self.subTest(name):
                self.assert_same(name, reference[name], now[name])

    def test_monitoring_dashboards(self) -> None:
        now = render("monitoring", {"available": True, "sites": layouts()["monitoring"]})
        # The first sentences of the statistics card were in the script; they are
        # now a `note:` of its widget. `stats` checks that the card reads the same.
        for page in now["dashboards"]["pages"]:
            for widget in page["widgets"]:
                if widget["type"] == "battery_stats":
                    self.assertTrue(widget.pop("note"))
        path = REFERENCE / "monitoring.json"
        if RECORD:
            path.write_text(json.dumps(now, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        reference = json.loads(path.read_text(encoding="utf-8"))
        for part in reference:
            with self.subTest(part):
                self.assert_same(part, reference[part], now[part])


if __name__ == "__main__":
    unittest.main()
