from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

MOD_PATH = Path(__file__).resolve().parents[1] / "deploy" / "check_dry_run.py"
SPEC = importlib.util.spec_from_file_location("check_dry_run", MOD_PATH)
assert SPEC and SPEC.loader
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


class CheckDryRunTests(unittest.TestCase):
    def test_allowed_lines(self) -> None:
        lines = [
            "*deleting   tests/test_old.py",
            "*deleting   server/bridge.py",
            "*deleting   deploy/deploy.sh",
            "*deleting   scripts/README.old",
            ">f+++++++++ deploy/assemble.sh",
            ">f+++++++++ deploy/push_pi.sh",
            ">f+++++++++ deploy/push_server.sh",
            ">f+++++++++ deploy/check_dry_run.py",
            ">fcsT...... scripts/README.md",
            ">fc.t...... deploy/README.md",
            "cd+++++++++ deploy/",
            ".d..t...... src/smartcampus_ems/",
            "",
        ]
        self.assertEqual(mod.check_lines(lines), [])

    def test_refused_lines(self) -> None:
        bad_cases = [
            "*deleting   src/smartcampus_ems/collector.py",
            "*deleting   config/devices.b49.yaml",
            "*deleting   scripts/sc.py",
            "*deleting   requirements.txt",
            ">f+++++++++ deploy/extra.sh",
            ">fcsT...... src/smartcampus_ems/collector.py",
            ">fcsT...... config/devices.b49.yaml",
            ">fcsT...... config/profiles/household_fr2007_2750kwh.csv.gz",
            ">fcsT...... deploy/smartcampus-ems.service",
            ">fcsT...... deploy/update.sh",
        ]
        for case in bad_cases:
            with self.subTest(case=case):
                self.assertEqual(mod.check_lines([case]), [case])


if __name__ == "__main__":
    unittest.main()
