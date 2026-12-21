#!/usr/bin/env python3
"""Import the generic EMS files from the (private) smartcampus repository.

Reads every file from ONE commit of smartcampus (``git show <base>:<path>``),
never from its working tree, so the import is reproducible. Writes the files
into this repository at their new paths, applies the redactions listed in
REDACT (this repository is PUBLIC), and writes ``tools/import_manifest.tsv``.

Usage (from the root of this repository):

    python3 tools/import_from_smartcampus.py --smartcampus ~/svn/smartcampus \
        --base 858a4f43b2bfcef87139d0730b41d2e1ec4ad9bd [--force]

Without --force it refuses to overwrite a file that differs from what it would
write (protects work done after the import). ROADMAP.md § 4 explains when to
run it again (Phase B, step B7: upstream sync).
"""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# (source path in smartcampus, destination path in this repository)
# Whole directories are expanded with `git ls-tree` (see DIRS).
FILES: list[tuple[str, str]] = [
    # --- Python EMS (collector, drivers, strategy runtime) and tooling
    ("EMS/requirements.txt", "requirements.txt"),
    ("EMS/.gitignore", ".gitignore"),
    ("EMS/DEVELOPMENT_PLAN.md", "docs/history/DEVELOPMENT_PLAN.md"),
    ("EMS/scripts/sc.py", "scripts/sc.py"),
    ("EMS/scripts/sma.py", "scripts/sma.py"),
    ("EMS/scripts/ambibox.py", "scripts/ambibox.py"),
    ("EMS/scripts/autel.py", "scripts/autel.py"),
    ("EMS/scripts/README.md", "scripts/README.md"),
    # --- server side (MQTT <-> MySQL bridge, rollups)
    ("EMS/server/bridge.py", "server/bridge.py"),
    ("EMS/server/rollup.py", "server/rollup.py"),
    ("EMS/server/README.md", "server/README.md"),
    ("EMS/server/config.sample.yaml", "server/config.sample.yaml"),
    ("EMS/server/requirements.txt", "server/requirements.txt"),
    ("EMS/server/install_bridge.sh", "server/install_bridge.sh"),
    ("EMS/server/install_mosquitto.sh", "server/install_mosquitto.sh"),
    ("EMS/server/smartcampus-ems-bridge.service", "server/smartcampus-ems-bridge.service"),
    # --- generic edge deployment (Pi); the site wrapper (hosts) stays private
    ("EMS/deploy/install_pi.sh", "deploy/install_pi.sh"),
    ("EMS/deploy/update.sh", "deploy/update.sh"),
    ("EMS/deploy/sync_pi.sh", "deploy/sync_pi.sh"),
    ("EMS/deploy/smartcampus-ems.service", "deploy/smartcampus-ems.service"),
    # --- reference site files, used by the tests and as examples. The real
    #     site files stay in smartcampus (authoritative). See config/README.md.
    ("EMS/config/config.sample.yaml", "config/config.sample.yaml"),
    ("EMS/config/alerts.sample.yaml", "config/alerts.sample.yaml"),
    ("EMS/config/devices.b49.yaml", "config/devices.b49.yaml"),
    ("EMS/config/devices.b52.yaml", "config/devices.b52.yaml"),
    ("EMS/config/override.sample.b49.yaml", "config/override.sample.b49.yaml"),
    ("EMS/config/override.sample.b52.yaml", "config/override.sample.b52.yaml"),
    ("EMS/config/strategy.b49.sample.py", "config/strategy.b49.sample.py"),
    ("EMS/config/strategy.b52.sample.py", "config/strategy.b52.sample.py"),
    ("EMS/config/profiles/household_fr2007_2750kwh.csv.gz",
     "config/profiles/household_fr2007_2750kwh.csv.gz"),
    # --- tests of the core (site-strategy tests stay in smartcampus)
    *[(f"EMS/tests/{t}", f"tests/{t}") for t in (
        "test_ambibox_direct_session.py",
        "test_ambibox_wake_backoff.py",
        "test_autel_discovery.py",
        "test_b49_house_residual.py",
        "test_b52_building_residual.py",
        "test_bridge_dispatch.py",
        "test_command_flow.py",
        "test_mac_endpoint.py",
        "test_modbus_s32_encoding.py",
        "test_override.py",
        "test_overview_live.py",
        "test_realtime.py",
        "test_solaredge_retry.py",
        "test_strategy.py",
        "test_strategy_collector.py",
    )],
    # --- web pages (front-end) and their PHP/MySQL API. Same relative layout
    #     as the smartcampus docroot, so the relative includes keep working.
    ("control/index.html", "web/control/index.html"),
    ("control/overview.html", "web/control/overview.html"),
    ("control/script.html", "web/control/script.html"),
    ("control/api.php", "web/control/api.php"),
    ("control/overview-api.php", "web/control/overview-api.php"),
    ("control/script-api.php", "web/control/script-api.php"),
    ("monitoring/index.html", "web/monitoring/index.html"),
    ("api/monitoring.php", "web/api/monitoring.php"),
    ("includes/ems_devices.php", "web/includes/ems_devices.php"),
    ("includes/ems_stats.php", "web/includes/ems_stats.php"),
    ("bin/ems_stats.php", "web/bin/ems_stats.php"),
    ("assets/js/ems-control.js", "web/assets/js/ems-control.js"),
    ("assets/js/ems-overview.js", "web/assets/js/ems-overview.js"),
    ("assets/js/ems-script.js", "web/assets/js/ems-script.js"),
    ("assets/js/monitoring.js", "web/assets/js/monitoring.js"),
    ("assets/js/chart-theme.js", "web/assets/js/chart-theme.js"),
    ("assets/css/ems-control.css", "web/assets/css/ems-control.css"),
    ("assets/css/ems-overview.css", "web/assets/css/ems-overview.css"),
    ("assets/css/ems-script.css", "web/assets/css/ems-script.css"),
    # --- MySQL schema of the EMS tables. SAME FILE NAMES as in smartcampus,
    #     so the stamps in public_html/.migrations/ still match (ROADMAP § 9).
    *[(f"sql/migrations/{m}", f"sql/mysql/migrations/{m}") for m in (
        "003_ems.sql",
        "004_ems_retention.sql",
        "006_ems_command_schedule.sql",
        "007_ems_indexes.sql",
        "008_ems_rollups.sql",
        "009_ems_latest.sql",
        "014_ems_alerts.sql",
        "016_ems_setpoint.sql",
        "017_ems_command_cancel.sql",
        "020_ems_scripts.sql",
        "032_ems_daily_stats.sql",
    )],
    # --- generic documentation (site and vendor documents stay private)
    ("docs/ems_strategy.md", "docs/ems_strategy.md"),
    ("docs/ems_control.md", "docs/ems_control.md"),
    ("docs/ems_overview.md", "docs/ems_overview.md"),
    ("docs/realtime.md", "docs/realtime.md"),
    ("docs/monitoring_data_strategy.md", "docs/monitoring_data_strategy.md"),
    ("docs/ems_battery_stats.md", "docs/ems_battery_stats.md"),
    ("docs/EEM_MA371_modbus.md", "docs/devices/EEM_MA371_modbus.md"),
]

