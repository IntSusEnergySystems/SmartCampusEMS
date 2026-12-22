"""tools/port_upstream.py: port one upstream commit through the manifest (ROADMAP B7).

Each test builds a throwaway "upstream" repository and a throwaway "local"
repository with a small manifest, runs the tool between them, and checks its
output, its exit code and the local files. No network.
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
TOOL = ROOT / "tools" / "port_upstream.py"


def _load_tool():
    spec = importlib.util.spec_from_file_location("port_upstream", TOOL)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up by name
    spec.loader.exec_module(module)
    return module


port_upstream = _load_tool()


def git_env() -> dict[str, str]:
    """No user or system git config, a fixed identity, no inherited GIT_* state."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Port Test",
        "GIT_AUTHOR_EMAIL": "port-test@localhost",
        "GIT_COMMITTER_NAME": "Port Test",
        "GIT_COMMITTER_EMAIL": "port-test@localhost",
    })
    return env


APP = b"".join(b"line %02d\n" % i for i in range(1, 31)).replace(
    b"line 15\n", b"-- a/EMS/app.py\n")  # looks like a diff header once removed
WIN = b"first\r\ncaf\xe9 latin-1\r\nmiddle\r\nlast\r\n"  # CRLF, not UTF-8
LOGO = bytes(range(256)) * 4  # binary, with NUL bytes

# upstream path -> (local path, initial content)
FILES = {
    "EMS/app.py": ("src/app.py", APP),
    "EMS/win.txt": ("win.txt", WIN),
    "EMS/logo.bin": ("assets/logo.bin", LOGO),
    "EMS/old_name.py": ("src/old_name.py", b"def old():\n    return 1\n"),
    "EMS/gone.py": ("src/gone.py", b"gone = True\n"),
    "sql/migrations/003_ems.sql": ("sql/mysql/migrations/003_ems.sql", b"CREATE TABLE ems_x (id INT);\n"),
    "docs/my notes.md": ("docs/devices/my notes.md", b"# Notes\n\none\ntwo\n"),
    "EMS/donn\u00e9es.txt": ("docs/donn\u00e9es.txt", b"a\n\nb\n"),
}
SITE_ONLY = {"EMS/site_strategy.py": b"SITE = 'b49'\n"}  # upstream only, not in the manifest


class PortUpstreamTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.env = git_env()
        self.up = self.tmp / "upstream"
        self.local = self.tmp / "local"
        self.manifest = self.tmp / "import_manifest.tsv"

        self.git(self.tmp, "init", "-q", str(self.up))
        for path, (_, content) in FILES.items():
            self.write(self.up / path, content)
        for path, content in SITE_ONLY.items():
            self.write(self.up / path, content)
        self.base = self.commit_up({}, "initial")

        self.git(self.tmp, "init", "-q", str(self.local))
        for dest, content in FILES.values():
            self.write(self.local / dest, content)
        self.git(self.local, "add", "-A")
        self.git(self.local, "commit", "-q", "-m", "import")

        rows = ["# Imported from upstream@" + self.base,
                "# dest\tsource\tsource_sha256\tdest_sha256\tstatus",
                "dest\tsource\tsource_sha256\tdest_sha256\tstatus"]
        rows += [f"{dest}\t{src}\tx\tx\tunchanged" for src, (dest, _) in FILES.items()]
        self.manifest.write_text("\n".join(rows) + "\n", encoding="utf-8")

    # -- helpers ---------------------------------------------------------------

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    @staticmethod
    def write(path: Path, content: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def commit_up(self, changes: dict[str, bytes | None], message: str) -> str:
        """Write (bytes) or delete (None) upstream files, commit, return the id."""
        for path, content in changes.items():
            if content is None:
                (self.up / path).unlink()
            else:
                self.write(self.up / path, content)
        self.git(self.up, "add", "-A")
        self.git(self.up, "commit", "-q", "--allow-empty", "-m", message)
        return self.git(self.up, "rev-parse", "HEAD")

    def port(self, commit: str, *options: str, env: dict[str, str] | None = None,
             ) -> subprocess.CompletedProcess[str]:
        head = self.git(self.up, "rev-parse", "HEAD")
        proc = subprocess.run(
            [sys.executable, str(TOOL), "--repo", str(self.local), "--manifest", str(self.manifest),
             *options, str(self.up), commit],
            env=env or self.env, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        # The upstream repository is only read.
        self.assertEqual(self.git(self.up, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(self.up, "status", "--porcelain"), "")
        return proc

    def local_bytes(self, dest: str) -> bytes:
        return (self.local / dest).read_bytes()

    def file_lines(self, proc: subprocess.CompletedProcess[str]) -> list[str]:
        """Output lines that report one upstream file (all but notes and summary)."""
        lines = proc.stdout.splitlines()
        self.assertTrue(lines and lines[-1].startswith("summary"), proc.stdout)
        return [ln for ln in lines[:-1] if not ln.startswith(("dry run:", "no files changed"))]

    def assert_local_unchanged(self) -> None:
        self.assertEqual(self.git(self.local, "status", "--porcelain", "--untracked-files=all"), "")

    # -- tests -----------------------------------------------------------------

    def test_text_change_ported(self) -> None:
        new_app = APP.replace(b"line 03\n", b"line 03 changed\n").replace(
            b"-- a/EMS/app.py\n", b"++ b/EMS/app.py\n")
        new_notes = b"# Notes\n\none\ntwo\nthree\n"
        commit = self.commit_up({"EMS/app.py": new_app, "docs/my notes.md": new_notes}, "text")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sorted(self.file_lines(proc)),
                         ["ported: docs/devices/my notes.md", "ported: src/app.py"])
        self.assertIn("summary: 2 file(s): 2 ported", proc.stdout)
        self.assertEqual(self.local_bytes("src/app.py"), new_app)
        self.assertEqual(self.local_bytes("docs/devices/my notes.md"), new_notes)

    def test_crlf_and_non_utf8_preserved(self) -> None:
        new_win = WIN.replace(b"middle\r\n", b"middle \xe0 changed\r\n")
        commit = self.commit_up({"EMS/win.txt": new_win}, "crlf")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.file_lines(proc), ["ported: win.txt"])
        self.assertEqual(self.local_bytes("win.txt"), new_win)

    def test_binary_change_ported(self) -> None:
        new_logo = LOGO[:100] + b"\x00\xffchanged\x00" + LOGO[120:]
        commit = self.commit_up({"EMS/logo.bin": new_logo}, "binary")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.file_lines(proc), ["ported: assets/logo.bin"])
        self.assertEqual(self.local_bytes("assets/logo.bin"), new_logo)

    def test_binary_change_on_different_local_file_rejected(self) -> None:
        self.write(self.local / "assets/logo.bin", b"local logo\x00")
        commit = self.commit_up({"EMS/logo.bin": LOGO + b"\x00more"}, "binary")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1)
        (line,) = self.file_lines(proc)
        self.assertTrue(line.startswith("REJECTED: assets/logo.bin (no .rej:"), line)
        self.assertEqual(self.local_bytes("assets/logo.bin"), b"local logo\x00")

    def test_deletion_reported_and_local_file_kept(self) -> None:
        commit = self.commit_up({"EMS/gone.py": None}, "delete")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.file_lines(proc), ["DELETED upstream: src/gone.py"])
        self.assertEqual(self.local_bytes("src/gone.py"), b"gone = True\n")
        self.assert_local_unchanged()

    def test_rename_reported_and_nothing_ported(self) -> None:
        content = FILES["EMS/old_name.py"][1]
        commit = self.commit_up({"EMS/old_name.py": None, "EMS/new_name.py": content}, "rename")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.file_lines(proc),
                         ["RENAMED upstream: EMS/old_name.py -> EMS/new_name.py (local: src/old_name.py)"])
        self.assert_local_unchanged()

    def test_migration_edit_refused(self) -> None:
        commit = self.commit_up(
            {"sql/migrations/003_ems.sql": b"CREATE TABLE ems_x (id INT, v INT);\n"}, "edit migration")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.file_lines(proc),
                         ["REFUSED migration edit: sql/mysql/migrations/003_ems.sql"])
        self.assert_local_unchanged()

    def test_migration_delete_refused(self) -> None:
        commit = self.commit_up({"sql/migrations/003_ems.sql": None}, "drop migration")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.file_lines(proc),
                         ["REFUSED migration edit: sql/mysql/migrations/003_ems.sql (deleted upstream)"])
        self.assert_local_unchanged()

    def test_new_files_next_to_imported_files_need_a_human(self) -> None:
        # A new upstream driver must not be left behind at the cut-over.
        commit = self.commit_up({"sql/migrations/040_new.sql": b"CREATE TABLE ems_y (id INT);\n",
                                 "EMS/brand_new.py": b"x = 1\n"}, "new files")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        lines = sorted(self.file_lines(proc))
        self.assertEqual([ln.split(" (")[0] for ln in lines],
                         ["NOT IMPORTED: EMS/brand_new.py", "NOT IMPORTED: sql/migrations/040_new.sql"])
        for ln in lines:
            self.assertIn("(new file in an imported directory", ln)
        self.assert_local_unchanged()

    def test_new_site_file_elsewhere_exits_0(self) -> None:
        commit = self.commit_up({"site/notes.md": b"# site\n"}, "site file")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self.file_lines(proc), ["NOT IMPORTED: site/notes.md"])
        self.assert_local_unchanged()

    def test_ported_and_site_file_exits_0(self) -> None:
        # The site file existed before (not added): it simply stays in the site repository.
        commit = self.commit_up({"EMS/app.py": APP + b"line 31\n",
                                 "EMS/site_strategy.py": b"SITE = 'b52'\n"}, "mixed")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sorted(self.file_lines(proc)),
                         ["NOT IMPORTED: EMS/site_strategy.py", "ported: src/app.py"])
        self.assertEqual(self.local_bytes("src/app.py"), APP + b"line 31\n")

    def test_merge_commit_refused(self) -> None:
        side = self.commit_up({"EMS/app.py": APP + b"side\n"}, "side")
        tree = self.git(self.up, "rev-parse", f"{side}^{{tree}}")
        merge = self.git(self.up, "commit-tree", tree, "-p", side, "-p", self.base, "-m", "merge")
        proc = self.port(merge)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("merge commit", proc.stderr)
        self.assertIn("individual commits", proc.stderr)
        self.assertEqual(self.file_lines(proc), [])
        self.assert_local_unchanged()

    def test_conflicting_hunk_rejected_with_rej_file(self) -> None:
        self.write(self.local / "src/app.py", APP.replace(b"line 05\n", b"line 05 local\n"))
        self.git(self.local, "commit", "-q", "-am", "local edit")
        new_app = APP.replace(b"line 05\n", b"line 05 upstream\n").replace(
            b"line 25\n", b"line 25 upstream\n")
        commit = self.commit_up({"EMS/app.py": new_app}, "conflict")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.file_lines(proc), ["REJECTED: src/app.py"])
        rej = self.local / "src/app.py.rej"
        self.assertTrue(rej.is_file())
        self.assertIn(b"+line 05 upstream", rej.read_bytes())
        # The hunk that applies is applied; the local edit is kept.
        text = self.local_bytes("src/app.py")
        self.assertIn(b"line 25 upstream\n", text)
        self.assertIn(b"line 05 local\n", text)

    def test_dry_run_changes_nothing(self) -> None:
        commit = self.commit_up({"EMS/app.py": APP.replace(b"line 03\n", b"line 03 x\n"),
                                 "EMS/gone.py": None}, "dry")
        proc = self.port(commit, "--dry-run")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(sorted(self.file_lines(proc)),
                         ["DELETED upstream: src/gone.py", "ported: src/app.py"])
        self.assertIn("summary (dry run, nothing changed)", proc.stdout)
        self.assert_local_unchanged()

    def test_dry_run_conflict_reported_without_rej(self) -> None:
        self.write(self.local / "src/app.py", APP.replace(b"line 05\n", b"line 05 local\n"))
        self.git(self.local, "commit", "-q", "-am", "local edit")
        commit = self.commit_up({"EMS/app.py": APP.replace(b"line 05\n", b"line 05 up\n")}, "c")
        proc = self.port(commit, "--dry-run")
        self.assertEqual(proc.returncode, 1)
        (line,) = self.file_lines(proc)
        self.assertTrue(line.startswith("REJECTED: src/app.py"), line)
        self.assert_local_unchanged()

    def test_user_git_config_cannot_change_the_port(self) -> None:
        hostile = self.tmp / "hostile.gitconfig"
        hostile.write_text(
            "[core]\n\tquotepath = true\n"
            "[diff]\n\tnoprefix = true\n\tmnemonicPrefix = true\n\texternal = false\n"
            "\trenames = copies\n\tcontext = 0\n\tsuppressBlankEmpty = true\n"
            "[color]\n\tui = always\n\tdiff = always\n"
            "[apply]\n\twhitespace = fix\n\tignoreWhitespace = change\n"
            '[diff "hexdump"]\n\ttextconv = od -c\n',
            encoding="utf-8")
        self.write(self.up / ".git/info/attributes", b"*.bin diff=hexdump\n")
        new_app = APP.replace(b"line 10\n", b"line 10 trailing   \n")
        new_fr = b"a\n\nb\nc\n"
        new_logo = LOGO + b"\x00tail"
        commit = self.commit_up({"EMS/app.py": new_app, "EMS/donn\u00e9es.txt": new_fr,
                                 "EMS/logo.bin": new_logo}, "config")
        proc = self.port(commit, env={**self.env, "GIT_CONFIG_GLOBAL": str(hostile),
                                      "GIT_DIFF_OPTS": "--unified=0"})
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(sorted(self.file_lines(proc)),
                         ["ported: assets/logo.bin", "ported: docs/donn\u00e9es.txt", "ported: src/app.py"])
        self.assertEqual(self.local_bytes("src/app.py"), new_app)  # trailing spaces kept
        self.assertEqual(self.local_bytes("assets/logo.bin"), new_logo)
        self.assertEqual(self.local_bytes("docs/donn\u00e9es.txt"), new_fr)

    def test_unknown_commit_is_an_error(self) -> None:
        proc = self.port("0123456789abcdef0123456789abcdef01234567")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("unknown commit", proc.stderr)

    def test_every_file_line_has_exactly_one_known_prefix(self) -> None:
        content = FILES["EMS/old_name.py"][1]
        commit = self.commit_up({
            "EMS/app.py": APP + b"end\n",
            "EMS/gone.py": None,
            "EMS/old_name.py": None, "EMS/new_name.py": content,
            "sql/migrations/003_ems.sql": b"-- edited\n",
            "EMS/brand_new.py": b"x = 1\n",
        }, "everything")
        proc = self.port(commit)
        self.assertEqual(proc.returncode, 1)
        prefixes = [p + ":" for p in port_upstream.OUTCOMES]
        lines = self.file_lines(proc)
        self.assertEqual(len(lines), 5, proc.stdout)
        for line in lines:
            self.assertEqual(sum(line.startswith(p) for p in prefixes), 1, line)
        self.assertIn("summary: 5 file(s): 1 ported, 1 NOT IMPORTED, 1 DELETED upstream, "
                      "1 RENAMED upstream, 1 REFUSED migration edit", proc.stdout)


