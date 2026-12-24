"""T-R3-web: the web configuration of a site (web.<site>.yaml, docs/web_config.md):
how it is read, what its formulas compute, and that it names existing things.
That the pages of B49 and B52 did not change: test_web_pages.py.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "tests" / "fixtures" / "sites" / "campus" / "config"
PAGES = ROOT / "tests" / "web" / "pages"
for name in ("paho", "paho.mqtt", "paho.mqtt.client"):
    sys.modules.setdefault(name, types.ModuleType(name))
if not hasattr(sys.modules["paho.mqtt.client"], "MQTT_ERR_SUCCESS"):
    sys.modules["paho.mqtt.client"].MQTT_ERR_SUCCESS = 0
    sys.modules["paho.mqtt.client"].Client = object
sys.path.insert(0, str(ROOT / "src"))

from smartcampus_ems.catalogue import build_catalogue  # noqa: E402
from smartcampus_ems.config import load_config  # noqa: E402
from smartcampus_ems.drivers import create_driver  # noqa: E402
from smartcampus_ems.signals import DayAheadService, HouseholdProfileService  # noqa: E402

needs_php = unittest.skipUnless(shutil.which("php"), "needs php")
needs_node = unittest.skipUnless(shutil.which("node"), "needs node")
SITES = ("b49", "b52")


def php(code: str, *args: str, host: str | None = None) -> Any:
    """Run PHP and read the JSON it prints. ``host``: a site_config_dir."""
    env = dict(os.environ)
    with tempfile.TemporaryDirectory() as tmp:
        if host is not None:
            adapter = Path(tmp) / "ems_host.php"
            adapter.write_text(f"<?php return ['site_config_dir' => '{host}', 'db' => []];")
            env["EMS_HOST_CONFIG"] = str(adapter)
        done = subprocess.run(["php", "-d", "display_errors=stderr", "-r", code, "--", *args], env=env, cwd=ROOT,
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
    if done.returncode or done.stderr:
        raise AssertionError(done.stdout + done.stderr)
    return json.loads(done.stdout)


def plain(value: Any) -> str:
    """PHP has one empty array for {} and []."""
    return json.dumps(value, sort_keys=True).replace("{}", "[]")


@needs_php
class YamlReader(unittest.TestCase):
    READ = "require 'web/includes/ems_yaml.php'; echo json_encode(ems_yaml_parse(file_get_contents($argv[1])), 1024);"

    def assert_like_pyyaml(self, path: Path) -> None:
        expected = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        self.assertEqual(plain(php(self.READ, str(path))), plain(json.loads(json.dumps(expected, default=str))))

    def test_every_site_file_reads_like_pyyaml(self) -> None:
        files = sorted([*CONFIG.glob("*.yaml"), *(ROOT / "config").glob("*.yaml")])
        self.assertGreater(len(files), 6)
        for path in files:
            with self.subTest(path.name):
                self.assert_like_pyyaml(path)

    def test_the_awkward_values(self) -> None:
        text = r'''
a: "a, b: {c} # d"          # a comment
b: { x: "1, 2", y: [3, "4, 5", { z: -1.5 }], w: null }   # after a map
c: 'it''s'
d: "say \"hi\""
e: http://example.org/#top
f:                          # nothing but a comment
  - { k: v, "n": 1 }
  - plain text, with a comma
  - k: "x"   # first
    l: [6, 4]
  - http://example.org/a
g: []
h: {}
i: "2026-10-06"
j: on the way # home
k: ~
'''.replace('"n": 1', "n: 1")
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            self.assert_like_pyyaml(Path(fh.name))


@needs_php
class Sites(unittest.TestCase):
    ASK = ("$_SERVER['REQUEST_URI'] = $argv[1]; require 'web/includes/ems_web.php';"
           "echo json_encode([ems_sites(), ems_control_site(), ems_site_meta()]);")

    def ask(self, uri: str, files: dict[str, str]) -> Any:
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                (Path(tmp) / name).write_text(text, encoding="utf-8")
            return php(self.ASK, uri, host=tmp)

    def test_the_url_names_the_site(self) -> None:
        files = {"web.b4.yaml": "web:\n  order: 2\n", "web.b49.yaml": "web:\n  order: 1\n  label: Maison\n",
                 "web.b49.old.yaml": "web:\n", "devices.other.yaml": "devices:\n"}
        for uri, site in (("/controlb49/api.php?action=devices", "b49"), ("/controlb4/", "b4"),
                          ("/control/", "b49"), ("/elsewhere", "b49")):
            with self.subTest(uri):
                sites, got, meta = self.ask(uri, files)
                self.assertEqual((sites, got), (["b49", "b4"], site))
        self.assertEqual(meta["label"], "Maison")

    def test_the_default_site_is_marked(self) -> None:
        files = {"web.a.yaml": "web:\n  order: 1\n", "web.b.yaml": "web:\n  order: 2\n  default: true\n"}
        self.assertEqual(self.ask("/control/", files)[1], "b")

    def test_a_host_without_web_files_keeps_its_control_pages(self) -> None:
        sites, site, meta = self.ask("/controlhome/", {"devices.home.yaml": "devices:\n",
                                                       "devices.home.fallback.yaml": "devices:\n"})
        self.assertEqual((sites, site), (["home"], "home"))
        self.assertEqual(meta, {"label": "HOME", "title": "Contrôle EMS — HOME", "warning": "", "site": "home"})


@needs_php
class PowersFromRoles(unittest.TestCase):
    """A node without `power:` takes it from the roles the collector published."""

    def powers(self, kinds: dict[str, str], roles: dict[str, list[str]]) -> dict[str, str | None]:
        nodes = [{"id": i, "kind": k} for i, k in kinds.items()]
        got = php("require 'web/includes/ems_web.php';"
                  "echo json_encode(ems_powers_from_roles(json_decode($argv[1], true), json_decode($argv[2], true)));",
                  json.dumps(nodes), json.dumps(roles), host=str(CONFIG))
        return {n["id"]: n.get("power") for n in got}

    def test_sums_and_signs(self) -> None:
        self.assertEqual(
            self.powers({"pv": "pv", "grid": "grid", "cars": "chargers"},
                        {"pv": ["a/p", "-b/p"], "grid": ["m/p"], "ev": ["c1/p", "c2/p"]}),
            {"pv": "a/p + -b/p", "grid": "m/p", "cars": "sum(c1/p, c2/p)"})

    def test_the_house_is_the_rest_unless_it_is_measured(self) -> None:
        kinds = {"pv": "pv", "grid": "grid", "bat": "battery", "ev": "car", "home": "house"}
        roles = {"pv": ["a/p"], "grid": ["m/p"], "battery": ["b/p"], "ev": ["c/p"]}
        self.assertEqual(self.powers(kinds, roles)["home"], "max(0, 0 + pv + grid - bat - (ev ?? 0))")
        self.assertEqual(self.powers(kinds, {**roles, "house": ["h/p"]})["home"], "h/p")

    def test_nobody_holds_the_role(self) -> None:
        self.assertIsNone(self.powers({"pv": "pv"}, {})["pv"])


@needs_node
class Formulas(unittest.TestCase):
    VALUES = {"m": {"p": 1000}, "a": {"p": 300, "neg": -40}, "zero": {"p": 0}}

    def run_cases(self, cases: list[dict]) -> list[dict]:
        with tempfile.NamedTemporaryFile("w", suffix=".json") as fh:
            json.dump(cases, fh)
            fh.flush()
            done = subprocess.run(["node", str(PAGES / "formulas.js"), fh.name], capture_output=True, text=True,
                                  encoding="utf-8", timeout=60, check=True)
        return json.loads(done.stdout)

    def page(self, *nodes: dict, **more: Any) -> dict:
        places = ("left", "top", "bottom-left", "bottom-right", "right")
        return {"title": "t", "scene": "house", **more,
                "nodes": [{"id": f"n{i}", "kind": "grid", "at": places[i], **n} for i, n in enumerate(nodes)]}

    def test_values(self) -> None:
        cases = {
            "m/p": 1000, "m/p - a/p": 700, "m/p - a/p - a/p": 400, "2 * (m/p + a/neg)": 1920, "-a/neg": 40,
            "m/p + 2 * a/p": 1600, "-a/p + m/p": 700, "0.5 * m/p": 500,
            "x/p": None, "m/p + x/p": None, "-x/p": None, "x/p ?? 0": 0, "x/p ?? x/q ?? a/p": 300,
            "zero/p ?? a/p": 0, "m/p - (x/p ?? 0)": 1000, "max(0, a/neg)": 0, "max(0, x/p)": None,
            "min(m/p, a/p)": 300, "sum(m/p, x/p, a/p)": 1300, "sum(x/p, x/q)": None,
            "srv.fleet.p": 12, "srv.none.p ?? 3": 3,
        }
        got = self.run_cases([{"overview": self.page({"power": text}), "values": self.VALUES,
                               "data": {"srv": {"fleet": {"p": "12"}}}} for text in cases])
        for (text, expected), result in zip(cases.items(), got, strict=True):
            with self.subTest(text):
                self.assertEqual(result.get("model", result), {
                    "n0": {"p": expected, "soc": None, "kwh": None, "plugged": True}})

    def test_mistakes_are_named(self) -> None:
        cases = {
            "'attendu'": (self.page({"power": "max(0, m/p"}), "attendu"),
            "a typo": (self.page({"power": "hous + m/p"}), "« hous » n'est ni un nœud"),
            "leftovers": (self.page({"power": "m/p a/p"}), "en trop"),
            "half a formula": (self.page({"power": "m/p +"}), "une valeur manque"),
            "an unknown sign": (self.page({"power": "m/p % 2"}), "incompris"),
            "a circle": (self.page({"power": "n1"}, {"power": "n0"}), "dépend de lui-même"),
            "no power": (self.page({}), "n0 : ni power:"),
            "a kind": (self.page({"power": "m/p", "kind": "solar"}), "kind « solar » inconnu (pv, grid"),
            "a place": (self.page({"power": "m/p", "at": "right-top"}), "at « right-top » inconnu"),
            "a scene": ({**self.page({"power": "m/p"}), "scene": "boat"}, "scene « boat »"),
            "a control's node": (self.page({"power": "m/p"}, controls=[{"node": "car"}]), "node « car » inconnu"),
            "no room": (self.page({"power": "m/p"}, controls=[{"node": "n0"}]), "pas de place"),
        }
        got = self.run_cases([{"overview": page} for page, _ in cases.values()])
        for (what, (_, message)), result in zip(cases.items(), got, strict=True):
            with self.subTest(what):
                self.assertIn(message, result.get("error", "no error"))

    def test_flow_directions(self) -> None:
        """Towards the hub: what supplies. From the hub: what consumes."""
        page = self.page(*({"id": k, "kind": k, "power": "m/p"} for k in ("grid", "pv", "battery", "house", "car")))
        flows = self.run_cases([{"overview": page, "values": self.VALUES}])[0]["flows"]
        self.assertEqual(flows, {"grid": 1000, "pv": 1000, "battery": -1000, "house": -1000, "car": -1000})

    def test_chargers_without_a_charging_server(self) -> None:
        page = self.page({"kind": "chargers", "at": "right", "power": "m/p"})
        got = self.run_cases([{"overview": page, "values": self.VALUES}, {"overview": page}])
        self.assertEqual([g["text"]["n0"] for g in got], [{"p": 1000, "cap": "en charge"}, {"p": None, "cap": "pas de mesure"}])


class ReferencesExist(unittest.TestCase):
    """A renamed device or channel must not leave an empty curve behind."""

    @staticmethod
    def catalogue(site: str) -> dict[str, set[str]]:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "config"
            target.mkdir()
            (target / "config.yaml").write_text(f"site: {site}\n")
            shutil.copy(CONFIG / f"devices.{site}.yaml", target)
            secret = target / "eniris.yaml"
            secret.write_text("username: u\npassword: p\n")
            with mock.patch.dict(os.environ, {"SMARTCAMPUS_EMS_ROOT": tmp}):
                config = load_config()
                for device in config.devices:
                    if device.eniris:
                        device.eniris["credentials_file"] = str(secret)
                drivers = {d.dkey: create_driver(d) for d in config.devices if d.enabled}
        signals = f"signals_{site}"
        built = build_catalogue(config, drivers, (DayAheadService(enabled=True, publish_device=signals),
                                                  HouseholdProfileService(enabled=True, publish_device=signals)))
        return {dkey: set(device["channels"]) for dkey, device in built["devices"].items()}

    @staticmethod
    def references(web: dict) -> set[tuple[str, str]]:
        """Every (device, channel) the file names."""
        ov = web["overview"]
        texts = [n[k] for n in ov["nodes"] for k in ("power", "soc", "capacity", "plugged") if k in n]
        texts += [*ov["plot"]["channels"], *ov["fast"].get("channels", []), ov["price_channel"]]
        found = {(d, c) for text in texts for d, c in re.findall(r"([a-z]\w*)/(\w+)", text)}
        lists = web["monitoring"].get("lists", {})

        def walk(node: Any) -> None:
            if isinstance(node, list):
                for item in node:
                    walk(item)
            elif isinstance(node, dict):
                if isinstance(node.get("device"), str) and isinstance(node.get("channel"), str):
                    found.add((node["device"], node["channel"]))
                for value in node.values():
                    walk(value)

        for page in web["monitoring"]["pages"]:
            if page.get("source"):              # chargers known to the host only
                continue
            walk(page)
            for w in page["widgets"]:
                devices = w.get("devices", [])
                devices = [d["device"] for d in (lists[devices] if isinstance(devices, str) else devices)]
                rows = w.get("rows", [])
                rows = lists[rows] if isinstance(rows, str) else rows
                channels = [r["channel"] for r in rows] + w.get("channels", []) + w.get("secondaryChannels", [])
                if w["type"] == "multiseries":
                    channels.append(w["channel"])
                if w["type"] == "balance":
                    channels += [w[k]["channel"] for k in ("grid", "pv", "battery", "demand") if k in w]
                    channels += [c["channel"] for c in w["consumption"]]
                found |= {(d, c) for d in devices or [w.get("device")] if d for c in channels}
        found |= {tuple(s["price"].split("/")) for s in web.get("stats", [])}
        return found

    def test_devices_and_channels(self) -> None:
        for site in SITES:
            web = yaml.safe_load((CONFIG / f"web.{site}.yaml").read_text(encoding="utf-8"))["web"]
            known = self.catalogue(site)
            named = self.references(web)
            self.assertGreater(len(named), 40)
            with self.subTest(site):
                self.assertEqual(sorted(f"{d}/{c}" for d, c in named if c not in known.get(d, ())), [])

    def test_controls(self) -> None:
        """What a page can set is what the registry lets it set."""
        for site in SITES:
            web = yaml.safe_load((CONFIG / f"web.{site}.yaml").read_text(encoding="utf-8"))["web"]
            registry = yaml.safe_load((CONFIG / f"devices.{site}.yaml").read_text(encoding="utf-8"))
            offered = set()
            for device in registry["devices"]:
                control = device.get("control") or {}
                offered |= {(device["dkey"], item["id"]) for item in control.get("items", [])}
                if "power" in control:
                    offered.add((device["dkey"], ""))
            for control in web["overview"]["controls"]:
                if "locked" not in control:
                    with self.subTest(site=site, control=control["node"]):
                        self.assertIn((control["device"], control.get("control", "")), offered)


class NoSiteInTheCore(unittest.TestCase):
    def test_t_r3_grep(self) -> None:
        pattern = re.compile(r"b49|b52|sma_b49|sigen_b52|ambibox_b49|eniris_b52|eem_b52")
        found = []
        for folder in ("src", "web"):
            for path in sorted((ROOT / folder).rglob("*")):
                if path.is_file() and path.suffix not in (".pyc", ".svg", ".png") and ".egg-info" not in str(path):
                    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                        if pattern.search(line):
                            found.append(f"{path.relative_to(ROOT)}:{i}: {line.strip()[:100]}")
        self.assertEqual(found, [])

    def test_a_collector_without_a_site_name_does_not_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("realtime: false\n")
            with self.assertRaisesRegex(ValueError, "`site:` is missing"):
                load_config(path)


if __name__ == "__main__":
    unittest.main()
