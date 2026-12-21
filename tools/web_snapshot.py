#!/usr/bin/env python3
"""Before/after snapshots of the EMS web pages and their JSON API.

Used to prove that a deployment changed nothing visible (ROADMAP.md: staging
test B8 and cut-over C). It only sends GET requests to the URLs listed in
tools/web_snapshot_urls.txt; that list must never contain a URL that changes
state (no POST, no `burst`, no script `command`).

    # take a snapshot (credentials from the environment, never on the command line)
    export EMS_WEB_AUTH='user:password'
    python3 tools/web_snapshot.py take https://smartcampus.fsa.uliege.be snap/before

    # compare two snapshots; exit 1 if they differ
    python3 tools/web_snapshot.py compare snap/before snap/after

Modes in the URL list:
    exact      the body must be byte-identical (HTML, JS, CSS, static JSON)
    shape      JSON: same keys and value types at every level; values may differ
    status401  requested WITHOUT credentials; must answer 401 (auth still on)

Take the "before" snapshot twice, a few minutes apart, and compare the two: an
`exact` URL that differs between them is volatile; change it to `shape`.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

URLS = Path(__file__).resolve().parent / "web_snapshot_urls.txt"


def read_urls() -> list[tuple[str, str]]:
    items = []
    for line in URLS.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            mode, path = line.split(None, 1)
            if mode not in ("exact", "shape", "status401"):
                raise SystemExit(f"bad mode {mode!r} in {URLS}")
            items.append((mode, path.strip()))
    return items


def fetch(url: str, auth: str | None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"X-Requested-With": "XMLHttpRequest"})
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def shape(value):
    if isinstance(value, dict):
        return {k: shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        # the shape of a list = the set of shapes of its elements
        shapes = {json.dumps(shape(v), sort_keys=True) for v in value}
        return ["list", sorted(shapes)]
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    if value is None:
        return "null"
    return type(value).__name__


def same_shape(a, b) -> bool:
    """Shapes match; `null` matches any type (a value that is sometimes absent),
    and an empty list matches any list (no element to compare)."""
    if a == "null" or b == "null":
        return True
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same_shape(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list) and a[:1] == ["list"] and b[:1] == ["list"]:
        ea = [json.loads(x) for x in a[1]]
        eb = [json.loads(x) for x in b[1]]
        if not ea or not eb:
            return True
        return all(any(same_shape(x, y) for y in eb) for x in ea) \
            and all(any(same_shape(x, y) for x in ea) for y in eb)
    return a == b


def key(path: str) -> str:
    return hashlib.sha256(path.encode()).hexdigest()[:16]


def take(base: str, out: Path) -> int:
    auth = os.environ.get("EMS_WEB_AUTH")
    if not auth:
        print("warning: EMS_WEB_AUTH not set; protected pages will answer 401", file=sys.stderr)
    out.mkdir(parents=True, exist_ok=True)
    index = []
    for mode, path in read_urls():
        status, body = fetch(base.rstrip("/") + path, None if mode == "status401" else auth)
        rec = {"mode": mode, "path": path, "status": status}
        if mode == "exact":
            rec["sha256"] = hashlib.sha256(body).hexdigest()
        elif mode == "shape":
            try:
                rec["shape"] = shape(json.loads(body))
            except ValueError:
                rec["shape"] = "NOT JSON"
        (out / f"{key(path)}.body").write_bytes(body)
        index.append(rec)
        print(f"{status}  {mode:9s} {path}")
    (out / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
    return 0


def compare(a: Path, b: Path) -> int:
    ia = {r["path"]: r for r in json.loads((a / "index.json").read_text())}
    ib = {r["path"]: r for r in json.loads((b / "index.json").read_text())}
    bad = 0
    for path, ra in ia.items():
        rb = ib.get(path)
        if rb is None:
            print(f"MISSING in {b}: {path}")
            bad += 1
            continue
        problems = []
        if ra["status"] != rb["status"]:
            problems.append(f"status {ra['status']} -> {rb['status']}")
        if ra["mode"] == "status401" and rb["status"] != 401:
            problems.append("authentication is OFF")
        if ra["mode"] == "exact" and ra.get("sha256") != rb.get("sha256"):
            problems.append("body differs")
        if ra["mode"] == "shape" and not same_shape(ra.get("shape"), rb.get("shape")):
            problems.append("JSON shape differs")
        if problems:
            bad += 1
            print(f"DIFF {path}: {'; '.join(problems)}  (bodies: {key(path)}.body)")
    print(f"compare: {len(ia)} URLs, {bad} differ")
    return 1 if bad else 0


def main() -> int:
    if len(sys.argv) == 4 and sys.argv[1] == "take":
        return take(sys.argv[2], Path(sys.argv[3]))
    if len(sys.argv) == 4 and sys.argv[1] == "compare":
        return compare(Path(sys.argv[2]), Path(sys.argv[3]))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
