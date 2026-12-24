"""tools/web_snapshot.py: the strict `pair` mode and the auth probes of `compare`."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import web_snapshot as ws  # noqa: E402


def serve(make_body):
    """Start a local server whose GET answers make_body(path, hit) -> (status, bytes)."""
    hits = {"n": 0}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            hits["n"] += 1
            status, body = make_body(self.path, hits["n"])
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def js(obj) -> bytes:
    return json.dumps(obj).encode()


class CanonicalTests(unittest.TestCase):
    def test_clock_fields_are_masked(self):
        a = js({"now": 1, "ages": {"x": 3}, "v": 2})
        b = js({"now": 9, "ages": {"x": 7}, "v": 2})
        self.assertEqual(ws.canonical(a), ws.canonical(b))

    def test_a_value_turning_null_is_caught(self):
        a = js({"now": 1, "price": 3.2})
        b = js({"now": 1, "price": None})
        self.assertNotEqual(ws.canonical(a), ws.canonical(b))
        self.assertIn("$.price", ws.first_difference(json.loads(a), json.loads(b)))

    def test_key_order_is_caught(self):
        a = js({"a": 1, "b": 2})
        b = js({"b": 2, "a": 1})
        self.assertNotEqual(ws.canonical(a), ws.canonical(b))

    def test_non_json_is_compared_byte_for_byte(self):
        self.assertEqual(ws.canonical(b"<html>x"), b"<html>x")


class PairTests(unittest.TestCase):
    def run_pair(self, body_a, body_b, urls, **more):
        sa, base_a = serve(body_a)
        sb, base_b = serve(body_b)
        self.addCleanup(sa.shutdown)
        self.addCleanup(sb.shutdown)
        out = Path(tempfile.mkdtemp())
        with mock.patch.object(ws, "read_urls", return_value=urls), \
                mock.patch.object(ws.time, "sleep", lambda s: None), \
                contextlib.redirect_stdout(io.StringIO()) as log:
            rc = ws.pair(base_a, base_b, out, **more)
        return rc, log.getvalue(), out

    def test_identical_servers_pass(self):
        body = lambda path, n: (200, js({"now": time.time(), "path": path}))
        rc, log, _ = self.run_pair(body, body, [("shape", "/x"), ("exact", "/y")])
        self.assertEqual(rc, 0, log)

    def test_a_real_difference_fails_and_keeps_both_bodies(self):
        rc, log, out = self.run_pair(
            lambda p, n: (200, js({"v": 1})),
            lambda p, n: (200, js({"v": None})),
            [("shape", "/x")],
        )
        self.assertEqual(rc, 1)
        self.assertIn("DIFF /x: $.v", log)
        self.assertEqual(len(list(out.iterdir())), 2)

    def test_a_status_difference_fails(self):
        rc, log, _ = self.run_pair(
            lambda p, n: (200, b"{}"),
            lambda p, n: (500, b"{}"),
            [("exact", "/x")],
        )
        self.assertEqual(rc, 1)
        self.assertIn("status 200 vs 500", log)

    def test_a_reading_inserted_between_two_requests_is_retried(self):
        # B is one reading ahead on its first answer only.
        rc, log, _ = self.run_pair(
            lambda p, n: (200, js({"rows": 1})),
            lambda p, n: (200, js({"rows": 2 if n == 1 else 1})),
            [("shape", "/x")],
        )
        self.assertEqual(rc, 0, log)
        self.assertIn("after 2 rounds", log)

    def test_files_changed_on_purpose(self):
        old, new = (lambda p, n: (200, b"old")), (lambda p, n: (200, b"new" if p != "/same.js" else b"old"))
        urls = [("exact", "/a.js"), ("exact", "/b.js"), ("exact", "/same.js")]
        rc, log, _ = self.run_pair(old, new, urls, rewritten=("/a.js", "/b.js"))
        self.assertEqual(rc, 0, log)
        rc, log, _ = self.run_pair(old, new, urls, rewritten=("/a.js",))
        self.assertIn("DIFF /b.js", log)
        self.assertEqual(rc, 1)
        rc, log, _ = self.run_pair(old, new, urls, rewritten=("/a.js", "/b.js", "/same.js"))
        self.assertIn("listed as rewritten, but it is the same", log)
        self.assertEqual(rc, 1)
        rc, log, _ = self.run_pair(old, lambda p, n: (500, b""), urls[:1], rewritten=("/a.js",))
        self.assertIn("status 200 vs 500", log)
        with self.assertRaises(SystemExit):
            self.run_pair(old, new, urls, rewritten=("/gone.js",))


class TakeTests(unittest.TestCase):
    def take(self, status, env):
        srv, base = serve(lambda path, n: (status, b"{}"))
        self.addCleanup(srv.shutdown)
        out = Path(tempfile.mkdtemp()) / "snap"
        with mock.patch.dict(ws.os.environ, env, clear=True), \
                mock.patch.object(ws, "read_urls", return_value=[("status401", "/a"), ("exact", "/b")]), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            rc = ws.take(base, out)
        return rc, err.getvalue(), out

    def test_refuses_without_credentials(self):
        rc, err, out = self.take(200, {})
        self.assertEqual(rc, 2)
        self.assertIn("EMS_WEB_AUTH is not set", err)
        self.assertFalse(out.exists())

    def test_refuses_when_the_credentials_are_rejected(self):
        rc, err, _ = self.take(401, {"EMS_WEB_AUTH": "u:wrong"})
        self.assertEqual(rc, 1)
        self.assertIn("answered 401", err)

    def test_works_with_credentials(self):
        rc, _, out = self.take(200, {"EMS_WEB_AUTH": "u:p"})
        self.assertEqual(rc, 0)
        self.assertTrue((out / "index.json").exists())

    def test_no_auth_override_for_a_server_without_login(self):
        rc, _, _ = self.take(200, {"EMS_WEB_NO_AUTH": "1"})
        self.assertEqual(rc, 0)


class CompareProbeTests(unittest.TestCase):
    def snapshot(self, records) -> Path:
        d = Path(tempfile.mkdtemp())
        (d / "index.json").write_text(json.dumps(records))
        return d

    def compare(self, before, after) -> int:
        with contextlib.redirect_stdout(io.StringIO()):
            return ws.compare(self.snapshot(before), self.snapshot(after))

    def test_auth_off_after_the_switch_fails(self):
        before = [{"mode": "status401", "path": "/c/", "status": 401}]
        self.assertEqual(self.compare(before, before), 0)
        self.assertEqual(self.compare(before, [dict(before[0], status=200)]), 1)

    def test_a_url_listed_twice_keeps_its_auth_probe(self):
        # The same URL is fetched with credentials (exact) and without (status401).
        before = [
            {"mode": "status401", "path": "/c/api", "status": 401},
            {"mode": "exact", "path": "/c/api", "status": 200, "sha256": "x"},
        ]
        after = [dict(before[0], status=200), before[1]]
        self.assertEqual(self.compare(before, before), 0)
        self.assertEqual(self.compare(before, after), 1)

    def test_a_served_source_file_fails(self):
        before = [{"mode": "denied", "path": "/EMS/x.php", "status": 404}]
        self.assertEqual(self.compare(before, before), 0)
        self.assertEqual(self.compare(before, [dict(before[0], status=200)]), 1)

    @mock.patch.object(ws, "URLS", Path(__file__).parent / "web" / "urls.txt")
    def test_the_url_list_parses(self):
        modes = {m for m, _ in ws.read_urls()}
        self.assertLessEqual(modes, {"exact", "shape", "status401", "denied"})
        items = ws.read_urls()
        self.assertEqual(len(items), len(set(items)), "duplicate line")
        paths = [p for _, p in items]
        self.assertTrue(any("action=stats" in p for p in paths))
        self.assertTrue(any("action=ocpp_series" in p for p in paths))


if __name__ == "__main__":
    unittest.main()
