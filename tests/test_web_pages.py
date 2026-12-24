"""T-R3-pages: what the overview, monitoring and control pages of B49 and B52 show.

The page scripts run in node on a small simulated browser (tests/web/pages/),
with the layouts PHP makes of tests/fixtures/sites/campus/config/web.<site>.yaml.
The references in tests/fixtures/pages/ were recorded on 2026-12-23 from the
code that still held the two sites in its scripts (ROADMAP R3d): the pages must
not change when their definitions move elsewhere. Those of the control page are of
the same day, from the code before the kinds of controls (R5).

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


def site_devices(site: str, config: Path = ROOT / "tests" / "fixtures" / "sites" / "campus" / "config") -> dict[str, Any]:
    done = subprocess.run(["php", str(PAGES / "devices.php"), str(config), site],
                          capture_output=True, text=True, encoding="utf-8", timeout=60, check=True)
    return json.loads(done.stdout)


def layouts() -> dict[str, Any]:
    done = subprocess.run(["php", str(PAGES / "layout.php"), str(ROOT / "tests" / "fixtures" / "sites" / "campus" / "config")],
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

    def test_control_pages(self) -> None:
        now = render("control", scenarios.build_control(site_devices("b49"), site_devices("b52")))
        path = REFERENCE / "control.json.gz"
        if RECORD:
            path.write_bytes(gzip.compress(json.dumps(now, ensure_ascii=False).encode(), mtime=0))
        reference = json.loads(gzip.decompress(path.read_bytes()))
        self.assertEqual(list(reference), list(now))
        for name in reference:
            with self.subTest(name):
                self.assert_same(name, reference[name], now[name])

    def test_the_other_kinds_of_controls(self) -> None:
        """The boiler of the demo site: what the operator sees and what is sent."""
        demo = site_devices("demo", ROOT / "tests" / "fixtures" / "sites" / "demo" / "config")
        page, queued = scenarios.control_page, scenarios.queued
        latest = {"room": (19.25, "°C"), "pump": (1, "code")}
        held = {"demo_boiler": {"room": {"command": "set_room", "mode": "temperature", "control": "room",
                                         "params": {"temperature_c": 20.5}, "expires_at": "", "note": ""}}}
        later = [queued(7, "demo_boiler", "temperature", {"control": "room", "value": 17.5}, 3600),
                 queued(6, "demo_boiler", "on", {"control": "pump"}, 3600)]
        choose = {"click": ".ems-choice button"}                    # the first one
        apply = {"click": ".ems-icon--apply"}
        now = render("control", [
            page("held", demo, "demo_boiler/room", latest, held, later),
            page("typed", demo, "demo_boiler/room", latest, steps=[{"set": ".ems-val", "value": "21,5"}, apply,
                                                                   {"set": ".ems-val", "value": "99"}, apply]),
            page("switch", demo, "demo_boiler/pump", latest, commands=later, steps=[choose, apply]),
            page("mode", demo, "demo_boiler/program", latest, steps=[apply, choose, apply])])
        text = {name: " ".join(line.strip() for line in drawn["page"]) for name, drawn in now.items()}
        for name, drawn in text.items():
            self.assertNotRegex(drawn, "undefined|NaN", name)

        self.assertIn("5,0 °C", text["held"])                       # the scale
        self.assertIn("25,5 °C", text["held"])
        self.assertIn("mesuré <b> 19,25 °C", text["held"])
        self.assertIn('.value="20,5"', text["held"])                # the setpoint in force
        self.assertIn('inputmode="decimal"', text["held"])          # the keys of a phone
        self.assertIn('.value="17,5"', text["held"])                # the planned one
        self.assertIn("Séjour · Température 17,5 °C", text["held"])  # in the history
        self.assertIn("mesuré <b> Marche", text["switch"])
        self.assertIn("Circulateur · Marche", text["switch"])
        self.assertRegex(text["switch"], r'title="État mesuré"[^>]*aria-pressed="false"[^>]*> Marche')

        target = {"device": "demo_boiler", "mode": "temperature", "control": "room"}
        self.assertEqual(now["typed"]["posts"], [["set", {**target, "value": 21.5}], ["set", {**target, "value": 25.5}]])
        self.assertEqual(now["switch"]["posts"], [["set", {"device": "demo_boiler", "control": "pump", "mode": "off"}]])
        # No state is known for the program: nothing is sent before one is chosen.
        self.assertEqual(now["mode"]["posts"], [["set", {"device": "demo_boiler", "control": "program", "mode": "eco"}]])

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
