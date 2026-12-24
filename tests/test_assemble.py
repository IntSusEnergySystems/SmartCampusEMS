from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSEMBLE = ROOT / "deploy" / "assemble.sh"


class AssembleTests(unittest.TestCase):
    def test_assemble_expected_layout_and_refuses_nonempty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "tree"
            subprocess.run(
                ["bash", str(ASSEMBLE), str(ROOT), str(ROOT), str(out)],
                check=True,
            )
            ems = out / "EMS"
            top = sorted(p.name for p in ems.iterdir())
            self.assertEqual(top, ["config", "deploy", "requirements.txt", "scripts", "src"])
            self.assertTrue((ems / "src" / "smartcampus_ems" / "collector.py").is_file())
            self.assertTrue((ems / "scripts" / "sc.py").is_file())
            self.assertTrue((ems / "deploy" / "assemble.sh").is_file())
            self.assertTrue((ems / "config" / "devices.b49.yaml").is_file())

            # A site with its own pages, and nothing else changes.
            site = ROOT / "tests" / "fixtures" / "sites" / "local"
            other = Path(tmp) / "other"
            subprocess.run(["bash", str(ASSEMBLE), str(ROOT), str(site), str(other)], check=True)
            self.assertEqual({p.name for p in (other / "EMS").iterdir()} - set(top), {"pages"})
            self.assertTrue((other / "EMS" / "pages" / "rooms.html").is_file())

            # Non-empty output directory must be refused.
            rc = subprocess.run(
                ["bash", str(ASSEMBLE), str(ROOT), str(ROOT), str(out)],
                capture_output=True,
            ).returncode
            self.assertNotEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
