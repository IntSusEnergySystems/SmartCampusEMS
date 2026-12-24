from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSEMBLE = ROOT / "deploy" / "assemble.sh"
CAMPUS = ROOT / "tests" / "fixtures" / "sites" / "campus"


class AssembleTests(unittest.TestCase):
    def test_assemble_expected_layout_and_refuses_nonempty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "tree"
            subprocess.run(
                ["bash", str(ASSEMBLE), str(ROOT), str(CAMPUS), str(out)],
                check=True,
            )
            ems = out / "EMS"
            top = sorted(p.name for p in ems.iterdir())
            self.assertEqual(top, ["config", "deploy", "requirements.txt", "scripts", "src"])
            self.assertTrue((ems / "src" / "smartcampus_ems" / "collector.py").is_file())
            self.assertTrue((ems / "scripts" / "sc.py").is_file())
            self.assertTrue((ems / "deploy" / "assemble.sh").is_file())
            self.assertTrue((ems / "config" / "devices.b49.yaml").is_file())

            # A site with its own pages and tools; nothing else changes.
            site = Path(tmp) / "site"
            shutil.copytree(ROOT / "tests" / "fixtures" / "sites" / "local", site)
            (site / "scripts" / "__pycache__").mkdir(parents=True)
            (site / "scripts" / "probe.py").write_text("")
            other = Path(tmp) / "other"
            subprocess.run(["bash", str(ASSEMBLE), str(ROOT), str(site), str(other)], check=True)
            self.assertEqual({p.name for p in (other / "EMS").iterdir()} - set(top), {"pages"})
            self.assertTrue((other / "EMS" / "pages" / "rooms.html").is_file())
            # Its tools next to the ones of the core.
            self.assertEqual({p.name for p in (other / "EMS" / "scripts").iterdir()}
                             - {p.name for p in (ems / "scripts").iterdir()}, {"probe.py"})

            # Non-empty output directory must be refused.
            rc = subprocess.run(
                ["bash", str(ASSEMBLE), str(ROOT), str(CAMPUS), str(out)],
                capture_output=True,
            ).returncode
            self.assertNotEqual(rc, 0)


if __name__ == "__main__":
    unittest.main()
