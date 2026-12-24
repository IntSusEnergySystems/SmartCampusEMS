#!/usr/bin/env python3
"""Server and Pi names are settings without a default (ROADMAP R0 step 6).

A tool started without them must say so and touch nothing: before 1.0.1 it
silently acted on the B49 Pi.

Run: PYTHONPATH=src python3 -m unittest tests.test_no_site_defaults -v
"""

from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

EMS_ROOT = Path(__file__).resolve().parents[1]


class Sandbox(unittest.TestCase):
    """Runs scripts with stand-ins for ssh, rsync, systemctl... first in PATH;
    each one records its command line and does nothing."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.log = self.tmp / "calls.log"
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name in ("ssh", "rsync", "scp", "sudo"):
            self.stand_in(self.bin / name)
        self.stand_in(self.bin / "systemctl", exit_code=3)      # "not active"

    def stand_in(self, path: Path, exit_code: int = 0) -> None:
        path.write_text(f'#!/bin/sh\necho "{path.name} $*" >> "{self.log}"\nexit {exit_code}\n',
                        encoding="utf-8")
        path.chmod(0o755)

    def run_script(self, *cmd, **env) -> subprocess.CompletedProcess:
        base = {k: v for k, v in os.environ.items()
                if k not in ("SC_PI", "SC_SITE", "SC_PI_DIR", "BRIDGE_USER")}
        return subprocess.run([str(c) for c in cmd], text=True, capture_output=True, timeout=60,
                              env={**base, "PATH": f"{self.bin}:{base['PATH']}", **env})

    def calls(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


class RequiredSettings(Sandbox):
    def test_sc_refuses_to_guess_the_pi(self):
        for args in (["status"], ["clear"], ["charge", "1000"]):
            with self.subTest(args=args):
                r = self.run_script(sys.executable, EMS_ROOT / "scripts/sc.py", *args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("SC_PI is not set", r.stderr)
                self.assertEqual(self.calls(), "")

    def test_sc_help_works_without_a_pi(self):
        r = self.run_script(sys.executable, EMS_ROOT / "scripts/sc.py", "--help")
        self.assertEqual((r.returncode, self.calls()), (0, ""), r.stderr)
        self.assertIn("SC_PI=<ssh host>", r.stdout)

    def test_sc_help_of_every_command(self):
        """Python 3.14 formats every help text at start: one bad "%" breaks all commands."""
        sc = EMS_ROOT / "scripts/sc.py"
        listed = self.run_script(sys.executable, sc, "--help", COLUMNS="500", NO_COLOR="1").stdout
        commands = re.search(r"\{([a-z0-9_,-]+)\}", listed).group(1).split(",")
        self.assertIn("limit", commands)
        for command in commands:
            with self.subTest(command=command):
                r = self.run_script(sys.executable, sc, command, "--help")
                self.assertEqual((r.returncode, self.calls()), (0, ""), r.stderr)

    def test_sc_uses_the_given_pi(self):
        self.run_script(sys.executable, EMS_ROOT / "scripts/sc.py", "show", SC_PI="some-pi")
        self.assertIn(" some-pi ", self.calls())


class InstallMosquitto(Sandbox):
    def test_the_broker_name_is_required(self):
        r = self.run_script("bash", EMS_ROOT / "server/install_mosquitto.sh", BROKER_HOST="")
        self.assertEqual((r.returncode, self.calls()), (1, ""))
        self.assertIn("BROKER_HOST is not set", r.stderr)


class InstallBridge(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.dir = self.tmp / "bridge"
        shutil.copytree(EMS_ROOT / "server", self.dir,
                        ignore=shutil.ignore_patterns(".venv", "config.yaml", "*.local", "__pycache__"))
        venv = self.dir / ".venv" / "bin"
        venv.mkdir(parents=True)
        self.stand_in(venv / "pip")
        (venv / "python").symlink_to(sys.executable)

    @unittest.skipIf(os.geteuid() == 0, "as root the script installs the unit in /etc")
    def test_the_unit_gets_the_user_and_the_directory(self):
        r = self.run_script("bash", self.dir / "install_bridge.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        unit = (self.dir / "smartcampus-ems-bridge.service.local").read_text(encoding="utf-8")
        self.assertIn(f"User={getpass.getuser()}\n", unit)
        self.assertIn(f"WorkingDirectory={self.dir}\n", unit)
        self.assertIn(f"ExecStart={self.dir}/.venv/bin/python bridge.py\n", unit)
        settings = [line for line in unit.splitlines() if not line.startswith("#")]
        self.assertNotIn("@", "\n".join(settings))
        self.assertIn("smartcampus-ems-bridge.service.local /etc/systemd/system/"
                      "smartcampus-ems-bridge.service", r.stdout)

    def test_root_is_refused_as_the_service_user(self):
        r = self.run_script("bash", self.dir / "install_bridge.sh", BRIDGE_USER="root")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("must not run as root", r.stderr)


if __name__ == "__main__":
    unittest.main()
