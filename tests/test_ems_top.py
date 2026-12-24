#!/usr/bin/env python3
"""The ems-top console: screens as text, keys, and drawing on a fake curses
window (T-TOP). The snapshot comes from the real collector (test_snapshot.py),
so both sides of the file are tested against each other.

Run: PYTHONPATH=src python3 -m unittest tests.test_ems_top -v
"""

from __future__ import annotations

import contextlib
import copy
import curses
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_collector_characterisation as fake  # noqa: E402
from test_snapshot import play  # noqa: E402

from smartcampus_ems import top  # noqa: E402


def text(lines: list) -> str:
    return "\n".join("".join(t for t, _ in line) for line in lines)


def style_of(lines: list, needle: str) -> str:
    return next(style for line in lines for t, style in line if needle in t)


class RenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        sc = (fake.Scenario("meter", "bat", until=190, alerts=True, realtime=True,
                            strategy="def step(ems):\n    ems.set_interval(10)\n")
              .command(20, "bat", "charge", value=2000, duration_s=600)
              .at(130, lambda site: site.dead.add("meter")))
        (cls.good, cls.bad), _ = play(sc, at=[125, 185])

    def render(self, snap, st=None, width=110, height=24, late=0.0, error=""):
        now = (snap or {"ts": 0})["ts"] + late
        lines = top.render(snap, error, st or top.State(), width, height, now)
        self.assertLessEqual(len(lines), height)
        self.assertLessEqual(max(sum(len(t) for t, _ in line) for line in lines), width)
        return lines

    def test_powers(self) -> None:
        lines = self.render(self.good, top.State(view="puissances"))
        out = text(lines)
        self.assertIn("test  ems ok  cycle 10 s", out)
        self.assertIn("power · BAT", out)
        self.assertNotIn("BAT / soc", out)              # powers only
        self.assertRegex(out, r"power · METER .* [▁-█]{2,}  meter\.power")
        self.assertIn("stratégie ok", out)
        self.assertEqual(style_of(lines, "power · METER"), "")
        self.assertEqual(style_of(self.render(self.bad, top.State(view="puissances")), "power · METER"), "bad")

    def test_every_view(self) -> None:
        wanted = {
            "canaux": "soc", "contrôles": "charge 2 000 W", "appareils": "muet",
            "alertes": "1/2: METER", "puissances": "power · METER",
            "consommateurs": "aucune ligne"}            # this site declares no role
        self.assertEqual(set(wanted), set(top.VIEWS))
        for view, needle in wanted.items():
            with self.subTest(view):
                self.assertIn(needle, text(self.render(self.bad, top.State(view=view))))
        controls = self.render(self.good, top.State(view="contrôles"))
        self.assertEqual(style_of(controls, "charge 2 000 W"), "on")
        self.assertIn("manuel", text(controls))
        self.assertIn("2026-01-15 12:10", text(controls))

    def test_sort_and_filter(self) -> None:
        snap = copy.deepcopy(self.good)
        for row, value in zip([r for r in snap["readings"] if r["unit"] == "W"], (-50.0, 40.0)):
            row["value"] = value
        by_power = top.State(view="puissances")
        order = [line for line in text(self.render(snap, by_power)).splitlines() if "power · " in line]
        self.assertIn("-50", order[0])
        by_name = top.State(view="puissances", sorts={"puissances": 2})
        self.assertEqual(by_name.sort, "nom")
        order = [line for line in text(self.render(snap, by_name)).splitlines() if "power · " in line]
        self.assertTrue(order[0].startswith("power · BAT"))
        out = text(self.render(snap, top.State(view="puissances", filter="METer")))
        self.assertIn("power · METER", out)
        self.assertNotIn("power · BAT", out)
        self.assertIn("rien ne contient", text(self.render(snap, top.State(filter="zzz"))))

    def test_opens_on_every_reading(self) -> None:
        for roles in ([], HOUSE["roles"]):
            lines = text(self.render(dict(self.good, roles=roles), height=100)).splitlines()
            shown = [tuple(line.split()[:2]) for line in lines]
            for r in self.good["readings"]:
                self.assertIn((r["device"], r["channel"]), shown)

    def test_says_when_rows_do_not_fit(self) -> None:
        total = len(self.good["readings"])
        self.assertIn(f"lignes 1–2 sur {total}", text(self.render(self.good, height=8)))
        self.assertIn(f"lignes {total - 1}–{total} sur {total}",
                      text(self.render(self.good, top.State(top=10**6), height=8)))
        self.assertNotIn("lignes", text(self.render(self.good, height=100)))

    def test_any_terminal_size(self) -> None:
        for width, height in ((1, 1), (20, 3), (40, 6), (80, 24), (300, 80)):
            for view in top.VIEWS:
                self.render(self.bad, top.State(view=view), width, height)

    def test_scroll_stays_in_range(self) -> None:
        st = top.State(view="canaux", top=10**6)
        self.render(self.good, st, height=8)
        shown = 8 - 5 - 1
        self.assertEqual(st.top, max(0, len(self.good["readings"]) - shown))
        st.top = -5
        self.render(self.good, st, height=8)
        self.assertEqual(st.top, 0)

    def test_a_stopped_or_missing_ems_is_obvious(self) -> None:
        self.assertIn("ems ok", text(self.render(self.good, late=29)))
        late = self.render(self.good, top.State(view="puissances"), late=600)
        self.assertIn("ems MUET depuis 10 min", text(late))
        self.assertEqual(style_of(late, "MUET"), "bad")
        self.assertEqual(style_of(late, "power · BAT"), "old")
        self.assertIn("arrêté", text(self.render(None, error="EMS arrêté")))

    def test_the_end_of_fast_mode_is_not_silence(self) -> None:
        """5 s cycles until fast_until, then the next one is a minute away."""
        snap = dict(self.good, interval_s=5.0, base_interval_s=60.0, fast_until=self.good["ts"] + 10)
        self.assertIn("rapide 5 s →", text(self.render(snap)))
        self.assertFalse(top.is_silent(snap, snap["ts"] + 60))
        self.assertTrue(top.is_silent(dict(snap, fast_until=snap["ts"] + 300), snap["ts"] + 60))

    def test_why_fast_mode_is_off(self) -> None:
        self.assertIn("realtime: false", text(self.render(dict(self.good, realtime=False))))
        self.assertIn("refusé : droits", text(self.render(self.good, top.State(fast_error="droits"))))
        self.assertNotIn("refusé", text(self.render(self.good, top.State(fast=False, fast_error="droits"))))

    def test_offline_and_strategy_trouble(self) -> None:
        snap = dict(self.good, transport={"connected": False, "spooled": 3},
                    strategy={"state": "suspended", "errors": 3, "last_error": "x"})
        lines = self.render(snap, width=200)
        self.assertIn("serveur non connecté  3 envoi(s) en attente", text(lines))
        self.assertEqual(style_of(lines, "suspended"), "bad")

    def test_no_control_character_from_a_label(self) -> None:
        snap = copy.deepcopy(self.good)
        snap["devices"][0]["label"] = "a\x1b[2Jb\nc"
        snap["alerts"] = [{"id": "x", "severity": "error", "message": "\x07boo"}]
        for view in top.VIEWS:
            self.assertNotRegex(text(self.render(snap, top.State(view=view))).replace("\n", ""), r"[\x00-\x1f]")

    def test_formats(self) -> None:
        self.assertEqual(top.number(1820.4), "1 820")
        self.assertEqual(top.number(-14.25, 1), "-14,2")
        self.assertEqual((top.number(-0.2), top.number(-0.0, 1)), ("0", "0,0"))
        self.assertEqual(top.number(None), "—")
        self.assertEqual([top.ago(s) for s in (-3, 45, 300, 10800, 260000)], ["0 s", "45 s", "5 min", "3 h", "3 j"])
        self.assertEqual(top.sparkline([None, 0, 50, -100]), " ▁▅█")
        self.assertEqual(top.sparkline([0, 0]), "▁▁")
        self.assertEqual(top.pad("abcdef", 4), "abc…")


