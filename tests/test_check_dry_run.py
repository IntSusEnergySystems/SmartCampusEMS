"""deploy/check_dry_run.py: what a Pi dry run may and may not show (T-DEP-2).

The sample lines use the format of a real push (`rsync … --itemize-changes`
from the workstation to a Pi): `<` for a file sent, `.` for attributes only.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "deploy" / "check_dry_run.py"
SPEC = importlib.util.spec_from_file_location("check_dry_run", MOD_PATH)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)

S = mod.SENTINEL


class ParityModeTests(unittest.TestCase):
    def test_allowed_lines(self) -> None:
        lines = [
            "*deleting   tests/test_old.py",
            "*deleting   server/bridge.py",
            "*deleting   deploy/deploy.sh",
            "*deleting   deploy/pi-root/http-tunnel.sh",
            "*deleting   scripts/README.old",
            "cannot delete non-empty directory: tests",
            "cannot delete non-empty directory: eniris",
            "<f+++++++++ deploy/assemble.sh",
            "<f+++++++++ deploy/push_pi.sh",
            "<f+++++++++ deploy/push_server.sh",
            "<f+++++++++ deploy/check_dry_run.py",
            "<fcsT...... scripts/README.md",
            "<fc.t...... deploy/README.md",
            "cd+++++++++ deploy/",
            ".d..t...... src/smartcampus_ems/",
            ".f..t...... src/smartcampus_ems/collector.py",       # same content, new mtime
            ".f...p..... config/devices.b49.yaml",                # permissions only
            ".f....og... scripts/sc.py",                          # owner only
            "",
            S,
        ]
        self.assertEqual(mod.check_lines(lines, require_sentinel=True), [])

    def test_refused_lines(self) -> None:
        bad_cases = [
            "*deleting   src/smartcampus_ems/collector.py",
            "*deleting   config/devices.b49.yaml",
            "*deleting   config/strategy.b52.local_only.py",       # exists only on the Pi
            "*deleting   scripts/sc.py",
            "*deleting   requirements.txt",
            "cannot delete non-empty directory: config/profiles",
            "<f+++++++++ deploy/extra.sh",
            "<f+++++++++ src/smartcampus_ems/new_module.py",
            "<fcsT...... src/smartcampus_ems/collector.py",
            "<fc.t...... src/smartcampus_ems/override.py",
            "<fcsT...... config/devices.b49.yaml",
            "<fcsT...... config/profiles/household_fr2007_2750kwh.csv.gz",
            "<fcsT...... deploy/smartcampus-ems.service",
            "<fcsT...... deploy/update.sh",
            "<fcsT...... requirements.txt",
            "rsync: connection unexpectedly closed",
        ]
        for case in bad_cases:
            with self.subTest(case=case):
                self.assertEqual(mod.check_lines([case, S], require_sentinel=True), [case])

    def test_expect_allows_named_changes_only(self) -> None:
        lines = ["<fc.t...... src/smartcampus_ems/override.py",
                 "<fc.t...... src/smartcampus_ems/setpoint_hold.py",
                 "<fcsT...... src/smartcampus_ems/collector.py", S]
        bad = mod.check_lines(lines, expect={"src/smartcampus_ems/override.py",
                                             "./src/smartcampus_ems/setpoint_hold.py"},
                              require_sentinel=True)
        self.assertEqual(bad, ["<fcsT...... src/smartcampus_ems/collector.py"])

    def test_expect_never_allows_a_protected_deletion(self) -> None:
        line = "*deleting   src/smartcampus_ems/override.py"
        self.assertEqual(mod.check_lines([line, S], expect={"src/smartcampus_ems/override.py"},
                                         require_sentinel=True), [line])


class SentinelTests(unittest.TestCase):
    def test_empty_output_fails(self) -> None:
        self.assertEqual(len(mod.check_lines([], require_sentinel=True)), 1)

    def test_output_without_sentinel_fails(self) -> None:
        bad = mod.check_lines([".d..t...... src/"], require_sentinel=True)
        self.assertEqual(len(bad), 1)
        self.assertIn("missing final line", bad[0])

    def test_lines_after_the_sentinel_fail(self) -> None:
        self.assertEqual(len(mod.check_lines([S, "*deleting   tests/x.py"], require_sentinel=True)), 1)


class DeployModeTests(unittest.TestCase):
    def test_code_changes_pass_protected_deletions_fail(self) -> None:
        ok = ["<fcsT...... src/smartcampus_ems/collector.py",
              "<f+++++++++ src/smartcampus_ems/new_module.py",
              "<fcsT...... config/devices.b49.yaml",
              "*deleting   tests/test_old.py", S]
        self.assertEqual(mod.check_lines(ok, mode="deploy", require_sentinel=True), [])
        bad = "*deleting   config/eniris_only_on_pi.yaml"
        self.assertEqual(mod.check_lines([bad, S], mode="deploy", require_sentinel=True), [bad])


class CommandLineTests(unittest.TestCase):
    def run_cli(self, text: str, *args: str) -> int:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as fh:
            fh.write(text)
        try:
            return subprocess.run([sys.executable, str(MOD_PATH), fh.name, *args],
                                  capture_output=True, text=True).returncode
        finally:
            os.unlink(fh.name)

    def test_exit_codes(self) -> None:
        self.assertEqual(self.run_cli(""), 1)
        self.assertEqual(self.run_cli(f".d..t...... src/\n{S}\n"), 0)
        changed = f"<fc.t...... src/smartcampus_ems/override.py\n{S}\n"
        self.assertEqual(self.run_cli(changed), 1)
        self.assertEqual(self.run_cli(changed, "--expect", "src/smartcampus_ems/override.py"), 0)
        self.assertEqual(self.run_cli(changed, "--mode", "deploy"), 0)


if __name__ == "__main__":
    unittest.main()
