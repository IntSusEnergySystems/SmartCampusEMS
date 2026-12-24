#!/usr/bin/env python3
"""Before/after snapshots of the EMS web pages and their JSON API.

Used to prove that a deployment changed nothing visible (ROADMAP.md: staging
test B8 and cut-over C). It only sends GET requests to the URLs listed in the
file given with --urls (kept by the site; tests/web/urls.txt is an example); that list must never contain a URL that changes
state (no POST, no `burst`, no script `command`).

    # take a snapshot (credentials from the environment, never on the command line;
    # without them, or with wrong ones, `take` refuses: exit 2 or 1)
    export EMS_WEB_AUTH='user:password'
    python3 tools/web_snapshot.py --urls <list> take https://<website> snap/before

    # compare two snapshots; exit 1 if they differ
    python3 tools/web_snapshot.py compare snap/before snap/after

    # STRICT: two servers side by side (staging, ROADMAP B8), e.g. the code in
    # production and the candidate, both reading the same database. Every URL
    # is fetched from A and B in parallel (so slow endpoints with live `ts`
    # fields do not drift apart); bodies must be identical (JSON: after masking
    # the clock fields of MASK_KEYS). A difference is fetched again (up to 3
    # rounds) so that a reading inserted between two requests does not count.
    # Paths given after the folder are files changed on purpose: they must differ.
    python3 tools/web_snapshot.py pair http://127.0.0.1:8098 http://127.0.0.1:8099 snap/pair [/changed/file.js …]

Modes in the URL list:
    exact      the body must be byte-identical (HTML, JS, CSS, static JSON)
    shape      JSON: same keys and value types at every level; values may
               differ, and `null` matches any type (a value that comes and
               goes between two snapshots taken minutes apart)
    status401  requested WITHOUT credentials; must answer 401 (auth still on)
    denied     requested WITHOUT credentials; must answer 403 or 404 (never
               served: sources and host files inside the docroot)
In `pair` mode every exact/shape URL is compared strictly, and the status401
and denied probes are skipped (they test Apache, see `compare`).

Take the "before" snapshot twice, a few minutes apart, and compare the two: an
`exact` URL that differs between them is volatile; change it to `shape`.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

URLS = Path("--urls")                   # set by main()
NO_AUTH = ("status401", "denied")       # modes requested without credentials


def read_urls() -> list[tuple[str, str]]:
    items = []
    for line in URLS.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            mode, path = line.split(None, 1)
            if mode not in ("exact", "shape", "status401", "denied"):
                raise SystemExit(f"bad mode {mode!r} in {URLS}")
            items.append((mode, path.strip()))
    return items


def fetch(url: str, auth: str | None, timeout: int = 90) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"X-Requested-With": "XMLHttpRequest"})
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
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


def key(mode: str, path: str) -> str:
    """File name of one probe: the same URL may be listed under two modes
    (fetched with credentials, and without them for status401)."""
    return hashlib.sha256(f"{mode} {path}".encode()).hexdigest()[:16]


def take(base: str, out: Path) -> int:
    auth = os.environ.get("EMS_WEB_AUTH")
    if not auth and not os.environ.get("EMS_WEB_NO_AUTH"):
        # Without credentials every protected page answers 401, in the "before"
        # and the "after" snapshot alike, and `compare` would find nothing.
        print("ERROR: EMS_WEB_AUTH is not set (user:password); no snapshot taken.\n"
              "       (EMS_WEB_NO_AUTH=1 takes one anyway, for a server without login.)",
              file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    index = []
    for mode, path in read_urls():
        status, body = fetch(base.rstrip("/") + path, None if mode in NO_AUTH else auth)
        rec = {"mode": mode, "path": path, "status": status}
        if mode == "exact":
            rec["sha256"] = hashlib.sha256(body).hexdigest()
        elif mode == "shape":
            try:
                rec["shape"] = shape(json.loads(body))
            except ValueError:
                rec["shape"] = "NOT JSON"
        (out / f"{key(mode, path)}.body").write_bytes(body)
        index.append(rec)
        print(f"{status}  {mode:9s} {path}")
    (out / "index.json").write_text(json.dumps(index, indent=1, sort_keys=True), encoding="utf-8")
    refused = [r["path"] for r in index if r["mode"] not in NO_AUTH and r["status"] == 401]
    if refused:
        print(f"ERROR: {len(refused)} page(s) answered 401 with the credentials of "
              f"EMS_WEB_AUTH (wrong user or password?), e.g. {refused[0]}; "
              f"this snapshot is not valid", file=sys.stderr)
        return 1
    return 0


def compare(a: Path, b: Path) -> int:
    ia = {(r["mode"], r["path"]): r for r in json.loads((a / "index.json").read_text())}
    ib = {(r["mode"], r["path"]): r for r in json.loads((b / "index.json").read_text())}
    bad = 0
    for (mode, path), ra in ia.items():
        rb = ib.get((mode, path))
        if rb is None:
            print(f"MISSING in {b}: {mode} {path}")
            bad += 1
            continue
        problems = []
        if ra["status"] != rb["status"]:
            problems.append(f"status {ra['status']} -> {rb['status']}")
        if ra["mode"] == "status401" and rb["status"] != 401:
            problems.append("authentication is OFF")
        if ra["mode"] == "denied" and rb["status"] not in (403, 404):
            problems.append(f"must not be served (status {rb['status']})")
        if ra["mode"] == "exact" and ra.get("sha256") != rb.get("sha256"):
            problems.append("body differs")
        if ra["mode"] == "shape" and not same_shape(ra.get("shape"), rb.get("shape")):
            problems.append("JSON shape differs")
        if problems:
            bad += 1
            print(f"DIFF {mode} {path}: {'; '.join(problems)}  (bodies: {key(mode, path)}.body)")
    print(f"compare: {len(ia)} URLs, {bad} differ")
    return 1 if bad else 0


# Fields that hold the server's clock (overview-api.php: `now`, `ages`): they
# differ between two requests even on identical code.
MASK_KEYS = {"now", "ages"}


def _masked(value):
    if isinstance(value, dict):
        return {k: ("<masked>" if k in MASK_KEYS else _masked(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v) for v in value]
    return value


def canonical(body: bytes) -> bytes:
    """JSON with the clock fields masked, keys in their original order; other bodies unchanged."""
    try:
        data = json.loads(body)
    except ValueError:
        return body
    return json.dumps(_masked(data), ensure_ascii=False, separators=(",", ":")).encode()


def first_difference(a, b, path="$") -> str:
    if type(a) is not type(b):
        return f"{path}: {type(a).__name__} {str(a)[:60]!r} vs {type(b).__name__} {str(b)[:60]!r}"
    if isinstance(a, dict):
        if list(a) != list(b):
            return f"{path}: keys {list(a)} vs {list(b)}"
        for k in a:
            if a[k] != b[k]:
                return first_difference(a[k], b[k], f"{path}.{k}")
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: length {len(a)} vs {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            if x != y:
                return first_difference(x, y, f"{path}[{i}]")
    return f"{path}: {str(a)[:60]!r} vs {str(b)[:60]!r}"


def pair(base_a: str, base_b: str, out: Path, rounds: int = 3, rewritten: tuple[str, ...] = ()) -> int:
    auth = os.environ.get("EMS_WEB_AUTH")
    out.mkdir(parents=True, exist_ok=True)
    bad = 0
    # The auth and `denied` probes test the Apache rules, which `php -S` does
    # not have; `compare` checks them on the real server.
    urls = [(m, p) for m, p in read_urls() if m not in NO_AUTH]
    if set(rewritten) - {p for _, p in urls}:
        raise SystemExit(f"rewritten, but not in {URLS}: {sorted(set(rewritten) - {p for _, p in urls})}")
    with ThreadPoolExecutor(max_workers=2) as pool:
        for mode, path in urls:
            # A file does not change between two requests: no second round.
            static = mode == "exact" and "?" not in path
            for attempt in range(1, 2 if static else rounds + 1):
                fa = pool.submit(fetch, base_a.rstrip("/") + path, auth)
                fb = pool.submit(fetch, base_b.rstrip("/") + path, auth)
                sa, ba = fa.result()
                sb, bb = fb.result()
                if sa == sb and canonical(ba) == canonical(bb):
                    break
                if not static:
                    time.sleep(1)
            else:
                if path in rewritten and sa == sb == 200:
                    print(f"rewritten  {path}")
                    continue
                bad += 1
                (out / f"{key(mode, path)}.a").write_bytes(ba)
                (out / f"{key(mode, path)}.b").write_bytes(bb)
                if sa != sb:
                    why = f"status {sa} vs {sb}"
                else:
                    try:
                        why = first_difference(json.loads(canonical(ba)), json.loads(canonical(bb)))
                    except ValueError:
                        why = f"body differs ({len(ba)} vs {len(bb)} bytes)"
                print(f"DIFF {path}: {why}  (bodies: {out}/{key(mode, path)}.a/.b)")
                continue
            if path in rewritten:
                bad += 1
                print(f"DIFF {path}: listed as rewritten, but it is the same")
                continue
            print(f"same {sa}  {path}" + (f"  (after {attempt} rounds)" if attempt > 1 else ""))
    print(f"pair: {len(urls)} URLs, {bad} differ")
    return 1 if bad else 0


def main() -> int:
    global URLS
    if len(sys.argv) > 2 and sys.argv[1] == "--urls":
        URLS = Path(sys.argv[2])
        del sys.argv[1:3]
    elif sys.argv[1:2] in (["take"], ["pair"]):
        raise SystemExit("which pages? --urls <list> comes first (example: tests/web/urls.txt)")
    if len(sys.argv) == 4 and sys.argv[1] == "take":
        return take(sys.argv[2], Path(sys.argv[3]))
    if len(sys.argv) == 4 and sys.argv[1] == "compare":
        return compare(Path(sys.argv[2]), Path(sys.argv[3]))
    if len(sys.argv) >= 5 and sys.argv[1] == "pair":
        return pair(sys.argv[2], sys.argv[3], Path(sys.argv[4]), rewritten=tuple(sys.argv[5:]))
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