def reading(device: str, value: float | None, kwh: float = 1.0) -> dict:
    return {"device": device, "channel": "p", "value": value, "unit": "W", "ts": 1e9, "label": "", "kind": "power",
            "sign": "", "today_kwh": kwh, "trend": [value] * 10}


def role(name: str, device: str, parent: str | None = None, sign: int = 1) -> dict:
    return {"role": name, "device": device, "channel": "p", "sign": sign, "label": device, "parent": parent}


# A main meter with the heat pump, the kitchen (and its oven) and the PV behind it.
HOUSE = {
    "readings": [reading("main", 1000.0, 5), reading("pac", 1800.0, 6), reading("cuisine", 900.0, 2),
                 reading("four", 640.0, 1), reading("solaire", -2000.0, -4), reading("batt", 500.0)],
    "roles": [role("grid", "main"), role("heatpump", "pac", "main"), role("circuit", "cuisine", "main"),
              role("circuit", "four", "cuisine"), role("pv", "solaire", "main", -1), role("battery", "batt")],
}


class ConsumptionTest(unittest.TestCase):
    def snap(self, **changes) -> dict:
        base = {"site": "h", "ts": 1e9, "cycle_s": 1, "interval_s": 60, "base_interval_s": 60, "fast_until": None,
                "realtime": True, "transport": {"connected": True, "spooled": 0}, "buses": [], "devices": [],
                "energy_since": 1e9, "controls": [], "strategy": None, "alerts": []}
        return {**base, **copy.deepcopy(HOUSE), **changes}

    def rows(self, snap, **state) -> dict[str, list[str]]:
        table = top.consumers(snap, top.State(view="consommateurs", **state), 1e9)
        return {cells[0]: cells for _, cells in table.rows}

    def test_what_is_left_behind_each_meter(self) -> None:
        rows = self.rows(self.snap())
        # 1000 through the meter + 2000 of PV − 1800 − 900
        self.assertEqual(rows["main / non mesuré"][1], "300")
        self.assertEqual(rows["main / cuisine / non mesuré"][1], "260")
        self.assertEqual(rows["main / non mesuré"][3], "1,0")           # kWh: 5 + 4 − 6 − 2
        self.assertEqual(list(rows)[:2], ["main / pac", "main / cuisine"])
        self.assertNotIn("main / solaire", rows)                        # not a consumer

    def test_share_of_what_the_site_uses(self) -> None:
        # grid 1000 + PV 2000 − battery 500 = 2500 W
        self.assertEqual(self.rows(self.snap())["main / pac"][2], "72")
        exporting = self.snap()
        exporting["readings"][0]["value"] = -9000.0
        self.assertEqual(self.rows(exporting)["main / pac"][2], "")

    def test_a_silent_circuit_makes_the_rest_unknown(self) -> None:
        snap = self.snap()
        snap["readings"][1]["value"] = None
        rows = self.rows(snap)
        self.assertEqual(rows["main / non mesuré"][1], "—")
        self.assertEqual(rows["main / cuisine / non mesuré"][1], "260")

    def test_tree(self) -> None:
        rows = list(self.rows(self.snap(), tree=True))
        self.assertEqual(rows, ["main", "  solaire", "  pac", "  cuisine", "    four", "    non mesuré",
                                "  non mesuré", "batt"])

    def test_header(self) -> None:
        line = "".join(t for t, _ in top.role_line(top.nodes(self.snap(), 1e9)))
        self.assertEqual(line.split("   ")[:4], ["réseau +1,0 kW", "pv 2,0 kW", "batterie +500 W (charge)", "pac 1,8 kW"])

    def test_the_parts_of_one_device_are_told_apart(self) -> None:
        snap = self.snap(roles=[role("ev", "main"), role("battery", "main")])
        self.assertCountEqual(self.rows(snap, tree=True), ["main · batterie", "main · bornes"])

    def test_a_role_without_reading(self) -> None:
        rows = self.rows(self.snap(readings=[]))
        self.assertEqual({r[1] for r in rows.values()}, {"—"})