class HelperTests(unittest.TestCase):
    def test_real_manifest_parses_without_header(self) -> None:
        mapping = port_upstream.load_source_map()
        self.assertEqual(mapping.get("EMS/.gitignore"), ".gitignore")
        self.assertNotIn("source", mapping)
        self.assertTrue(all(not k.startswith("#") for k in mapping))

    def test_quote_path_like_git(self) -> None:
        self.assertEqual(port_upstream.quote_path(b"a/plain name.py"), b"a/plain name.py")
        self.assertEqual(port_upstream.quote_path(b'a/q"t\\x'), b'"a/q\\"t\\\\x"')
        self.assertEqual(port_upstream.quote_path(b"a/tab\there"), b'"a/tab\\there"')
        self.assertEqual(port_upstream.quote_path("a/é".encode()), "a/é".encode())

    def test_only_header_lines_are_rewritten(self) -> None:
        diff = (b"diff --git a/EMS/x.py b/EMS/x.py\n"
                b"index 1111111111111111111111111111111111111111..2222222222222222222222222222222222222222 100644\n"
                b"--- a/EMS/x.py\n+++ b/EMS/x.py\n@@ -1 +1 @@\n"
                b"--- a/EMS/x.py\n+++ b/EMS/x.py\n")
        out = port_upstream.rewrite_diff_paths(diff, "src/x.py").splitlines()
        self.assertEqual(out[0], b"diff --git a/src/x.py b/src/x.py")
        self.assertEqual(out[2:4], [b"--- a/src/x.py", b"+++ b/src/x.py"])
        self.assertEqual(out[5:], [b"--- a/EMS/x.py", b"+++ b/EMS/x.py"])


if __name__ == "__main__":
    unittest.main()
