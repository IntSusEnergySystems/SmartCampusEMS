# Roadmap, phases A to C (finished)

How the EMS left the private smartcampus repository: import (A), release 1.0.0
(B), cut-over of 2026-12-22 (C). Kept for the reasoning and the procedures; the
plan in force is [ROADMAP.md](../../ROADMAP.md), whose section numbers continue
from here ("step B3" or "C0" in a comment means this file). The one-off tools it
names (`import_from_smartcampus.py`, `port_upstream.py`, `check_upstream.sh`,
`sync_pi.sh`) were removed on 2026-12-23; they are in the git history.

## 4. Phase A — import (done 2026-12-20)

What was done:
1. This repository was cloned into `~/svn/SmartCampusEMS` (it held only `LICENSE`).
2. `tools/import_from_smartcampus.py --base 858a4f43…` copied 115 files from
   that exact smartcampus commit (not from a working tree) into the layout of
   § 2.1, redacted the control-page credentials in `docs/ems_control.md` and
   `docs/ems_overview.md`, and wrote `tools/import_manifest.tsv`.
3. Added `README.md`, `CHANGELOG.md`, `config/README.md`, this roadmap and the
   tools: `check_public.py`, `check_upstream.sh` + `UPSTREAM`,
   `web_snapshot.py` + `web_snapshot_urls.txt`, `test.sh`.

Results: `tools/test.sh` passes: 167 Python tests OK, JavaScript syntax OK,
public scan 0 FAIL. After an independent review of this roadmap (same day):
`check_public.py --strict`, a null-tolerant shape comparison in
`web_snapshot.py`, and `.gitignore` no longer hiding `tests/**/test_*.py`. `tools/check_upstream.sh` reports no smartcampus change
after the base. (Committed and pushed in B1.)

The scan knows the control-page password from a private file,
`~/.config/smartcampus-ems/known_secrets.txt` (mode 600), never from this
repository. Because that password equals the server's name, it only counts on
a line that talks about credentials. The owner keeps the password for now
(D3, 2026-12-22).

**Done when:** the owner approves the first commit, made after B1 (the first
push makes everything public).

---

## 5. Phase B — release 1.0.0 "parity"

Goal: a tagged release that smartcampus can switch to in one night with **no
change of behaviour**: same Python code on the Pis, same bridge, same database
(no DDL), same pages and JSON. About 2 to 3 weeks of work. One declared
exception: commit `62a1f74` (a fix of the override and setpoint-hold timers
right after boot, CHANGELOG); it reaches the Pis only when they are deployed
(D5).

### B1 — Public hygiene and first push (done 2026-12-21; pushed)

*Status 2026-12-21:* Completed using recommended decisions: `tools/public_allowlist.txt` created for untouched production/reference files, doc references replaced with § 3 placeholders, `tools/check_public.py` skips its allowlist file, `tools/test.sh` runs `--strict` (0 FAIL, 0 WARN), **D1** option (a) keep private IP/MAC addresses, **D2** attributed UCI household dataset (CC BY 4.0) in `config/profiles/README.md`, `.gitignore` rules verified. **D3:** the owner keeps the control-page password for now (decided 2026-12-22); step 5 is not done. Note: import commit `416ec4a` was already pushed to `origin/main` before B1.

Changes this repository. No production access.

1. Run `python3 tools/check_public.py --warn`. On 2026-12-20 it listed 85 WARN
   lines: SSH logins, private server names, Pi host aliases, home paths. Treat
   them by kind of file:
   - **Files that run in production** (`src/**`, `server/*.py`, `server/*.sh`,
     `server/*.service`, `scripts/*.py`, `deploy/*.sh`, `deploy/*.service`,
     `requirements.txt`, `config/**`, `web/**`): **do not edit them before
     1.0.0.** They must stay byte-identical to what runs today (checked in B6
     and C0), and in two of them the Pi name is a default value
     (`scripts/sc.py`, `deploy/sync_pi.sh`): editing it would change
     behaviour. Add each of their WARN lines to the allowlist instead (R0 step 6
     removes them later).
   - **Documentation** (`*.md`, including `server/README.md` and
     `scripts/README.md`): replace the value by the matching placeholder of § 3
     (`<SERVER>`, `<PI_B52>`…), keeping the sentence readable. If the owner
     accepts a value as public (for example `smartcampus.fsa.uliege.be`, the
     public site), allowlist it instead.
   The allowlist is `tools/public_allowlist.txt` (create it): one entry per
   line, `<path>:<fragment>`; a WARN line is accepted when it is in file
   `<path>` and contains `<fragment>`. Lines starting with `#` are comments.
   Choose fragments long enough to match only the intended line.
2. Run `python3 tools/check_public.py --strict` → exit code 0. From now on, use
   `--strict` everywhere (CI, before every push).
3. **Decision for the owner (D1):** private IP and MAC addresses of the devices.
   They are in the reference registries `config/devices.b49.yaml` and
   `devices.b52.yaml`, the override samples, `sql/mysql/migrations/003_ems.sql`
   (device rows), `web/assets/js/monitoring.js` (two dashboard titles),
   `scripts/`, `docs/` and two drivers. Find them with
   `grep -rnE "10\.0\.0\.[0-9]+|([0-9a-f]{2}:){5}[0-9a-f]{2}" --exclude-dir=.git .`
   - Option a (recommended): publish them. They are private addresses behind
     the site's router, unreachable from outside, and grant no access.
   - Option b: before the first push (git keeps everything once pushed),
     replace them in the files that do **not** run in production (reference
     registries, samples, `docs/`, tests): IPs by `192.0.2.x`, MACs by
     `02:00:00:00:00:xx`; then fix the tests that assert specific values
     (`grep -rn "10\.0\.0\." tests/`) and run `tools/test.sh`. The files that
     run in production (`003_ems.sql`, `monitoring.js`, drivers, scripts) keep
     theirs until R3 moves site data out of the code; so option b hides most
     addresses, not all.
4. **Decision for the owner (D2):** the household profile
   (`config/profiles/household_fr2007_2750kwh.csv.gz`, 550 kB). Ask for its
   source. If it derives from a dataset with an open licence (for example the
   UCI "Individual household electric power consumption" set, CC BY 4.0), add
   `config/profiles/README.md` with the attribution. If unknown, replace it with
   a synthetic profile of the same format and adapt `tests/test_overview_live.py`.