class KeysTest(unittest.TestCase):
    def press(self, st: top.State, *keys) -> bool:
        return all([top.handle_key(k, st) for k in keys])

    def test_keys(self) -> None:
        st = top.State(view="alertes")
        self.assertTrue(self.press(st, "s", "v", "s", "p", "b", curses.KEY_DOWN, "?", curses.KEY_RESIZE))
        self.assertEqual((st.view, st.sort, st.paused, st.fast, st.top), ("canaux", "âge", True, False, 1))
        self.press(st, "4")
        self.assertEqual((st.view, st.top), ("contrôles", 0))
        self.press(st, "v", "v", "v", "v", "9")
        self.assertEqual(st.view, "consommateurs")
        self.assertFalse(self.press(st, "q"))

    def test_filter_typing(self) -> None:
        st = top.State()
        self.assertTrue(self.press(st, "/", "q", "é", "x", "\x7f", "\n"))
        self.assertEqual((st.filter, st.typing), ("qé", False))
        self.press(st, "\x1b")
        self.assertEqual(st.filter, "")
        self.press(st, "/", "a", "\x1b")
        self.assertEqual((st.filter, st.typing), ("", False))


class FakeWindow:
    """A curses window that refuses what a real one refuses."""

    def __init__(self, keys: list, size=(24, 100)) -> None:
        self.keys, self.size, self.cells, self.frames = list(keys), size, {}, []

    def keypad(self, on): pass

    def timeout(self, ms): pass

    def getmaxyx(self): return self.size

    def erase(self): self.cells = {}

    def addstr(self, y, x, s, attribute=0):
        for i, c in enumerate(s):
            if not (0 <= y < self.size[0] and 0 <= x + i < self.size[1]):
                raise curses.error("addstr")
            self.cells[y, x + i] = c

    def refresh(self):
        rows, cols = self.size
        self.frames.append("\n".join("".join(self.cells.get((y, x), " ") for x in range(cols)) for y in range(rows)))

    def get_wch(self):
        key = self.keys.pop(0)
        if key is None:
            raise curses.error("no input")
        return key() if callable(key) else key


class ConsoleTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "snapshot.json"
        self.request = Path(tmp.name) / "snapshot.fast"
        (self.snap,), _ = play(fake.Scenario("meter", "bat", until=70, realtime=True), at=[65])
        self.write(ts=time.time())

    def write(self, **changes) -> None:
        self.path.write_text(json.dumps(dict(self.snap, **changes)))

    def run_top(self, *keys, **state) -> list[str]:
        window = FakeWindow([*keys, "q"])
        with mock.patch("curses.curs_set", side_effect=curses.error):
            top.run(window, self.path, top.State(**state))
        return window.frames

    def test_screen_follows_the_file_and_pause_holds_it(self) -> None:
        def change(site):
            def act():
                self.write(ts=time.time(), site=site)
                raise curses.error("no input")
            return act
        frames = self.run_top(None, change("second"), "p", change("third"), "p")
        self.assertIn("test  ems ok", frames[0])
        self.assertIn("second  ems ok", frames[2])
        self.assertIn("second", frames[4])
        self.assertIn("PAUSE", frames[4])
        self.assertIn("third", frames[5])

    def test_asks_for_fast_mode_while_open(self) -> None:
        self.request.write_text("x" * 500)
        self.run_top()
        self.assertEqual(json.loads(self.request.read_text()), {"interval_s": 5, "seconds": 30})
        self.request.write_text("")
        self.run_top(fast=False)
        self.assertEqual(self.request.read_text(), "")

    def test_never_creates_the_request_file(self) -> None:
        self.assertIn("rapide refusé", self.run_top()[0])
        self.assertFalse(self.request.exists())

    def test_once(self) -> None:
        env = {**os.environ, "EMS_SNAPSHOT": str(self.path), "LANG": "C", "LC_ALL": "C"}
        script = [sys.executable, "-W", "ignore", str(ROOT / "scripts/ems-top"), "--once"]
        done = subprocess.run(script, env=env, capture_output=True, timeout=20)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        self.assertIn("UNITÉ", done.stdout.decode("utf-8"))
        self.assertNotIn("quitter", done.stdout.decode("utf-8"))
        self.write(ts=time.time() - 3600)
        self.assertEqual(subprocess.run(script, env=env, capture_output=True, timeout=20).returncode, 1)

    def test_unusable_files(self) -> None:
        for content in ("", "[]", '{"format": 99}'):
            self.path.write_text(content)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(top.main(["--once", "--file", str(self.path)]), 1)
            self.assertIn(str(self.path), out.getvalue())

    def test_does_not_load_the_collector(self) -> None:
        """It must start with a Python that has neither yaml nor paho."""
        code = ("import sys; sys.path.insert(0, 'src'); import smartcampus_ems.top;"
                "print(sorted(m for m in sys.modules if m.startswith(('yaml', 'paho', 'requests', 'smartcampus_ems.'))))")
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.stdout.strip(), "['smartcampus_ems.top']")


if __name__ == "__main__":
    unittest.main()