DIRS: list[tuple[str, str]] = [
    ("EMS/src", "src"),
]

# Redactions: (destination path, regular expression, replacement). The control
# pages actuate hardware; their password must never reach this PUBLIC
# repository, so the patterns match the password without spelling it out.
REDACT: list[tuple[str, str, str]] = [
    (
        "docs/ems_control.md",
        r"- \*\*Access:\*\* HTTP Basic Auth — login `[^`]+`, password `[^`]+` \(same\n"
        r"  convention as the price table; `\*\.md` docs are never web-served, see root\n"
        r"  `\.htaccess`\)\.",
        "- **Access:** HTTP Basic Auth configured by the host site (credentials are\n"
        "  site secrets and are not documented in this repository).",
    ),
    (
        "docs/ems_control.md",
        r"   htpasswd -c (\S+) admin\n"
        r"   # password: \S+ \(same as the price table; documented here because\n"
        r"   # \*\.md files are blocked from the web by the root \.htaccess\)\n"
        r"   # or without apache2-utils:\n"
        r"   #   printf 'admin:%s\\n' \"\$\(openssl passwd -apr1 '[^']+'\)\" > …/ems-control\.htpasswd\n",
        "   htpasswd -c \\1 <user>\n"
        "   # or without apache2-utils:\n"
        "   #   printf '<user>:%s\\\\n' \"$(openssl passwd -apr1 '<password>')\" > …/ems-control.htpasswd\n",
    ),
    (
        "docs/ems_overview.md",
        r"\(`admin` / `[^`]+`, `control/\.htaccess`\)\.",
        "(configured by the host site).",
    ),
]


def git_show(repo: Path, base: str, path: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo), "show", f"{base}:{path}"],
        check=True, capture_output=True,
    ).stdout


def git_ls_tree(repo: Path, base: str, path: str) -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", base, "--", path],
        check=True, capture_output=True, text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--smartcampus", type=Path, required=True)
    ap.add_argument("--base", required=True, help="full commit id of smartcampus to import from")
    ap.add_argument("--force", action="store_true", help="overwrite files that differ")
    args = ap.parse_args()

    pairs = list(FILES)
    for src_dir, dst_dir in DIRS:
        for src in git_ls_tree(args.smartcampus, args.base, src_dir):
            pairs.append((src, dst_dir + src[len(src_dir):]))

    redact: dict[str, list[tuple[str, str]]] = {}
    for dst, pattern, new in REDACT:
        redact.setdefault(dst, []).append((pattern, new))

    rows = ["# dest\tsource\tsource_sha256\tdest_sha256\tstatus"]
    refused = []
    for src, dst in sorted(pairs, key=lambda p: p[1]):
        data = git_show(args.smartcampus, args.base, src)
        out = data
        status = "unchanged"
        for pattern, new in redact.get(dst, []):
            text, n = re.subn(pattern, new, out.decode("utf-8"))
            if n != 1:
                print(f"ERROR: redaction pattern matched {n} times in {src}", file=sys.stderr)
                return 1
            out = text.encode("utf-8")
            status = "redacted"
        target = ROOT / dst
        if target.exists() and target.read_bytes() != out and not args.force:
            refused.append(dst)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(out)
        if src.endswith((".sh", ".py")) and src.startswith(("EMS/deploy/", "EMS/server/", "EMS/scripts/")):
            target.chmod(0o755)
        rows.append(f"{dst}\t{src}\t{sha256(data)}\t{sha256(out)}\t{status}")

    (ROOT / "tools" / "import_manifest.tsv").write_text(
        f"# Imported from smartcampus@{args.base}\n" + "\n".join(rows) + "\n", encoding="utf-8"
    )
    print(f"{len(rows) - 1} files written from smartcampus@{args.base[:7]}")
    if refused:
        print("NOT overwritten (differ; use --force only if that is intended):", *refused, sep="\n  ")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