5. **Owner action (D3; decided 2026-12-22: not now, keep the password):** change the password of the
   control pages on the server (it equals the server name and is written in
   smartcampus's history): `htpasswd <HTPASSWD> <user>` as `<WEB_SSH>`. Put the
   new password in `~/.config/smartcampus-ems/known_secrets.txt` on each
   workstation that pushes here.
6. Check the ignore rules: `git check-ignore -v tests/web/test_x.py` must print
   the line `!tests/**/test_*.py` (a negation: not ignored); `snap/`,
   `config/config.yaml` and `data/` must be ignored (`git check-ignore -v snap/x`).
7. Commit everything as one commit: `A+B1: import from smartcampus@858a4f4,
   public hygiene` and, **with the owner's approval**, push to `main`.

Tests: `tools/test.sh` passes; `python3 tools/check_public.py --strict` exits 0;
on GitHub, browse the repository once and spot-check `docs/ems_control.md`
lines 20–30 and 395–405 (the redacted credentials).

Done when: `main` on GitHub holds the import and the strict scan is clean.

### B2 — Packaging, one test command, CI (done 2026-12-21; CI green)

*Status 2026-12-21:* Read-only checks recorded in `docs/deployments.md` (B49 & B52 Pis: Python `3.11.2`; bridge server: Python `3.12.3`). `pyproject.toml` created with `requires-python = ">=3.11"` (D6 keep `smartcampus_ems`, D7 `3.11–3.14`). `.github/workflows/ci.yml` created and **all 8/8 jobs green** on run `50752135452` (`python` 3.11–3.14 incl. T-PKG, `web` incl. `php -l` & T-HOST, `public --strict`, `mysql` 8.0 T-APPLY/T-SQL-1..3, `php-api` T-WEB-1..4). While bringing up CI, fixed a real fresh-boot monotonic-clock bug in `src/smartcampus_ems/override.py` and `src/smartcampus_ems/setpoint_hold.py` (`_last_read` / `_last_refresh` sentinel changed from `0.0` to `None`, commit `62a1f74`) with a regression test. **D8** (branch protection on `main`) remains a GitHub UI action for the owner.

Changes this repository. Read-only commands on the Pis.

1. *Read-only:* record the Python versions and installed packages of the edge
   computers: `ssh <PI_B49> '<PI_DIR>/.venv/bin/python --version; <PI_DIR>/.venv/bin/pip freeze'`
   and the same for `<PI_B52>`; on the server:
   `<BRIDGE_DIR>/.venv/bin/python --version; … pip freeze`. Write the results in
   `docs/deployments.md` (versions only; no host names).
2. Create `pyproject.toml`:
   ```toml
   [build-system]
   requires = ["setuptools>=68"]
   build-backend = "setuptools.build_meta"

   [project]
   name = "smartcampus-ems"
   version = "1.0.0.dev0"
   description = "Energy management system of the Smart Campus V2G project"
   readme = "README.md"
   license = { text = "MIT" }
   requires-python = ">=3.X"        # X = lowest version found in step 1
   dependencies = ["PyYAML>=6,<7", "paho-mqtt>=2.0,<3", "requests>=2.28"]

   [project.optional-dependencies]
   server = ["PyMySQL>=1.1,<2"]

   [tool.setuptools.packages.find]
   where = ["src"]
   ```
   Keep `requirements.txt` (the Pis' `update.sh` reads it).
3. Create `.github/workflows/ci.yml` with four jobs (adapt the Python list to
   step 1; keep 3.14, the house computer's version):
   ```yaml
   name: ci
   on: [push, pull_request]
   jobs:
     python:
       runs-on: ubuntu-24.04
       strategy:
         matrix: { python: ["3.11", "3.12", "3.13", "3.14"] }
       steps:
         - uses: actions/checkout@v4
         - uses: actions/setup-python@v5
           with: { python-version: "${{ matrix.python }}" }
         - run: pip install -r requirements.txt PyMySQL
         - run: PYTHONPATH=src python -m unittest discover -s tests
     web:
       runs-on: ubuntu-24.04
       steps:
         - uses: actions/checkout@v4
         - uses: shivammathur/setup-php@v2
           with: { php-version: "8.3" }
         - uses: actions/setup-node@v4
           with: { node-version: "22" }
         - run: find web -name '*.php' -print0 | xargs -0 -n1 php -l
         - run: for f in web/assets/js/*.js; do node --check "$f"; done
     public:
       runs-on: ubuntu-24.04
       steps:
         - uses: actions/checkout@v4
         - run: python3 tools/check_public.py --strict
     # mysql: added in B3, php-api: added in B5
   ```
4. Check that `pip install .` in a fresh venv works and that
   `python -c "import smartcampus_ems.collector"` runs outside the repository.

Tests: CI green on a branch, then on `main`; `tools/test.sh` locally.

Done when: CI is green and required for merging into `main` (GitHub branch
protection: ask the owner, D8).

### B3 — MySQL: migration runner and schema snapshot (done 2026-12-21; CI mysql job green)

*Status 2026-12-21:* Created `sql/mysql/apply.sh`, `sql/mysql/test_apply.sh` (T-APPLY OK), `sql/mysql/normalize.py`, `tests/test_normalize_schema.py` (OK), and `sql/mysql/ci_schema_check.sh`. Captured read-only production schema of all 12 `ems_*` tables into `sql/mysql/schema.snapshot.sql` (2 triggers preserved: `ems_readings_ai`, `ems_readings_au`) and all 32 stamps into `sql/mysql/production_stamps.txt`. CI `mysql` job (`mysql:8.0`) **green** on run `50752135452` (T-APPLY, T-SQL-1..3 exact match).

Changes this repository. One *read-only* command on the server.

1. Write `sql/mysql/apply.sh`, taking over the logic of smartcampus's
   `EMS/deploy/update_server.sh` (`apply_migrations`), as a generic tool:
   ```
   sql/mysql/apply.sh --dir <migrations dir> --stamps <stamp dir> \
                      --defaults-file <mysql option file> --database <name> [--dry-run]
   ```
   - applies the `*.sql` files of `--dir` in name order (`LC_ALL=C sort`);
     writes one stamp file `<file name>.done` per applied file (for example
     `003_ems.sql.done`: the format the server already uses);
   - prints one line per file, exactly one of: `already applied: <file>`,
     `would apply: <file>` (dry run), or `applying: <file>` then
     `applied: <file>`; nothing else on standard output;
   - exit code 0 when everything went well; with `--dry-run`, exit code **2**
     when at least one file would apply (C0 relies on it); 1 on any error;
   - credentials only through `--defaults-file` (passed to `mysql` as
     `--defaults-extra-file=…`), **never** `-p<password>` on a command line
     (visible in `ps`);
   - stops at the first error, without stamping the failed file;
   - refuses (exit 1, before any `mysql` call) a missing or unreadable
     migrations directory and a **missing stamp directory**: it never creates
     one, so a wrong `--stamps` path cannot make every migration look new
     (callers create it: `update_server.sh` in `bootstrap_stamps`, the CI
     scripts with `mkdir -p`); warns on stderr when the directory holds no
     `*.sql`.
   Test without a database (T-APPLY): `sql/mysql/test_apply.sh` puts a fake
   `mysql` first on `PATH` that records its arguments and standard input, then
   checks the order, the stamps, the output lines, the dry-run exit codes, a
   failure in the middle (no stamp, exit 1), and that no argument starts with `-p`.
2. *Read-only, on `<SERVER>` as `<BRIDGE_USER>`:* produce the schema of the EMS
   tables as they exist in production. Build the option file `$F` as
   `<BRIDGE_USER>` (§ 9, "Credentials"), then:
   ```bash
   mysql --defaults-extra-file="$F" -N -e "SHOW TABLES LIKE 'ems\_%'" smartcampus
   mysqldump --defaults-extra-file="$F" --no-data --skip-comments --skip-dump-date \
     --triggers --no-tablespaces smartcampus <the tables listed above> > ~/ems_schema.sql
   ```
   Copy `~/ems_schema.sql` to the workstation (then delete it on the server)
   and normalise it into `sql/mysql/schema.snapshot.sql` with a small script
   `sql/mysql/normalize.py` (CI uses it too). Rules, in this order:
   1. drop lines starting with `--`, and lines that are a whole
      `/*!NNNNN SET … */;` statement (session settings of the dump's header and
      footer);
   2. unwrap the remaining version comments and **keep their content**:
      `/*!50003 CREATE*/ /*!50017 DEFINER=…*/ /*!50003 TRIGGER … */` becomes
      `CREATE DEFINER=… TRIGGER …`. The triggers must stay in the snapshot (§ 9);
   3. remove `DEFINER=`…`@`…`` clauses and ` AUTO_INCREMENT=<n>` table options;
   4. collapse runs of blank lines, strip trailing spaces.
   Check that `ems_readings_ai` and `ems_readings_au` appear in the result
   (`grep -c "TRIGGER" sql/mysql/schema.snapshot.sql` → 2). Unit-test
   `normalize.py` on a small sample dump (`tests/test_normalize_schema.py`).
   Then, as `<WEB_SSH>`: `ls <WEBROOT>/.migrations | sed 's/\.done$//'`; write
   the result (32 lines today, e.g. `003_ems.sql`) into
   `sql/mysql/production_stamps.txt`.
3. Write `sql/mysql/ci_schema_check.sh` (run by a new CI job `mysql` with the
   service container `mysql:8.0`, database `smartcampus`):
   1. apply every migration of `sql/mysql/migrations/` to the empty database
      with `apply.sh`;
   2. dump the schema the same way, normalise, `diff` with
      `schema.snapshot.sql` → must be empty;
   3. run `apply.sh` again → must print only `already applied`;
   4. with an empty stamp directory filled with one `<name>.done` file per
      line of `production_stamps.txt`, `apply.sh --dry-run` on
      `sql/mysql/migrations/` → only `already applied:` lines, exit code 0.

If step 3.2 shows a difference, **do not "fix" production**: the migrations do
not reproduce the live schema (a manual change in the past). Record the
difference in `sql/mysql/README.md` and ask the owner (it matters only for new
installations; the cut-over applies no schema).

Tests: T-SQL-1 to T-SQL-3 (§ 10).

Done when: the `mysql` CI job is green.

### B4 — PHP host adapter (done 2026-12-21; CI web & T-HOST green)

*Status 2026-12-21:* Created `web/includes/host.php`, guarded `web/includes/db.php`, decoupled `ems_devices.php`, `ems_stats.php`, `overview-api.php`, and `api/monitoring.php` via `ems_host()` and `ems_hook()`. Added `examples/host/ems_host.minimal.php`, `examples/host/ems_host.smartcampus.php`, `docs/hosting.md`, and `tests/web/check_host_deps.sh`. CI `web` job (`php -l`, `node --check`, `T-HOST`) **green** on run `50752135452`.

Changes this repository. Goal: the files in `web/` no longer `require` any
smartcampus file; everything site-specific comes from a host adapter.

1. Create `web/includes/host.php`:
   ```php
   <?php
   /** The host adapter: everything the EMS pages need from the site that serves them. */
   function ems_host(): array
   {
       static $host = null;
       if ($host !== null) return $host;
       $file = $_SERVER['EMS_HOST_CONFIG'] ?? getenv('EMS_HOST_CONFIG') ?: '';
       if ($file === '') $file = dirname(__DIR__, 3) . '/ems_host.php';   // <site>/EMS/ems_host.php
       if (!is_file($file)) {
           error_log("EMS: host adapter not found: {$file}");
           http_response_code(500);
           exit('EMS host adapter not configured');
       }
       $host = require $file;
       if (!is_array($host)) { http_response_code(500); exit('EMS host adapter invalid'); }
       return $host;
   }

   /** Call an optional host hook; null when the host does not provide it. */
   function ems_hook(string $name, ...$args)
   {
       $fn = ems_host()['hooks'][$name] ?? null;
       return is_callable($fn) ? $fn(...$args) : null;
   }
   ```
   `dirname(__DIR__, 3)`: `…/EMS/core/web/includes` → `…/EMS`.
2. Create `web/includes/db.php`. It must **start** with these two lines:
   ```php
   require_once __DIR__ . '/host.php';
   ems_host();   // load the host adapter BEFORE declaring anything below
   ```
   then declare `sc_config()`, `sc_realtime()`, `sc_db()`, `sc_json()`, each
   inside its own `if (!function_exists('…')) { … }` guard, built from
   `ems_host()['db']` (`host`, `name`, `user`, `pass`, `charset`) and
   `ems_host()['realtime']`, with the same bodies as smartcampus's
   `includes/db.php`.
   Why this order: smartcampus's `includes/db.php` declares the same four
   functions **without** guards, and the Smart Campus adapter loads it. If the
   core `db.php` declared its functions first, loading the adapter afterwards
   would stop PHP with "Cannot redeclare sc_config()". Loading the adapter first
   means the smartcampus functions already exist and the guarded ones are
   skipped. With a host that has no `db.php` of its own (the minimal adapter,
   the house), the guarded ones are used.
   Every PHP file of `web/` reaches `host.php` through `db.php`
   (`ems_devices.php`, `ems_stats.php` and `api/monitoring.php` require it), so
   `ems_host()` and `ems_hook()` exist everywhere. Keep the `sc_` names for
   1.0.0 (renaming to `ems_` touches ~50 call sites: a later cleanup). B5 tests
   this with an adapter that behaves like smartcampus's (T-WEB-4).
3. Replace every dependency on smartcampus in `web/`. At the import, these were
   (T-HOST, step 7, finds any that remain):

   | File (import line) | Today | Becomes |
   |---|---|---|
   | `includes/ems_devices.php` (26) | `require_once __DIR__ . '/db.php'` | unchanged (`db.php` now loads `host.php`) |
   | `includes/ems_devices.php` (324) | `__DIR__ . '/../EMS/config/devices.' . site . '.yaml'` | `ems_host()['site_config_dir'] . '/devices.' . site . '.yaml'` |
   | `control/overview-api.php` (45) | `require_once …/includes/charge_live.php` | removed |
   | `control/overview-api.php` (207–~300) | `ov_ocpp_b52()`, `ov_ocpp_read()` (SteVe, Autel fleet) | moved to the smartcampus adapter (`ems_host_ocpp.php`, B8); here: nothing |
   | `control/overview-api.php` (375–377) | `if ($site === 'b52') { $out['ocpp'] = ov_ocpp_b52($pdo, $now); }` | `foreach ((array) ems_hook('overview_extra', $site, $pdo, $now) as $k => $v) { $out[$k] = $v; }` — the hook returns an array of extra keys: `['ocpp' => ov_ocpp_b52(…)]` for b52, `[]` otherwise. Today `ocpp` is `null` when SteVe fails: the key must stay, with `null` |
   | `control/overview-api.php` (197, 350–351, 417–419) | `sc_billing_config()['cost']`, `sc_uliege_cost_ct()`, `sc_dayahead_slots()` | `ems_hook('price_cost_config')`, `ems_hook('price_buy_ct', $eurMwh, $cost)`, `ems_hook('price_dayahead_slots', $cost, $now)`; when the host has no price hooks, `price` is `null` in the response |
   | `includes/ems_stats.php` (42, 81–82) | `require_once __DIR__ . '/billing.php'`, `sc_billing_config()`, `sc_uliege_cost_ct()` | `require_once __DIR__ . '/db.php'`; the two hooks above; `ems_stats_buy_ct()` returns `?float`: `null` without price hooks, and the cost figures of the statistics are then `null` |
   | `api/monitoring.php` (457–500: the whole `if ($action === 'ocpp_latest' \|\| $action === 'ocpp_series') { … }` block, both actions and its `try`/`catch`) | OCPP data from SteVe through `ocpp_monitoring.php` | `ems_hook('monitoring_action', $action, $pdo, $site);` — the hook sends the response itself (`sc_json()`/`ems_fail()`) when it knows the action and returns `null` otherwise; the existing `ems_fail('unknown_action')` that follows stays. Pass every other variable the block uses that is set before line 457 (check each `$name` in the block) |

   Keep the JSON keys and values exactly as before (parity): with the Smart
   Campus adapter, every response must be byte-identical to today's.
4. Create `examples/host/ems_host.minimal.php`: database from environment
   variables, `site_config_dir` from `EMS_SITE_CONFIG_DIR`, `realtime` false, no
   hooks. Used by the CI tests (B5) and by any new host.
5. Create `examples/host/ems_host.smartcampus.php`, the template of the
   smartcampus adapter (copied into smartcampus in B8):
   ```php
   <?php
   /** Smart Campus host adapter for the EMS pages (SmartCampusEMS web/includes/host.php). */
   $root = dirname(__DIR__);                                   // smartcampus checkout
   require_once $root . '/includes/db.php';                    // sc_db(), sc_json(), sc_config(), sc_realtime()
   require_once $root . '/includes/billing.php';               // sc_billing_config(), sc_uliege_cost_ct(), sc_dayahead_slots()
   require_once $root . '/includes/charge_live.php';
   require_once $root . '/includes/ocpp_monitoring.php';       // sc_ocpp_latest_payload(), sc_ocpp_series_payload()
   require_once $root . '/includes/ocpp_presence.php';         // sc_ocpp_steve_db(), sc_ocpp_presence_now()
   require_once __DIR__ . '/ems_host_ocpp.php';                // ov_ocpp_b52(), ov_ocpp_read(), moved from overview-api.php

   return [
       'site_config_dir' => __DIR__ . '/config',
       'db'       => sc_config()['db'],
       'realtime' => sc_realtime(),
       'hooks' => [
           'price_cost_config'    => fn() => sc_billing_config()['cost'],
           'price_buy_ct'         => fn(float $eurMwh, array $cost) => sc_uliege_cost_ct($eurMwh, $cost),
           'price_dayahead_slots' => fn(array $cost, int $now) => sc_dayahead_slots($cost, $now),
           'overview_extra'       => fn(string $site, PDO $pdo, int $now) => $site === 'b52' ? ['ocpp' => ov_ocpp_b52($pdo, $now)] : [],
           'monitoring_action'    => function (string $action, PDO $pdo, string $site) {
               if ($action !== 'ocpp_latest' && $action !== 'ocpp_series') return null;
               // body of the block moved from api/monitoring.php (import lines 457–500), unchanged;
               // it ends every path with sc_json() or ems_fail(), which send the response
           },
       ],
   ];
   ```
6. Host page contract, written into `docs/hosting.md`: the host serves
   `/assets/css/style.css` and `/assets/js/site.js` (its look and its header and
   footer; may be empty files), the EMS files at the URLs of § 2.2, and protects
   `/control*` with its login. The logos in `control/overview.html` are the
   Smart Campus funders': leave them for 1.0.0 (parity); R3 moves them into the
   site configuration.

7. Write `tests/web/check_host_deps.sh` (T-HOST) and run it in the CI `web` job:
   ```bash
   #!/usr/bin/env bash
   set -euo pipefail
   cd "$(dirname "$0")/../.."
   # 1. every require/include of web/ targets one of these files, inside web/
   got=$(grep -rhoE "(require|include)(_once)?[ (]+(__DIR__|dirname\(__DIR__\))[^;]*" web --include='*.php' \
         | grep -oE "'[^']+'" | LC_ALL=C sort -u | tr '\n' ' ')
   want="'/../includes/db.php' '/../includes/ems_devices.php' '/../includes/ems_stats.php' '/db.php' '/host.php' '/includes/ems_stats.php' "
   [ "$got" = "$want" ] || { echo "T-HOST: unexpected require targets: $got"; exit 1; }
   # 2. no call to a smartcampus function; php -w strips comments first
   for f in $(find web -name '*.php'); do
     if php -w "$f" | grep -qE "\b(sc_billing_config|sc_uliege_cost_ct|sc_dayahead_slots|sc_ocpp_[a-z_]+|ov_ocpp_[a-z0-9_]+)\s*\("; then
       echo "T-HOST: smartcampus function called in $f"; exit 1
     fi
   done
   echo "T-HOST OK"
   ```
   The JavaScript is not checked: its texts stay byte-identical until R3.

Tests: `php -l` (CI `web` job); T-HOST; B5's contract tests; the staging
comparison in B8.

Done when: CI green, T-HOST OK.

### B5 — PHP API contract tests (done 2026-12-21; revised 2026-12-22: T-WEB-5/6 green on CI run 50995871377, parity 38 URLs, 0 differ)

*Status 2026-12-21:* Created `tests/web/fixtures.sql`, `ems_host.test.php`, `ems_host.nohooks.php`, `sc_like_db.php`, `ems_host.sc_like.php`, `router.php`, `run.sh`, and `test_api.py` (T-WEB-1..4). CI `php-api` job (`mysql:8.0`, PHP 8.3 `pdo_mysql`, Python 3.12) **green** on run `50752135452`.

*Revised 2026-12-22 (review):* the goldens were never written, so T-WEB-1
only checked "status 200 and a JSON object". Goldens are **dropped**: the
fixtures are relative to the current time, so a golden would change with the
hour. Instead:
- T-WEB-1 and T-WEB-4 also fail on `"ok": false` and on `"available": false`
  with reason `no_db` (an exception: PHP error, bad SQL) or `unknown_action`;
- **T-WEB-5** (8083): this checkout in the **production layout**, built by
  `tests/web/make_docroots.sh`: the core as a real directory in `EMS/core`,
  the 16 symlinks of smartcampus, `examples/host/ems_host.smartcampus.php` as
  `EMS/ems_host.php` found by its default path (no `EMS_HOST_CONFIG`), and
  stubs of the smartcampus files it loads (`tests/web/sc_stub/`, `db.php`
  without guards). Every GET works, the price and OCPP hooks are wired, and
  the static files come through the symlinks;
- **T-WEB-6** (8084 vs 8083): the import's web code (`416ec4a`, byte-identical
  to production at the base commit) in smartcampus's old layout, on the same
  stubs, against T-WEB-5's tree: `tools/web_snapshot.py pair` compares every
  GET of the URL list strictly (bodies identical after masking the clock
  fields `now` and `ages`; up to 3 rounds against readings that land between
  two requests). The bodies that differ are kept as a CI artifact (`ems-pair`).
  `EMS_PARITY_REF` names another reference commit if a web change is ever
  ported from upstream before the cut-over (none since the import).
T-WEB-5 and T-WEB-6 run in `tests/web/run.sh` and need a full clone
(`fetch-depth: 0` in CI).

Changes this repository. Goal: freeze the JSON behaviour of the four endpoints,
so that later refactorings and the future Python backend (Phase E) can be
checked against it.

1. `tests/web/fixtures.sql`, loaded after the migrations (B3). Rules:
   - The migrations already insert some device and channel rows (for example
     `003_ems.sql` lines 53–55): write every device and channel row with
     `INSERT IGNORE`, so that the fixtures never collide with them.
   - Every time is relative to the moment the fixtures are loaded
     (`UTC_TIMESTAMP() - INTERVAL 30 MINUTE`, `UTC_DATE() - INTERVAL 1 DAY`),
     never a fixed date: the tests check content, not fixed values, and
     T-WEB-6 compares two servers back to back, so results do not depend on
     the day or hour the test runs.
   - Content, for **both** reference sites (the URL list covers both):
     - b49: the devices and channels of `config/devices.b49.yaml`; 2 hours of
       readings every 60 s for three channels that exist in the YAML and in
       `ems_channels` (for example `sma_b49` power, `sigen_b49` state of
       charge, `ambibox_b49` `ac_power`);
     - b52: the devices of `config/devices.b52.yaml`; readings for
       `sigen_b52_stack` (the only device `?action=stats` accepts:
       `web/includes/ems_stats.php` lines 46–52) and two `ems_daily_stats` rows
       for it (`day` = `UTC_DATE() - INTERVAL 1 DAY` and `- INTERVAL 2 DAY`);
     - rollup rows in `ems_readings_15m` and `ems_readings_1h` for the same
       channels;
     - `ems_commands`: one b49 row in each status (`pending`, `sent`, `done`,
       `failed`, `cancelled`);
     - one `ems_setpoint` row, two `ems_scripts` versions, one `ems_alerts` row;
     - the rows that `ems_strategy_status()` reads (see its code in
       `web/includes/ems_devices.php`), for b49 only: `pilot` is then accepted
       on b49 and refused (409) on b52.
2. Three test adapters in `tests/web/`:
   - `ems_host.test.php`: the CI database (from environment variables),
     `site_config_dir` = this repository's `config/`, `realtime` false, fixed
     price hooks (a constant cost array and a fixed list of 96 day-ahead slots,
     written in the file), and `overview_extra` returning `['ocpp' => null]`
     for b52 and `[]` otherwise;
   - `ems_host.nohooks.php`: same database and configuration, no `hooks` key;
   - `ems_host.sc_like.php`: first `require_once __DIR__ . '/sc_like_db.php'`, a
     file that declares `sc_config()`, `sc_realtime()`, `sc_db()`, `sc_json()`
     **without** guards (like smartcampus's `includes/db.php`), then returns the
     same array as `ems_host.test.php`.
3. `tests/web/router.php`, the router of PHP's built-in server: maps
   `/controlb49/…` and `/controlb52/…` to the files of `web/control/` without
   changing `$_SERVER['REQUEST_URI']` (the pages and the API take the site from
   it, or from `?site=`: read how `ems_devices.php` decides), and serves every
   other path from `web/`.
   `tests/web/run.sh`: applies the migrations and the fixtures, then starts
   three servers, one per adapter:
   `EMS_HOST_CONFIG=tests/web/<adapter> php -S 127.0.0.1:<port> -t web tests/web/router.php`
   on 8080 (test), 8081 (nohooks) and 8082 (sc_like); waits until each answers;
   runs `python3 tests/web/test_api.py`; stops the servers, also on failure
   (`trap`).
4. `tests/web/test_api.py` (Python `unittest` and `urllib` only). No goldens
   (see the revision note above).
   - **T-WEB-1 (8080):** every GET of `tools/web_snapshot_urls.txt` whose path
     starts with `/controlb49/`, `/controlb52/` or `/api/monitoring.php`
     (except the `ocpp_*` actions, which need the host hook) → status 200, a
     JSON object, no `"ok": false`, no `"available": false` for reason `no_db`
     or `unknown_action`.
   - **T-WEB-2 (8080):** POST requests to `/controlb49/api.php?action=…` with
     header `X-Requested-With: XMLHttpRequest` and a JSON body. After each,
     read the newest `ems_commands` row (`site`, `device`, `command`, `params`,
     `status`, `execute_at`) and compare with the expectation:
     - `set` with a mode and value valid in `config/devices.b49.yaml` → 200 and
       a `pending` row with that command and params;
     - `set` with an unknown mode → 400; a value outside the control's bounds
       → 400; no `X-Requested-With` header → 403; a body that is not JSON → 400;
     - `clear` → 200 and a `pending` row with command `none`;
     - `cancel` of the fixture's `pending` row → 200; that row is now `cancelled`;
     - `pilot` with `{"device": …, "pilot": "auto"}` → 200 and a `pending` row
       with command `pilot`, params containing `"pilot": "auto"`; the same on
       `/controlb52/api.php` → 409; `"pilot": "x"` → 400;
     - `/controlb49/script-api.php?action=save` → 200 and one more
       `ems_scripts` row;
     - `/controlb49/overview-api.php?action=burst` with `{"on": true}` → 200
       and a `pending` row for the pseudo-device `_ems`, command `burst`,
       params with `"full": true`.
   - **T-WEB-3 (8081, no hooks):** `/controlb52/overview-api.php?action=state`
     → 200, `price` is `null`, no `ocpp` key; `/api/monitoring.php?action=stats&…`
     (same parameters as in the URL list) → 200 with the cost figures `null`;
     `/api/monitoring.php?action=ocpp_latest` → `{"available": false, "reason": "unknown_action"}`.
   - **T-WEB-4 (8082, smartcampus-like host):** the T-WEB-1 GETs answer 200, pass
     the T-WEB-1 checks, and no response contains "Cannot redeclare".
   - **T-WEB-5 (8083)** and **T-WEB-6 (8084 vs 8083):** see the revision note.
5. Add a CI job `php-api` (service `mysql:8.0`, PHP 8.3 with `pdo_mysql`,
   Python 3.12) running `tests/web/run.sh`.

Tests: T-WEB-1 to T-WEB-6 (§ 10).

Done when: the `php-api` job is green.

### B6 — Deployment tooling (Pis and bridge) (done 2026-12-21; fixed 2026-12-22, on `main`; Pi reconciliation B6a next)

*Status 2026-12-21:* Created `deploy/assemble.sh` (excludes `*.egg-info/`), `deploy/push_pi.sh`, `deploy/push_server.sh`, `deploy/check_dry_run.py`, `tests/test_check_dry_run.py`, and `tests/test_assemble.py` (3/3 OK). Read-only `push_server.sh --check` reported **`identical`**. Read-only Pi dry runs against base commit `858a4f4` detected **content drift** vs the base commit (reported to the owner outside this repo, counts only: B49: 3 `src/`, 1 `scripts/`, 2 new `config/` files; B52: 4 `src/` + 1 `.bak` file, 1 `scripts/`, 2 modified + 2 new `config/` files; plus timestamp/permission-only flags and non-empty excluded dirs). Per B6 step 5, **stop before deploying to Pis** until the owner reconciles the drift.

*Revised 2026-12-22 (review):* the drift is the Pis running **older committed
versions**, not local edits: every differing file equals an earlier commit of
smartcampus, and four fixes were never deployed (Ambibox wake-ups `7dc1dfb`,
Sigen DC session start `703cdda`, ARP watchdog `9fb5890`, and on B52 the SMA
negative set-point fix `24aee10`); likely cause: `deploy.sh --pi-only` deploys
B49 only. Reconcile in **B6a** below. Also fixed: `check_dry_run.py` could not
pass on a real push (it parsed the receive-side format `>f…`; rsync prints
`<f…` on a push) and passed an empty file (an rsync that failed before
printing anything); `push_pi.sh` deployed without checking anything; and
`update.sh` copied a file that does not exist (`config/override.sample.yaml`)
when `data/override.yaml` was absent, which stopped it before the restart (the
collector creates `override.yaml` itself from `override.sample.<site>.yaml`). Steps 2, 4 and 5 below describe the
fixed behaviour.

Changes this repository. *Read-only* dry runs against production.

1. `deploy/assemble.sh <core dir> <site EMS dir> <out dir>` builds, in
   `<out dir>/EMS/`, **exactly the tree the Pis have today**:
   `src/`, `scripts/`, `deploy/`, `requirements.txt` from the core;
   `config/*` from `<site EMS dir>/config/` (all site files, strategies
   included). It refuses to run if `<out dir>` exists and is not empty.
2. `deploy/push_pi.sh <out dir> <ssh host> <pi dir> [--dry-run]`: `rsync -az
   --delete --checksum` from `<out dir>/EMS/` to `<ssh host>:<pi dir>/EMS/` with
   the same exclusions as today's `sync_pi.sh` (`config/config.yaml`,
   `config/*.local.yaml`, `data/`, `.requirements.sha256`, `__pycache__/`,
   `*.pyc`), then runs `<pi dir>/EMS/deploy/update.sh` on the Pi (pip if
   `requirements.txt` changed, restart of `smartcampus-ems`). With `--dry-run`:
   `rsync --dry-run --itemize-changes` only, no `update.sh`; the output ends
   with the line `# push_pi: dry-run complete`, printed only when rsync
   succeeded. Without `--dry-run` it first makes that dry run itself and checks
   it with `check_dry_run.py --mode deploy`; a refusal stops it before anything
   is copied.
3. `deploy/push_server.sh <ssh host> <bridge dir> [--check]`: compares the md5 of
   `server/bridge.py` and `server/rollup.py` with the copies in `<bridge dir>`.
   `--check` prints `identical` or the differences and stops. Without it, copies
   the changed files with a timestamped backup (`bridge.py.bak-YYYYMMDD-HHMM`)
   and prints the root command to restart the bridge (the bridge restart needs
   root; never restart it from the script).
4. `deploy/check_dry_run.py <file> [--mode parity|deploy] [--expect PATH]...`
   reads the output of `push_pi.sh --dry-run` (push format: `<fcsT…… path`,
   `cd+++++++++ dir/`, `*deleting path`) and exits 1 on any line it does not
   allow, on a missing file, and when the line `# push_pi: dry-run complete`
   is missing or not last (the dry run did not finish). Always allowed:
   directory lines, attribute-only lines (`.f..t……`), and
   `cannot delete non-empty directory:` notes. Never allowed: deleting
   anything under `src/` or `config/`, `scripts/*.py` or `requirements.txt`
   (§ 3: the Pis hold files they never run; those may go).
   - `parity` (default; B6 step 5, C0 step 9): a new or changed file is
     allowed only if it is one of the new deploy scripts
     (`deploy/assemble.sh`, `push_pi.sh`, `push_server.sh`,
     `check_dry_run.py`), a `.md` file, or named with `--expect` (repeatable:
     each intended change, by its path in the tree).
   - `deploy` (used by `push_pi.sh` itself): every content change is allowed;
     only the protected deletions are refused.
   Unit test `tests/test_check_dry_run.py` with real push-format samples.
5. *Read-only test, from the workstation:*
   ```bash
   git -C <SC> worktree add <tmp>/sc-base 858a4f43b2bfcef87139d0730b41d2e1ec4ad9bd
   deploy/assemble.sh . <tmp>/sc-base/EMS <tmp>/tree
   E="--expect src/smartcampus_ems/override.py --expect src/smartcampus_ems/setpoint_hold.py --expect deploy/update.sh"
   deploy/push_pi.sh <tmp>/tree <PI_B49> <PI_DIR> --dry-run > <tmp>/b49.txt
   python3 deploy/check_dry_run.py <tmp>/b49.txt $E   # → exit 0
   deploy/push_pi.sh <tmp>/tree <PI_B52> <PI_DIR> --dry-run > <tmp>/b52.txt
   python3 deploy/check_dry_run.py <tmp>/b52.txt $E   # → exit 0
   deploy/push_server.sh <SERVER> <BRIDGE_DIR> --check   # → identical
   git -C <SC> worktree remove <tmp>/sc-base
   ```
   After B6a, use the commit the Pis were reconciled to instead of `858a4f4`.
   The three `--expect` paths are the only runtime files the core changes on
   the Pis (`62a1f74`, and `update.sh` above); re-derive the list if the core
   changes again (`diff -rq` of the two assembled trees). The worktree gives
   the site files as committed, without local changes. If a file under `src/`
   or `config/` differs, the Pi does not run that commit: stop and report the
   list to the owner. Keep the two outputs outside the
   repository (they list device files); the B6 commit message gives counts only.

Tests: T-DEP-1 (CI: assemble with `config/` as a fake site and compare the file
list with an expected list), T-DEP-2 (`check_dry_run.py` unit test in CI, and
the dry runs above), T-DEP-3 (`push_server.sh --check`).

Done when: both dry runs show no change to runtime files.

### B6a — Reconcile the Pis (N1–N2 done 2026-12-22; 1-day watch & N3 review next; ⛔ production)

*Status 2026-12-22:* **deployed and parity-verified** on reconciliation commit
`<R> = 33fe76c` (SSH multiplexing enabled by owner authorization). Both Pis
backed up (`ems-before-b6a-2026-12-22.tgz`, excluded `EMS/data`) and deployed
with the old tooling from a temporary worktree:
- **B49:** dry run 13 additions/updates, 0 deletions; deployed and restarted
  cleanly (`active`, 0 `ERROR`/`Traceback` after restart vs 0 baseline, fresh
  readings 5 s old, operator files SHA-256 identical). Precondition note:
  `ev_connected=1` at 0 W (idle, 0 open sessions), owner approved proceeding.
- **B52:** dry run 20 additions/updates + 2 pre-approved `*.bak-20261215`
  deletions; deployed and restarted cleanly (`active`, 0 `ERROR`/`Traceback`
  after restart vs 0 baseline, fresh readings 30 s old, operator files SHA-256
  identical).
- **N2 parity dry runs** (new tooling vs `<R> = 33fe76c`, `--expect` on
  `override.py`, `setpoint_hold.py`, `update.sh`): both exited 0
  (`check_dry_run: OK`; 8 uploads each, B49: 49 non-runtime deletions, B52: 48
  non-runtime deletions, 0 protected deletions).
- Full logs kept privately outside both repos (`~/ems-logs/2026-12-22-b6a-*.txt`).
- **Remaining:** one-day watch on both Pis (step 5) and owner review (N3).

**Why.** Both Pis run older committed code than smartcampus `main` (§ 3,
"Pi drift"). As long as they do, the parity dry run of B6 step 5 cannot pass,
and deploying at C0 would bring four behaviour changes at once. So deploy them
first, from smartcampus `main`, with the **old** tooling (`deploy.sh` and
`sync_pi.sh` as they are on `main`), in a window of their own.

**Decision recorded 2026-12-22:** B52 holds a file named `*.bak-20261215`.
The owner says it does not matter: the sync deletes it, which is fine.

Placeholders: § 3; values in `<SC>/EMS/deploy/HOSTS.md`. The old `deploy.sh`
knows the Pi aliases itself: `--pi-only` deploys `<PI_B49>`, `--b52-pi-only`
deploys `<PI_B52>`. Keep every output in the private log (rule 11), never in
a commit.

1. **Worktree** (*workstation*). Never switch `<SC>` itself; see "Local
   checkouts" at the top.
   - First check that every EMS commit of smartcampus `main` is already ported
     here: `tools/check_upstream.sh <SC>` (run in `<EMS>`) → `up to date`.
     Otherwise do B7 first.
   - Then create the worktree and note its commit: that is `<R>`, the
     reconciliation commit. Write it in the log and in this section's status
     line.
   ```bash
   mkdir -p ~/ems-logs                       # private log folder (rule 11)
   git -C <SC> fetch origin
   git -C <SC> worktree add <tmp>/sc-main origin/main
   git -C <tmp>/sc-main log --oneline -1
   ```
2. **Quiet window.**
   - *Read-only, on the server as `<BRIDGE_USER>`, in one `ssh … 'bash -s'`
     call with `$F` built as in § 9 "Credentials" (rule 12):* run the first
     three queries of C0 step 0:
     - no command waiting;
     - no EV charging;
     - telemetry flowing for both sites.
   - *From the workstation, read-only:* record each Pi's error baseline,
     `ssh <host> 'journalctl -u smartcampus-ems --since "-1h" --no-pager | grep -cE "ERROR|Traceback"'`,
     in the log.
   - *From the workstation, ⛔ (it writes a file on each Pi; covered by that
     day's "go"):* record each Pi's operator files, and back up its code on
     the Pi itself. The backup is outside `EMS/`, so the sync does not touch
     it:
   ```bash
   ssh <PI_B49> 'cat <PI_DIR>/EMS/data/override.yaml <PI_DIR>/EMS/data/pilot.yaml'
   ssh <PI_B49> 'tar czf <PI_DIR>/ems-before-b6a-<date>.tgz --exclude=EMS/data -C <PI_DIR> EMS && ls -l <PI_DIR>/ems-before-b6a-<date>.tgz'
   ```
   Do the same for `<PI_B52>`. A missing `override.yaml` or `pilot.yaml` is
   fine: write "absent" in the log.

   If a check fails (charging, a pending command, no telemetry), stop: choose
   another window.
3. **Dry runs** (*read-only*, workstation). `sync_pi.sh` has no dry run; this
   is its own rsync with `-n`, plus `--checksum` so that only content changes
   are listed. For B49:
   ```bash
   cd <tmp>/sc-main
   rsync -n -az --checksum --itemize-changes --delete \
     --exclude='config/config.yaml' --exclude='config/*.local.yaml' --exclude='data/' \
     --exclude='.requirements.sha256' --exclude='__pycache__/' --exclude='*.pyc' \
     EMS/ <PI_B49>:<PI_DIR>/EMS/ > ~/ems-logs/<date>-b6a-b49-dry.txt; echo "rsync exit $?"
   ```
   Then the same with `<PI_B52>`, written to `…-b52-dry.txt`.

   Expected:
   - `rsync exit 0`;
   - changed or new files (`<f…` lines) under `src/`, `scripts/`, `config/`,
     `deploy/`, `tests/`, `server/` and documents;
   - **no `*deleting` line under `src/` or `config/`**, except the
     `*.bak-20261215` file on B52.

   Anything else: stop and report (🔍).
4. **Deploy B49, then check it** (*⛔ production*):
   ```bash
   cd <tmp>/sc-main && bash EMS/deploy/deploy.sh --pi-only
   ```
   It rsyncs `EMS/`, then runs `EMS/deploy/update.sh` on the Pi: pip install
   if `requirements.txt` changed, then a restart of `smartcampus-ems`
   (~10 s). Then check, within 5 minutes:
   - `ssh <PI_B49> 'systemctl is-active smartcampus-ems; journalctl -u smartcampus-ems --since "-10min" --no-pager'`
     → `active`. Count the `ERROR` and `Traceback` lines after the restart:
     no more per 10 minutes than the baseline of step 2, and no new kind of
     error;
   - on the server:
     `SELECT site, MAX(ts), UTC_TIMESTAMP() FROM ems_readings WHERE ts > UTC_TIMESTAMP() - INTERVAL 10 MINUTE GROUP BY site;` → the site's `MAX(ts)` is less than 2 minutes before `UTC_TIMESTAMP()` on the same row (both UTC);
   - `override.yaml` and `pilot.yaml` → identical to step 2.

   If the old `update.sh` stopped before the restart (it does when
   `data/override.yaml` is missing), restart by hand:
   `ssh <PI_B49> 'systemctl restart smartcampus-ems'`.

   If a check fails, roll back this Pi (below) and stop.
5. **Deploy B52 the same way**, once B49 is fine: run
   `bash EMS/deploy/deploy.sh --b52-pi-only`, then the checks of step 4 with
   `<PI_B52>` and the `b52` row.

   Then `git -C <SC> worktree remove <tmp>/sc-main`, and **watch for one
   day**. Read each Pi's collector journal for new errors (Ambibox wake-ups,
   Sigen DC sessions, SMA set-points). Check that readings keep arriving for
   both sites. Check that a command from the control pages still goes
   `pending` → `done` or `failed` within ~10 s (C0 step 8 explains why both
   are fine).
6. **Parity dry run of the new tooling** (N2, *read-only*, workstation, in
   `<EMS>`). This is B6 step 5, with `<R>` in place of `858a4f4`:
   ```bash
   git -C <SC> worktree add <tmp>/sc-r <R>
   deploy/assemble.sh . <tmp>/sc-r/EMS <tmp>/tree
   E="--expect src/smartcampus_ems/override.py --expect src/smartcampus_ems/setpoint_hold.py --expect deploy/update.sh"
   deploy/push_pi.sh <tmp>/tree <PI_B49> <PI_DIR> --dry-run > ~/ems-logs/<date>-b6a-b49-parity.txt
   python3 deploy/check_dry_run.py ~/ems-logs/<date>-b6a-b49-parity.txt $E   # → exit 0
   deploy/push_pi.sh <tmp>/tree <PI_B52> <PI_DIR> --dry-run > ~/ems-logs/<date>-b6a-b52-parity.txt
   python3 deploy/check_dry_run.py ~/ems-logs/<date>-b6a-b52-parity.txt $E   # → exit 0
   git -C <SC> worktree remove <tmp>/sc-r
   rm -rf <tmp>/tree
   ```
   The dry run also lists deletions of files the Pis never run: `tests/`,
   `server/`, `eniris/`, the site scripts of `deploy/`, documents. Those are
   expected and allowed. A refusal names the line; report it (🔍).

**Rollback of one Pi** (any time). Restore the backup of step 2, then restart:
```bash
ssh <host> 'cd <PI_DIR> && rm -rf EMS.new && mkdir EMS.new && tar xzf ems-before-b6a-<date>.tgz -C EMS.new && rsync -a --delete --exclude=data/ EMS.new/EMS/ EMS/ && rm -rf EMS.new && systemctl restart smartcampus-ems'
```
Then repeat the checks of step 4. Delete the `.tgz` backups after the
cut-over (C+7).

**Done when:** both Pis run `<R>`, the day of watching shows no new error, and
both parity dry runs exit 0.

### B7 — Upstream sync and freeze (tooling done 2026-12-21, on `main`; freeze date pending owner, D4)

*Status 2026-12-21:* Created `tools/port_upstream.py` and `tools/UPSTREAM_LOG.md`. Reviewed `33fe76c` (site-only docs), updated `tools/UPSTREAM` `synced=33fe76c…`; `tools/check_upstream.sh` reports up to date. **D4** (freeze/cut-over date; recommended: cut over with `1.0.0`) remains with the owner.

1. Run `tools/check_upstream.sh <SC>` at least once a week during Phase B. For
   every commit listed:
   - if it changes only site files (strategies, `devices.*.yaml`, site docs,
     site migrations): nothing to port; note "site-only" in
     `tools/UPSTREAM_LOG.md` (one line per commit);
   - otherwise first `tools/port_upstream.py --dry-run <SC> <commit>`, then
     without `--dry-run`. It refuses merge commits (port their commits one by
     one, oldest first). For each file the commit changes it prints exactly
     one line:
     - `ported: <dest>`: the diff (binary included, bytes preserved) was
       rewritten to the manifest's `dest` and applied;
     - `REJECTED: <dest>`: some hunks did not apply; they are in `<dest>.rej`
       (apply them by hand, then delete the `.rej`);
     - `NOT IMPORTED: <source>`: not in the manifest, a site file; marked
       `(new file in an imported directory …)` when the file is **new** next to
       imported files (a new driver, a new migration): copy it here and add it
       to the manifest, or confirm it is site-only;
     - `DELETED upstream: <dest>` (the local file is kept: decide),
       `RENAMED upstream: <old> -> <new>` (nothing ported: do it by hand),
       `REFUSED migration edit: <dest>` (applied migrations are never edited,
       § 9: write a new one).
     Exit code 0 only when every line is `ported` or a plain `NOT IMPORTED`.
     Never re-run the import script with `--force` on files edited here (B1
     placeholders, B4 adapter): it would overwrite those edits. Then run
     `tools/test.sh` and `python3 tools/check_public.py --strict` (ported text
     may bring server names back). Commit as
     `B7: port smartcampus <short id> (<subject>)`.
   - Then set `synced=<commit>` in `tools/UPSTREAM`.
2. **Freeze** (decision for the owner, D4): from two days before the cut-over,
   no EMS change in smartcampus. Tell every smartcampus contributor (the
   co-developer has commits in `EMS/`).
3. At the freeze, `tools/check_upstream.sh` must print `up to date`.

### B8 — smartcampus branch `ems-split`, and staging test (done 2026-12-22; N7 review next)

*Status 2026-12-21:* Created local branch `ems-split` in `smartcampus` (`main` untouched) with the `EMS/core` submodule; moved files deleted per the manifest; 14 new symlinks (16 with `controlb49`/`controlb52`; 0 broken); Basic Auth moved into the root `.htaccess`; `EMS/ems_host.php` and `EMS/ems_host_ocpp.php` added; 7 site strategy tests updated (116/116 OK); `update_server.sh` and `deploy.sh` updated.

*Status 2026-12-22:* after the review, `update_server.sh` and `deploy.sh` fixed (steps 8–9), `EMS/core` pinned to `8a00335` (commit `f439467`), and `ems-split` **pushed** to smartcampus's origin (step 10). `EMS/ems_host.php` is byte-identical to `examples/host/ems_host.smartcampus.php`.

*Status 2026-12-22 (N4–N6):* tagged `v1.0.0-rc1` on `bcee87a` (on `origin/main`; CI run `51003145561`, 8/8 green). Re-pinned `ems-split` to `v1.0.0-rc1` (commit `2b461bc`, pushed; 116/116 site tests, 216/216 core tests, 0 broken symlinks). Staging test on server:
- Step 1: `<WEBROOT>` at `19a3470`; `control` and `monitoring` clean (0 untracked/ignored); 3 commits behind `origin/main` (`858a4f4`, `0b2c885`, `33fe76c` — all images/docs, no code).
- Steps 2–4: cloned `ems-split` (`2b461bc` / `v1.0.0-rc1`) and `19a3470`; T-SC-PHP `397 passed, 0 failed` (PHP 8.3.37).
- Steps 5–6: `web_snapshot.py pair` matched 35/35 URLs before timing out at 30 s on `ocpp_latest` (slow ~27–31 s DB query + live `$.ts`); parallel fetch of the remaining 3 URLs (`ocpp_latest`, `ocpp_series`, `stats`) matched 3/3 byte-for-byte (**38/38 identical, 0 differ**).
- Step 8: staging servers stopped and `~/staging_html`, `~/staging_old`, and `/tmp/sc_stg_*.log` removed.
- Step 7: owner took `prod1` and `prod2` against production; `compare: 59 URLs, 0 differ` (exit 0; taken back-to-back).
- Logs saved privately in `~/ems-logs/2026-12-22-b8-*.txt`.

Changes **smartcampus**, on a new branch `ems-split` (never on `main`). Run on
the workstation unless a step says otherwise.

0. In this repository (N4), when B6a is done: on an up-to-date `main` with a
   clean tree, run `tools/test.sh` and `python3 tools/check_public.py --strict`
   (both exit 0), then tag a release candidate and push the tag:
   ```bash
   git -C <EMS> checkout main && git -C <EMS> pull --ff-only
   (cd <EMS> && python3 tools/check_public.py --strict) && git -C <EMS> push origin main   # status commits first
   git -C <EMS> tag -a v1.0.0-rc1 -m "1.0.0 release candidate 1"
   git -C <EMS> push origin v1.0.0-rc1
   git -C <EMS> fetch origin && git -C <EMS> merge-base --is-ancestor v1.0.0-rc1 origin/main && echo on-main   # → on-main
   ```
   The tagged commit must be on `origin/main`. smartcampus refuses to push a
   pin to a commit that is on no remote **branch** (a tag does not count).
   CI runs on the tag; wait until every job is green
   (`gh run list --limit 3`). Later fixes give `-rc2`, `-rc3`…
1. `cd <SC> && git fetch && git checkout -b ems-split origin/main`
2. Add the submodule with the **https** URL (the server and Pis fetch it
   without keys; the repository is public), pin it, record the pin:
   ```bash
   git submodule add https://github.com/IntSusEnergySystems/SmartCampusEMS.git EMS/core
   git -C EMS/core checkout v1.0.0-rc1
   git add .gitmodules EMS/core
   ```
3. Delete the moved files (`git rm -r`): `EMS/src/`, `EMS/server/`,
   `EMS/scripts/{sc,sma,ambibox,autel}.py`, `EMS/scripts/README.md`,
   `EMS/requirements.txt`, `EMS/.gitignore` (merge any site rule into the root
   `.gitignore`), `EMS/DEVELOPMENT_PLAN.md`,
   `EMS/deploy/{install_pi,update,sync_pi}.sh`, `EMS/deploy/smartcampus-ems.service`,
   the 15 core tests (column `source` of `tools/import_manifest.tsv`, paths
   `EMS/tests/…`), the 11 EMS schema migrations in `sql/migrations/` (§ 2.4),
   and the web files: the folders `control/` and `monitoring/` (all their
   tracked files, `control/.htaccess` included), `api/monitoring.php`,
   `includes/ems_devices.php`, `includes/ems_stats.php`, `bin/ems_stats.php`,
   the 5 JS and 3 CSS files of § 2.2. Delete the generic docs that moved (the
   `docs/` rows of the manifest) and add one line in smartcampus's README:
   "EMS documentation: `EMS/core/docs/`". Then `ls control monitoring` → no
   such file (an untracked leftover would block the symlinks).
4. Create the 14 symlinks of § 2.2, from the root of `<SC>`:
   ```bash
   ln -s EMS/core/web/control control
   ln -s EMS/core/web/monitoring monitoring
   ln -s ../EMS/core/web/api/monitoring.php api/monitoring.php
   ln -s ../EMS/core/web/includes/ems_devices.php includes/ems_devices.php
   ln -s ../EMS/core/web/includes/ems_stats.php includes/ems_stats.php
   ln -s ../EMS/core/web/bin/ems_stats.php bin/ems_stats.php
   for f in ems-control ems-overview ems-script monitoring chart-theme; do
     ln -s ../../EMS/core/web/assets/js/$f.js assets/js/$f.js; done
   for f in ems-control ems-overview ems-script; do
     ln -s ../../EMS/core/web/assets/css/$f.css assets/css/$f.css; done
   git add control monitoring api/monitoring.php includes/ems_devices.php \
     includes/ems_stats.php bin/ems_stats.php assets/js assets/css
   find . -path ./EMS/core -prune -o -xtype l -print     # broken links → must print nothing
   ```
5. Move the Basic Auth of `control/.htaccess` into the root `.htaccess`
   (`control` is now a link into the submodule, which must not hold a site's
   login). `control/.htaccess` had only `AuthType`, `AuthName`,
   `AuthUserFile` and `Require` lines. Add, with `<HTPASSWD>` written as the
   real path (it is in the deleted file):
   ```apache
   <If "%{REQUEST_URI} =~ m#^/control(b49|b52)?/#">
     AuthType Basic
     AuthName "Smart Campus — controle EMS"
     AuthUserFile <HTPASSWD>
     Require valid-user
   </If>
   ```
   The `RedirectMatch 308 ^/control(/.*)?$ /controlb49$1` and
   `RedirectMatch 404 ^/(includes|docs|latex|sql|EMS|ocpp|bin)…` lines already
   in the root `.htaccess` stay (the second keeps `/EMS/core/…` unreachable).
6. Copy `examples/host/ems_host.smartcampus.php` (from the submodule) to
   `EMS/ems_host.php`. Create `EMS/ems_host_ocpp.php` with the two functions
   removed in B4, `ov_ocpp_b52()` and `ov_ocpp_read()`, and the constants they
   use, taken from `control/overview-api.php` at the base commit
   (`git show 858a4f4:control/overview-api.php`). Fill the `monitoring_action`
   body with the block of `api/monitoring.php` lines 457–500 at the base commit.
7. Site tests: the 7 strategy tests stay in `EMS/tests/`. In each, change
   `sys.path.insert(0, str(EMS_ROOT / "src"))` to
   `sys.path.insert(0, str(EMS_ROOT / "core" / "src"))`. Run
   `cd EMS && python3 -m unittest discover -s tests` → `Ran 116 tests … OK`.
8. `EMS/deploy/update_server.sh`: right after `cd "${REPO_ROOT}"`, run
   `git submodule update --init --recursive`; build the option file `$F` from
   `includes/config.php` (§ 9, "Credentials", the `<WEB_SSH>` variant) and use
   it in `mysql_q` instead of `-p"${pass}"`; replace `apply_migrations` by two
   calls, **core first, then site**:
   `EMS/core/sql/mysql/apply.sh --dir EMS/core/sql/mysql/migrations --stamps "${STAMP_DIR}" --defaults-file "$F" --database smartcampus`
   then the same with `--dir sql/migrations`. Keep `bootstrap_stamps` (it
   creates `.migrations`; `apply.sh` never does) and `lint_php` (`find` does
   not follow the symlinks, but `EMS/core/web` is a real directory under the
   root: one `find` covers it). The option file quotes the password (`"…"`,
   or `'…'` if it holds a `"`; `\` doubled) and a `SELECT 1` login check runs
   before any migration.
9. `EMS/deploy/deploy.sh`: keep its options and their meaning (`--pi-only` =
   B49 Pi only, `--b52-pi-only`, `--all-pis` = both Pis **and** the server,
   `--pi-only --all-pis` = both Pis only, `--server-only`). Server part: as
   before. Pi part: `EMS/core/deploy/assemble.sh EMS/core EMS <tmp>/tree`, then
   for each selected Pi `EMS/core/deploy/push_pi.sh <tmp>/tree <host> <PI_DIR>`.
   Add `--dry-run`, passed to `push_pi.sh` and followed by
   `check_dry_run.py` (parity mode) on its output, with `--expect PATH`
   passed through; a dry run never touches the server, prints each Pi's
   output, and ends non-zero naming the refused Pis. The server part runs
   `git submodule update --init --recursive` after `git pull`, and the Pi part
   refuses to start when `EMS/core` is not at the pinned commit. Host names
   come from `EMS/deploy/HOSTS.md` values, as today.
10. Push `ems-split` to smartcampus's origin (private), with the owner's approval.
    *(Done 2026-12-22.)*
11. **Re-pin to the release candidate** (N5), in `<SC>` on `ems-split`:
    ```bash
    cd <SC> && git checkout ems-split && git pull --ff-only
    git -C EMS/core fetch --tags origin && git -C EMS/core checkout v1.0.0-rc1
    git add EMS/core && git commit -m "B8: pin EMS core v1.0.0-rc1"
    (cd EMS && python3 -m unittest discover -s tests)               # → Ran 116 tests … OK
    (cd EMS/core && PYTHONPATH=src python3 -m unittest discover -s tests)   # → OK
    find . -path ./EMS/core -prune -o -path ./.git -prune -o -path ./.venv -prune -o -xtype l -print   # → nothing
    git push
    ```
    If `git push` says the submodule has commits on no remote, run
    `git -C EMS/core fetch origin` and push again. Never push to the
    submodule from here.

**Staging test on the server** (no root; production untouched):
1. *As `<WEB_SSH>`, read-only:*
   `git -C <WEBROOT> status --porcelain --ignored control monitoring` → empty
   (an untracked file there would block the switch at C0: report it);
   `git -C <WEBROOT> fetch && git -C <WEBROOT> log --oneline HEAD..origin/main`
   → empty (otherwise those commits would also go live at C0: report them).
   Exceptions, expected if the server is still at `858a4f4`: `0b2c885`
   (images under `technical/`, no code) and `33fe76c` (two documents under
   `EMS/`, which is not served). Write the list in the log: C0 step 3 accepts
   exactly these.
2. *As `<WEB_SSH>`:*
   `git clone --branch ems-split --recurse-submodules <smartcampus origin URL> ~/staging_html`
   (`<smartcampus origin URL>` = the output of `git -C <WEBROOT> remote get-url origin`;
   the submodule comes from GitHub over https)
   (outside `<WEBROOT>`: not served), then
   `install -m 600 <WEBROOT>/includes/config.php ~/staging_html/includes/config.php`.
3. `cd ~/staging_html && php tests/run.php` → all pass (T-SC-PHP; it reads
   `assets/js/monitoring.js` and `includes/ems_devices.php` through the links).
4. Also clone the code in production, the same way:
   `git clone <smartcampus origin URL> ~/staging_old`, then put it on the
   commit production runs:
   `git -C ~/staging_old checkout --detach "$(git -C <WEBROOT> rev-parse HEAD)"`,
   and the same `install` of `config.php` into `~/staging_old/includes/`.
5. In a `tmux` session, start both: `php -S 127.0.0.1:8098 -t ~/staging_old`
   and `php -S 127.0.0.1:8099 -t ~/staging_html`. PHP's built-in server
   ignores `.htaccess` (no login, no redirects) and follows symlinks. Both read
   the production database: send them GET requests only. (`action=stats`
   computes up to 3 missing days of `ems_daily_stats`, exactly as opening the
   monitoring page does.)
6. *On the workstation, in `<EMS>`:* open a tunnel in another terminal,
   `ssh -N -L 8098:127.0.0.1:8098 -L 8099:127.0.0.1:8099 <WEB_SSH>`. Then the
   strict comparison, old code against new code on the same data:
   ```bash
   python3 tools/web_snapshot.py pair http://127.0.0.1:8098 http://127.0.0.1:8099 snap/pair
   ```
   Expected: `0 differ` and exit 0. A `DIFF` line names the first differing
   JSON path; both bodies are in `snap/pair/`. Any difference blocks the
   release until explained. (The `status401` and `denied` lines are skipped:
   they test Apache, at C0 step 7.)
7. For C0, list the volatile URLs of production (the owner sets
   `EMS_WEB_AUTH=<user>:<password>` in their own shell, never in a file;
   about 5 minutes between the two snapshots):
   ```bash
   python3 tools/web_snapshot.py take <SITE_URL> snap/prod1
   python3 tools/web_snapshot.py take <SITE_URL> snap/prod2
   python3 tools/web_snapshot.py compare snap/prod1 snap/prod2
   ```
   The owner runs the two `take` commands in their own terminal; you run
   `compare`. For every `exact` URL that differs, change its mode to `shape`
   in `tools/web_snapshot_urls.txt`, as the tool's docstring says. Then the
   owner takes `prod1` and `prod2` again, and `compare` must print `0 differ`.
   Commit the list (`B8: volatile URLs compared by shape`) and push `main`.
   If a `shape` URL differs between the two production snapshots, report it
   (🔍).
8. Stop the servers and the tunnel; `rm -rf ~/staging_html ~/staging_old`
   (they hold copies of `config.php`).

Done when: site tests pass, T-SC-PHP passes, the staging `pair` comparison
is clean, and the owner approves.

### B9 — Release 1.0.0

In `<EMS>` on an up-to-date `main` (N9). Steps in this order:

1. **Version and CHANGELOG.**
   - Set `version = "1.0.0"` in `pyproject.toml`.
   - In `CHANGELOG.md`, rename `## Unreleased` to `## 1.0.0 — <date>` and add
     an empty `## Unreleased` above it.
   - Keep the "Production impact" block. It must say:
     *DB migrations: none. Edge: the timer fix `62a1f74` and `update.sh`,
     applied when the Pis are deployed (D5; restart ~10 s). Bridge: identical,
     no restart. Web: files served from the submodule through symlinks, same
     URLs and responses. Site changes required: smartcampus branch
     `ems-split`.*
2. **Commit, test, push** (rule 2):
   ```bash
   git -C <EMS> commit -am "B9: release 1.0.0"
   (cd <EMS> && tools/test.sh && python3 tools/check_public.py --strict)   # → both exit 0
   git -C <EMS> push origin main
   ```
   Wait until CI on `main` is green.
3. **Tag**, as in B8 step 0:
   ```bash
   git -C <EMS> tag -a v1.0.0 -m "1.0.0 parity"
   git -C <EMS> push origin v1.0.0
   git -C <EMS> fetch origin && git -C <EMS> merge-base --is-ancestor v1.0.0 origin/main && echo on-main   # → on-main
   ```
   CI must be green on the tag.
4. **Re-pin smartcampus**, as in B8 step 11 with `v1.0.0`, in `<SC>` on
   `ems-split`:
   ```bash
   git -C EMS/core fetch --tags origin && git -C EMS/core checkout v1.0.0
   git add EMS/core && git commit -m "B9: pin EMS core v1.0.0"
   ```
   Then run the site tests and the core tests, check the links, and
   `git push`.

---

## 6. Phase C — cut-over night

Precondition: B1–B9 done, the owner's "go", a night with no EV charging
planned. Window: 01:00–03:00 local time (any quiet window works). The owner is
reachable during the window. Keep a log file (`cutover-<date>.log`, private,
outside both repositories) of every command and its output.

Where things run: snapshots and Pi dry runs on the **workstation**, in `<EMS>`
or `<SC>`; database commands and the web switch on the **server** over SSH, as
the user each step names. `$F` is an option file built as in § 9
("Credentials") by that user; `D=~/backups/ems-cutover-<date>` on the server.

### C-7 days
- Announce the date to smartcampus contributors; the freeze starts at C-2 (B7).
- Re-run the staging test (B8) with the final tag `v1.0.0`.

### C-1 day (at night)
- *As `<BRIDGE_USER>`:* `df -h /home` → more than 5 GB free.
- Full backup of the raw readings (`--single-transaction`: no lock on InnoDB
  tables; it takes a while):
  ```bash
  set -o pipefail
  mkdir -p "$D"
  mysqldump --defaults-extra-file="$F" --single-transaction --quick --no-tablespaces \
    smartcampus ems_readings | gzip > "$D/ems_readings.sql.gz" && echo DUMP-OK
  gzip -t "$D/ems_readings.sql.gz" && zcat "$D/ems_readings.sql.gz" | tail -1
  ```
  Expected: `DUMP-OK`, then a last line starting with `-- Dump completed`.
  Anything else: the backup is not valid; fix it and redo it before the night.

### C0 — the night, step by step

0. **Preconditions** (*read-only*). Queries as `<BRIDGE_USER>`
   (`mysql --defaults-extra-file="$F" smartcampus -e "…"`):
   - no command waiting:
     `SELECT id, site, device, command, status, created_at, execute_at FROM ems_commands WHERE status IN ('pending','sent') OR created_at > UTC_TIMESTAMP() - INTERVAL 1 HOUR OR (execute_at IS NOT NULL AND execute_at > UTC_TIMESTAMP() - INTERVAL 1 HOUR);`
     → no `pending` row and no row from the last hour. Old `sent` rows (two
     existed on 2026-12-20): log their ids; they are not sent again (the bridge
     only sends `pending` rows).
   - no EV charging:
     `SELECT device, channel, value, ts FROM ems_latest WHERE (device = 'ambibox_b49' AND channel IN ('ev_connected','ac_power')) OR (device = 'sigen_b49' AND channel = 'dc_output_power') OR (device LIKE 'sigen\_b52\_dc\_%' AND channel = 'dc_output_power');`
     → `ev_connected` = 0 and every power below 100 W in absolute value; and
     `SELECT COUNT(*) FROM charge_sessions WHERE stopped_at IS NULL;` → 0.
   - telemetry flowing:
     `SELECT site, MAX(ts) FROM ems_readings WHERE ts > UTC_TIMESTAMP() - INTERVAL 10 MINUTE GROUP BY site;`
     → both sites, newest less than 2 minutes old.
   - operator state and real-time switch of both Pis, into the log:
     `ssh <PI_B49> 'cat <PI_DIR>/EMS/data/override.yaml <PI_DIR>/EMS/data/pilot.yaml; grep -n "^realtime" <PI_DIR>/EMS/config/config.yaml'`
     and the same for `<PI_B52>` (a missing file is fine: log "absent").
   - *as `<WEB_SSH>`:* `git -C <WEBROOT> rev-parse HEAD` → the **rollback
     commit**, in the log; `git -C <WEBROOT> status --porcelain` → empty;
     `ls <WEBROOT>/.migrations | wc -l` → 32; baseline of broken links:
     `cd <WEBROOT> && find . -path ./.git -prune -o -xtype l -print | sort > ~/links-before.txt; wc -l < ~/links-before.txt`.
   - each Pi's error baseline, as in B6a step 2, in the log.
   If any check fails: stop; the night is off.
1. **Snapshot before.** The owner runs this in their own terminal, in `<EMS>`,
   with `EMS_WEB_AUTH` set there:
   `python3 tools/web_snapshot.py take <SITE_URL> snap/before`.
   `take` refuses to run without credentials (exit 2) and refuses when they
   are wrong (exit 1). A snapshot made after such a refusal does not exist:
   stop.
2. **Backup without raw readings** (*as `<BRIDGE_USER>`*). First check which
   object types exist:
   `SELECT (SELECT COUNT(*) FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA='smartcampus') AS routines, (SELECT COUNT(*) FROM information_schema.EVENTS WHERE EVENT_SCHEMA='smartcampus') AS events;`
   Add `--routines` only if `routines` > 0, `--events` only if `events` > 0:
   ```bash
   set -o pipefail
   mysqldump --defaults-extra-file="$F" --single-transaction --no-tablespaces --triggers \
     --ignore-table=smartcampus.ems_readings smartcampus \
     | gzip > "$D/db-without-raw.sql.gz" && echo DUMP-OK
   gzip -t "$D/db-without-raw.sql.gz" && zcat "$D/db-without-raw.sql.gz" | tail -1
   ```
   Expected as at C-1. If mysqldump refuses an option for lack of privilege,
   drop that option, and log the output of `SHOW EVENTS` and
   `SHOW PROCEDURE STATUS WHERE Db='smartcampus'` instead.
3. **Merge** `ems-split` into smartcampus `main` and push. Use a real merge
   commit (`--no-ff`: the rollback reverts it), made in a separate worktree,
   never in `<SC>`:
   ```bash
   git -C <SC> fetch origin
   git -C <SC> worktree add <tmp>/sc-merge origin/main
   git -C <tmp>/sc-merge merge --no-ff origin/ems-split -m "C0: merge ems-split (EMS core v1.0.0)"
   git -C <tmp>/sc-merge push origin HEAD:main
   git -C <tmp>/sc-merge rev-parse HEAD          # → the merge commit, in the log
   git -C <SC> worktree remove <tmp>/sc-merge
   ```
   - A conflict on a file that `ems-split` deletes (`EMS/src/…`, a moved web
     file) means that `main` changed it after the split. Check
     `tools/UPSTREAM_LOG.md`: if the change is ported, keep the deletion
     (`git rm <file>`). If it is not ported, stop: the night is off.
   - Then, *as `<WEB_SSH>`*:
     `git -C <WEBROOT> fetch && git -C <WEBROOT> log --oneline HEAD..origin/main`
     → the merge, the `ems-split` commits, and the commits that staging step 1
     listed (for example `0b2c885` and `33fe76c` if the server is still at
     `858a4f4`). Anything else: stop and ask.
4. **Web switch** (*as `<WEB_SSH>`*):
   ```bash
   cd <WEBROOT>
   git pull --ff-only
   git submodule update --init --recursive
   git -C EMS/core describe --tags                     # → v1.0.0
   find . -path ./.git -prune -o -xtype l -print | sort | comm -13 ~/links-before.txt -   # → nothing new
   ```
   **At once**, from the workstation (the login moved from `control/.htaccess`
   to the root `.htaccess`): `curl -s -o /dev/null -w '%{http_code}\n' <SITE_URL>/controlb49/api.php?action=devices`
   and the same for `/controlb52/` and `/EMS/core/web/control/api.php?action=devices`
   → `401`, `401`, `404`. Anything else: roll back the web now.
5. **Migrations: dry run, then the update script** (*as `<WEB_SSH>`*, `$F`
   from `config.php`):
   ```bash
   EMS/core/sql/mysql/apply.sh --dir EMS/core/sql/mysql/migrations --stamps .migrations \
     --defaults-file "$F" --database smartcampus --dry-run; echo "exit $?"
   EMS/core/sql/mysql/apply.sh --dir sql/migrations --stamps .migrations \
     --defaults-file "$F" --database smartcampus --dry-run; echo "exit $?"
   ```
   Expected: only `already applied:` lines, and `exit 0` twice. Any
   `would apply` (exit 2): run nothing else; roll back the web (below) and stop.
   Then `bash EMS/deploy/update_server.sh` → `PHP syntax OK` and only
   `already applied:` lines.
6. **Wait 3 minutes**: PHP keeps resolved file paths for up to 120 s
   (`realpath_cache_ttl`); or ask root to reload Apache.
7. **Snapshot after.** The owner runs `take <SITE_URL> snap/after` in their
   terminal. Then you run `python3 tools/web_snapshot.py compare snap/before snap/after`
   → `0 differ` (the volatile URLs are compared by shape since B8 staging
   step 7).
   - A `status401` line saying `authentication is OFF`, or a `denied` line
     saying `must not be served`, means a page or a source file is open: roll
     back at once.
   - The owner opens in a browser and logs in once: `/controlb49/`,
     `/controlb52/`, both `overview.html`, `script.html`, `/monitoring/`.
8. **Command path, without moving any device:** on `/controlb49/overview.html`
   switch « Mode rapide » on, then off. In `ems_commands`, the new rows for
   `_ems` with command `burst` go from `pending` to `sent`, then to `done` **or**
   `failed`, within ~10 s. Both prove the path web → database → bridge → MQTT →
   Pi → feedback: a Pi whose `realtime` is off (step 0) answers `failed` by
   design. Same on `/controlb52/overview.html`. A row still `pending` or `sent`
   after 30 s: something is broken; roll back. The owner clicks; you watch
   with
   `SELECT id, site, status, created_at, sent_at, done_at FROM ems_commands WHERE device = '_ems' ORDER BY id DESC LIMIT 4;`
9. **Pis** (decision D5). Dry run first, on the workstation, in `<SC>` on
   `main` after the merge. Bring `<SC>` there in one step, without stopping on
   the old `main`:
   `git -C <SC> fetch origin main:main && git -C <SC> checkout main && git -C <SC> submodule update --init`,
   then check `git -C <SC> log --oneline -1` → the merge commit.
   ```bash
   bash EMS/deploy/deploy.sh --pi-only --all-pis --dry-run \
     --expect src/smartcampus_ems/override.py \
     --expect src/smartcampus_ems/setpoint_hold.py \
     --expect deploy/update.sh                                  # → exit 0
   ```
   (by hand: `EMS/core/deploy/assemble.sh EMS/core EMS <tmp>/tree`, then for
   each Pi `EMS/core/deploy/push_pi.sh <tmp>/tree <host> <PI_DIR> --dry-run > <tmp>/<pi>.txt`
   and `python3 EMS/core/deploy/check_dry_run.py <tmp>/<pi>.txt` with the
   same `--expect` options.) The three expected files are the `62a1f74` fix
   and `update.sh` (CHANGELOG); B6a must be done, or the dry run is refused.
   The options of `deploy.sh` act **in the order given**: `--pi-only --all-pis`
   = both Pis and no server; `--all-pis --pi-only` = the B49 Pi only.
   D5 is decided (redeploy at the cut-over): `bash EMS/deploy/deploy.sh --pi-only`,
   then `bash EMS/deploy/deploy.sh --b52-pi-only`, one Pi at a time (each
   collector restarts for ~10 s; `push_pi.sh` checks its own dry run before
   copying). After each, the checks of B6a step 4: error count against the
   baseline of step 0, fresh readings for that site, `override.yaml` and
   `pilot.yaml` unchanged (compare with step 0).
10. **Bridge:** `EMS/core/deploy/push_server.sh <SERVER> <BRIDGE_DIR> --check`
    → `identical`. Nothing to do.
11. **Watch 30 minutes:** readings arriving for both sites; the next rollup run
    at :00/:15/:30/:45 OK (`tail <BRIDGE_DIR>/rollup.log`); no new error in
    the bridge journal; no new PHP error in the Apache error log (ask root if
    it is not readable).
12. Log "done", with the new `HEAD` and the submodule tag.

### Rollback (any time during the night, < 5 minutes)

- **Web**, *as `<WEB_SSH>`*, in this order:
  ```bash
  cd <WEBROOT>
  git submodule deinit -f EMS/core      # first, while git still knows the submodule
  git reset --hard <rollback commit>    # stays on main; files replace the symlinks
  rm -rf EMS/core
  find . -xtype l                        # → nothing
  git status --porcelain                 # → empty
  ```
  Wait 3 minutes (step 6), then the owner takes a snapshot and you compare
  it with `snap/before` → `0 differ`. Later, the owner reverts the
  merge on GitHub (`git revert -m 1 <merge commit>` on `main`, pushed); the
  server's `main` is then an ancestor of `origin/main` and the next
  `git pull --ff-only` works.
- **Database:** nothing to undo: 1.0.0 applies no schema change and writes no
  data (check: `ls <WEBROOT>/.migrations | wc -l` → 32).
- **Pis** (only if step 9 ran for real): on the workstation,
  `git -C <SC> worktree add <tmp>/sc-old <R>` (`<R>`: the commit the Pis were
  brought to in B6a, in its status line), then
  `SC_PI=<PI_B49> bash <tmp>/sc-old/EMS/deploy/sync_pi.sh` and the same with
  `SC_PI=<PI_B52>` (the old script syncs the tree it lives in; never run it
  from `<SC>` itself, which holds `EMS/core`). The old `update.sh` stops
  before the restart when `data/override.yaml` is missing: then
  `ssh <host> 'systemctl restart smartcampus-ems'`. Then the checks of B6a
  step 4.
- **Bridge:** untouched.

### After the cut-over
- C+1 day: no gap longer than a few minutes in `ems_readings` per site around
  the window:
  `SELECT site, DATE_FORMAT(ts, '%H:%i') AS m, COUNT(*) FROM ems_readings WHERE ts BETWEEN '<window start UTC>' AND '<window end UTC>' GROUP BY site, m ORDER BY site, m;`
  Daily statistics: after 14:30 on C+1, `SELECT device, day, computed_at FROM ems_daily_stats WHERE day = '<date of the night>';`
  → one row per device (`ems_stats_update` computes up to the previous day).
- C+7 days: delete `$D/ems_readings.sql.gz` only if the owner agrees; keep
  the small dump.
- From now on: EMS changes are made **only** in this repository; smartcampus
  moves the pin (§ 11). `tools/check_upstream.sh` is no longer needed.

---

### 2.4 File-by-file decisions taken at the import

`tools/import_manifest.tsv` lists the 115 imported files. The rules:

| Category | Decision | Why |
|---|---|---|
| `EMS/src/**` (34 files) | moved here | generic code; no device or site name in the logic (checked: only in comments) |
| `EMS/server/**` (8) | moved here | bridge and rollups are generic for any MySQL deployment |
| `EMS/scripts/` (4 tools + README) | moved here | operator tools for overrides and device types |
| `EMS/deploy/` install, update, sync, service | moved here | generic edge installation; reworked in B6 |
| `EMS/deploy/deploy.sh`, `update_server.sh`, `ems-control-finalize.sh`, `pi-root/`, `sparse-checkout.md` | stay in smartcampus | name the site's hosts and tunnels |
| `EMS/tests/` — 15 core tests (167 cases) | moved here | test the core; use the reference site files |
| `EMS/tests/` — 7 strategy tests (116 cases) | stay in smartcampus | test the private strategies |
| `EMS/config/` real strategies, `config.b52.sample.yaml`, `devices.b52.eniris-fallback.yaml` | stay in smartcampus | site files; strategies are private |
| `EMS/config/` registries, override and strategy samples, `config.sample.yaml`, `alerts.sample.yaml`, household profile | **copied** here as reference site files | the core tests need them; smartcampus keeps the authoritative copies |
| `control/*.html`, `control/*.php`, `monitoring/`, `api/monitoring.php`, `includes/ems_devices.php`, `includes/ems_stats.php`, `bin/ems_stats.php`, `assets/js/ems-*.js`, `monitoring.js`, `chart-theme.js`, `assets/css/ems-*.css` | moved here (`web/`) | the EMS pages and their API; the house reuses the same JavaScript |
| `control/.htaccess` | stays in smartcampus (moved into the root `.htaccess` in B8) | holds the site's login configuration |
| smartcampus chrome: `assets/css/style.css`, `assets/js/site.js`, logos | stay in smartcampus | the host's look; the EMS pages load them by URL (host contract, B4) |
| `includes/db.php`, `billing.php`, `charge_live.php`, `ocpp_*.php`, `steve.php` | stay in smartcampus | site features; reached through hooks (B4) |
| `sql/migrations/` EMS schema (003, 004_ems_retention, 006, 007, 008, 009, 014, 016, 017, 020, 032) | moved here, **same names** | stamps on the server stay valid (§ 9) |
| `sql/migrations/` per-device rows (004_sigen_b49, 005, 010–013, 015, 018, 019, 021, 024, 031) | stay in smartcampus | site data; replaced by the catalogue in R3 |
| `sql/migrations/` booking, RFID, participants, billing, OCPP (002, 022, 023, 025–030) | stay in smartcampus | not EMS |
| `docs/ems_strategy.md`, `ems_control.md`, `ems_overview.md`, `realtime.md`, `monitoring_data_strategy.md`, `ems_battery_stats.md`, `EEM_MA371_modbus.md` | copied here (two redacted) | generic documentation |
| `docs/B49_*`, `docs/B52_*`, vendor manuals (Sigenergy PDF), participants, OCPP docs | stay in smartcampus | site documents; vendor documents are not ours to publish |
| `EMS/README.md`, `EMS/SHARED_EMS_ASSESSMENT.md`, `EMS/eniris/` | stay in smartcampus | site operations, private assessment, vendor exploration |
| git history | **not** imported | the private history contains credentials and private details |
