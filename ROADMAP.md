# SmartCampusEMS — roadmap

**Written:** 2026-12-20. **Owner:** the project lead (called "the owner" below).
**For:** whoever executes the plan, human or AI agent. It is written to be
followed step by step without guessing.

Contents:
- [Status and next steps — read this first](#status-and-next-steps--read-this-first)
0. [Rules for whoever executes this plan](#0-rules-for-whoever-executes-this-plan)
1. [Goal and end state](#1-goal-and-end-state)
2. [What lives where](#2-what-lives-where)
3. [Production facts](#3-production-facts-measured-2026-12-20)
4. [Phases A, B and C (finished)](#46-phases-a-b-and-c-finished) (4 to 6)
7. [Phase D — refactoring releases](#7-phase-d--refactoring-releases)
8. [Phase E — the house and other new sites](#8-phase-e--the-house-and-other-new-sites)
9. [MySQL policy](#9-mysql-policy)
10. [Test catalogue](#10-test-catalogue)
11. [Releases and versions](#11-releases-and-versions)
12. [Open decisions for the owner](#12-open-decisions-for-the-owner)

---

## Status and next steps — read this first

*Updated 2026-12-24.*

| Phase | State |
|---|---|
| A–C: import, release 1.0.0, cut-over | done 2026-12-22; both sites run from this repository |
| R0 safety net, bridge fix (1.0.1) | released; bridge deployed 2026-12-22 |
| R1 collector split (1.1.0) | released; ran on both Pis from 2026-12-22 evening to 2026-12-23 |
| R2 buses, parallel reads (1.2.0) | released 2026-12-23; deployed as part of 1.3.0 |
| `ems-top` (§ 8), R3a, R3b (1.3.0) | released; **on both Pis since 2026-12-23 11:56**, `ems-top` enabled on both; no database, bridge or web change |
| R3c catalogue (1.4.0) | released; **deployed 2026-12-23** (migration, web, bridge, both Pis) |
| R3d pages from configuration, R3e demo site, repeated commands fixed (1.5.0) | released; **deployed 2026-12-23** (web 13:09, both Pis 14:20) |
| R4 register maps, R5 kinds of controls (1.6.0) | released 2026-12-23; **deployed** (web 2026-12-23 16:16, both Pis 2026-12-24 08:13 and 08:15) |
| `ems-top` opens on every value (1.6.1) | released; **on both Pis since 2026-12-24** (08:39 and 08:40, owner's "go") |
| E1 a site on one computer (1.7.0) | released; **on the house since 2026-12-24 09:00**, owner's "go"; B49 and B52 do not need it (§ 8) |
| E2 control page of a local site (1.8.0) | released 2026-12-24; **not deployed**: nothing to control at the house before its guard relay (§ 8) |
| E3 room thermostats in dry run, pages brought by a site (1.9.0) | released 2026-12-24; **not deployed**; drives nothing; B49 and B52 do not need it (§ 8) |
| E: the house | running since 2026-12-23 from its private repository; **on 1.7.0 since 2026-12-24 09:00**, with this repository's code only (§ 8) |

Deployed 2026-12-23, owner's "go": 1.3.0 straight over 1.1.0, without a day on 1.2.0
in between, because the owner wanted `ems-top` at once. Before: both Pis held exactly
v1.1.0, no manual setpoint, no car charging. After: every device answers, strategies
running, no `ERROR`. A cycle on B52 takes 0.6 s; on B49 0.7 s, and 4 s when the
strategy writes a setpoint to the SMA. Rollback: push v1.1.0 with `push_pi.sh`.
The web server followed the same day, from 1.0.0: no migration, pages and device lists
identical before and after; its bridge already had the current code (1.0.1).

1.4.0 followed at 12:25, owner's "go" given knowing that a car was plugged in and a
charge session open (0 W). Migration, web, bridge (restarted as root by the owner, under
1 s), B49, B52. No minute of readings missing on either site, 175 channels described, no
row lost, manual setpoints and pilot files unchanged. The addresses stored are those the
collector really uses (after its MAC lookup), not those written in the registry.
Rollback: bridge file `.bak-20261223-1225`, pin and Pis back to 1.3.0; the columns stay.

1.5.0, web server, 13:09, owner's "go": no migration. API answers (devices, statistics,
channels, shape of the overview answers), HTTP codes and page layouts checked before and
after. Rollback: the pin back to 1.4.0 (`web.<site>.yaml` may stay: old code ignores them).
Both Pis at 14:20, owner's "go" given knowing that a car was plugged in and a charge
session open (0 W); no manual setpoint active, no command queued. After: every device
answers, strategies running, no `ERROR`, no minute of readings missing on either site,
setpoint, pilot and configuration files unchanged. The day-ahead price service answered
503 at that moment: the prices kept on disk were used, as designed. Rollback: push v1.4.0.

1.6.0, web server, 16:16, owner's "go": no migration, no bridge restart. Device lists,
layouts, history, HTTP codes identical before and after. Rollback: the pin back to 1.5.0.
Both Pis on 2026-12-24, B49 at 08:13 and B52 at 08:15, owner's "go" given knowing that a
car was plugged in at B49 (0 W; its charge session had closed in the meantime); no manual
setpoint active, no command queued. After: every device answers, strategies running, no
`ERROR`, no minute of readings missing on either site, setpoint, pilot and configuration
files unchanged. The day-ahead price service answered 503 again: prices kept on disk.
Rollback: push v1.5.0.

The night on 1.5.0 (2026-12-23 14:20 to 2026-12-24 08:13), from both journals: no `ERROR`,
no restart. Cycles take 0.6 s on average on B49 (longest 3.6 s) and 0.6 to 1.4 s on B52
(longest 15 s). On B52 the SolarEdge gateway failed twice (18:31 and 04:31, up to two minutes)
and the Eniris box twice (one read each); each came back by itself.

**Next, in this order** (⛔ = production, needs the owner's "go", rule 4):
1. Owner: the two checks left from the cut-over (compare the pages with the
   snapshot; toggle « Mode rapide »), then the C+7 clean-up of the large dump
   ([history](docs/history/ROADMAP_phases_A-C.md), "After the cut-over").
2. Capture register fixtures again by day, with sun and a car charging (R0 step 1):
   one read-only poll on each Pi, needs the owner's agreement to the SSH access.

---

## 0. Rules for whoever executes this plan

1. **One step at a time, in the order given.** A step is done when every test
   it lists passes and its "Done when" line is true. Commit each step on its
   own, with the step id first in the message (`B3: migration runner…`).
2. **This repository is public.** Before every push, run
   `python3 tools/check_public.py --strict`; it must exit with code 0. Never write a
   password, key, token or password hash in any file, not even in a test, a
   comment or a search pattern.
3. **Placeholders.** Server names, Unix users and paths of the production
   machines are written as `<PLACEHOLDERS>` here (see § 3). Their values are in
   the private file `smartcampus/EMS/deploy/HOSTS.md`. Never write the values
   in this repository.
4. **Production is off limits** (the web/database server, the two edge Pis,
   the MySQL database) except in a step that says so, and then only after the
   owner has said "go" for that step in the conversation. Commands marked
   *read-only* in a step may be run without asking.
5. **No SQL that changes data or schema on production** outside the cut-over
   checklist (§ 6) or a release checklist (§ 11).
6. **No silent change of behaviour.** A step that changes behaviour says so, and
   so does the CHANGELOG.
7. **Never weaken a test to make it pass.** If a test fails and the fix is not
   obvious, stop and report what you saw.
8. **Decisions marked "decision for the owner" are asked, not guessed.** § 12
   lists them.
9. **Two repositories.** "this repository" = SmartCampusEMS (public,
   `~/svn/SmartCampusEMS`, written `<EMS>`). "smartcampus" = the private site
   repository (`~/svn/smartcampus`, written `<SC>`). A step says which one it
   changes.
10. **Where commands run.** *Workstation*: the owner's computer, in `<EMS>` or
    `<SC>` (Python 3, node, the `mysql` client; **no PHP**: PHP runs in CI and
    on the server). *Server*: `<SERVER>` over SSH, as the user the step names.
    Never copy this repository's `tools/`, snapshots or backups into
    `<WEBROOT>`: everything there is served on the web.
11. **Keep the status current.**
    - After each step, update the *Status* line at the top of its section
      and the table "Status and next steps": date, commit ids, results as
      counts. Commit that with the step id (`B8: status, rc1 staged`).
    - Outputs that name hosts or devices go to a private log outside both
      repositories (`~/ems-logs/<date>-<step>.log`), never in a commit.
    - At a 🔍 checkpoint, stop and report.
12. **SSH to production.**
    - The server blocks bursts of SSH connections, and the Pis are reached
      through it (ProxyJump). Use the multiplexed connection the owner
      configured (see "Before N1" at the top), and leave a few seconds between
      separate `ssh` commands.
    - Every `ssh` call starts a new shell: `$F`, `D` and `trap` do not carry
      over. Run each block that uses them as one call:
      `ssh <login> 'bash -s' <<'EOF'` … `EOF` (§ 9, "Credentials").
    - If an `ssh` fails right after an rsync to a Pi, the new files are there
      but the collector was not restarted. Wait one minute, then run
      `ssh <host> 'systemctl restart smartcampus-ems'` and the checks of B6a
      step 4.

**Glossary.**
- *core*: this repository: everything that is the same for every site.
- *site*: one installation (B49, B52, later the house), with its device
  registry, configuration and control strategies, kept in a private repository.
- *host*: the web server that serves the pages for one or more sites, with its
  own look, login and extras (for the Smart Campus: smartcampus's docroot).
- *edge*: the computer on a site that talks to the devices (a Raspberry Pi on
  B49 and B52).
- *reference site*: the copies of B49/B52 site files in `config/`, used by the
  tests (config/README.md).
- *cut-over*: the night when smartcampus stops carrying its own EMS copy and
  starts using this repository (§ 6).

---

## 1. Goal and end state

*The move described here is done; the refactoring (§ 7) is under way.*

The EMS must adapt to many situations: a new site or a new component should
mean adding a driver and some configuration. Today the EMS lives inside the
private smartcampus repository, mixed with the site's booking, billing and
charging code, and adding one device touches many unrelated files (§ 7).

Decision of 2026-12-20: refactor in this separate repository, so that the
production sites keep running untouched until a release is ready, and switch
smartcampus over in one night.

**End state:**
- This repository holds every generic part: collector, drivers (they
  accumulate here as devices are added), strategy runtime, bridge, rollups,
  schema, web pages and API, deployment tools, tests, documentation.
- smartcampus holds, for the EMS, only: the YAML describing B49 and B52, their
  configuration samples, their control strategies and the tests of those
  strategies, a small host adapter for the web pages, and its deployment
  wrapper (host names). It includes this repository as a git submodule pinned
  to a release tag (`smartcampus/EMS/core`).
- Adding a unit of a known device model is YAML only; a new meter model is a
  register map; a new device type is one driver file; a new site is
  configuration only (§ 7, acceptance criteria).

**Strategy: move first, then refactor.** The cut-over (§ 6) deploys release
1.0.0, which behaves exactly like the code running today: the move is then
the only change of that night, and any problem points at the move. The
refactorings (§ 7) follow as normal releases, each deployed by moving the
submodule pin, each reversible by moving it back. The cut-over procedure is the
same whatever the tag; the owner may still choose to cut over later with a
more refactored tag (decision D4), at the price of a longer period in which
fixes must be ported from smartcampus (§ 11).

---

## 2. What lives where

### 2.1 This repository (public)

At release 1.0.0 (the layout of the import, plus the files Phase B adds):

```
SmartCampusEMS/
  README.md  ROADMAP.md  CHANGELOG.md  LICENSE  .gitignore
  pyproject.toml                  B2
  requirements.txt
  .github/workflows/ci.yml        B2
  src/smartcampus_ems/            collector, drivers/, strategy/, signals/, transport/
  server/                         bridge.py, rollup.py, install scripts, service file
  web/                            same relative layout as the smartcampus docroot
    control/                      index.html overview.html script.html api.php overview-api.php script-api.php
    monitoring/index.html
    api/monitoring.php
    includes/                     ems_devices.php ems_stats.php  + host.php db.php (B4), ems_web.php ems_yaml.php (R3d)
    bin/ems_stats.php
    assets/js/                    ems-control.js ems-overview.js ems-script.js monitoring.js chart-theme.js
    assets/css/                   ems-control.css ems-overview.css ems-script.css
  sql/mysql/
    migrations/                   the 11 EMS schema migrations (same names as in smartcampus)
    apply.sh normalize.py         B3 (+ test_apply.sh, ci_schema_check.sh)
    schema.snapshot.sql           B3
    production_stamps.txt         B3
  deploy/                         install_pi.sh update.sh smartcampus-ems.service
                                  + assemble.sh push_pi.sh push_server.sh check_dry_run.py (B6)
  scripts/                        sc.py sma.py ambibox.py autel.py
  config/                         reference site files (config/README.md)
  tests/                          core tests (+ tests/web/ in B5)
  examples/host/                  B4: minimal host adapter, smartcampus adapter template
  docs/                           ems_strategy, ems_control, ems_overview, realtime,
                                  monitoring_data_strategy, ems_battery_stats, devices/, history/
  tools/                          public scan + allowlist, web snapshots and their URL list,
                                  register capture, size check, test runner
```

### 2.2 smartcampus (private), after the cut-over

```
smartcampus/
  EMS/
    core/                 git submodule → SmartCampusEMS at a tag (https URL)
    config/               devices.b49.yaml devices.b52.yaml devices.b52.eniris-fallback.yaml
                          config.sample.yaml config.b52.sample.yaml alerts.sample.yaml
                          override.sample.b49.yaml override.sample.b52.yaml
                          strategy.b49.*.py strategy.b52.*.py profiles/
    tests/                the 7 strategy tests (116 cases), run against core
    deploy/               deploy.sh (site hosts), update_server.sh, HOSTS.md, pi-root/
    eniris/               vendor exploration scripts (unchanged)
    ems_host.php          host adapter for the web pages (B4, B8)
    ems_host_ocpp.php     OCPP part of the overview, moved out of overview-api.php (B4, B8)
    README.md             site operations manual (was EMS/README.md)
  control      -> EMS/core/web/control                 (symlink)
  controlb49   -> control                             (unchanged)
  controlb52   -> control                             (unchanged)
  monitoring   -> EMS/core/web/monitoring              (symlink)
  api/monitoring.php        -> ../EMS/core/web/api/monitoring.php
  includes/ems_devices.php  -> ../EMS/core/web/includes/ems_devices.php   (ocpp/rfid_sync.php, tests/run.php use it)
  includes/ems_stats.php    -> ../EMS/core/web/includes/ems_stats.php     (bin/programme_cron.php uses it)
  bin/ems_stats.php         -> ../EMS/core/web/bin/ems_stats.php
  assets/js/{ems-control,ems-overview,ems-script,monitoring,chart-theme}.js -> ../../EMS/core/web/assets/js/…
  assets/css/{ems-control,ems-overview,ems-script}.css                     -> ../../EMS/core/web/assets/css/…
  sql/migrations/          site migrations only (booking, RFID, participants, billing,
                           OCPP, and the historic per-device rows); the 11 EMS
                           schema files are deleted (they live in core)
  … everything else unchanged (booking/, recharge/, ocpp/, technical/, docs/ site docs …)
```

Why symlinks: the URLs stay the same (`/controlb49/`, `/monitoring/`,
`/api/monitoring.php`, `/assets/js/…`), so bookmarks, the screens in the hall
and smartcampus's own pages (`index.html`, `recharge/`, `live.js` load
`chart-theme.js`) keep working. PHP resolves symlinks in `__DIR__`, so the
relative `require`s inside `web/` find their files inside the submodule.

### 2.3 Contracts between the two sides

Both repositories depend on these. Changing one is a MINOR release if old site
files keep working, MAJOR if sites must change (§ 11). Each has tests (§ 10).

| Contract | Defined by | Used by |
|---|---|---|
| `config.yaml` keys (site, poll, strategy, signals, mqtt, spool…) | `src/smartcampus_ems/config.py` | edge config of each site |
| `devices.<site>.yaml` schema (devices, `control:` blocks, aggregates) | `config.py`, `web/includes/ems_devices.php` (PHP parser) | site registries |
| Strategy script API (`step(ems)`, `ControlHandle`, `PricesView`…) | `src/smartcampus_ems/strategy/api.py` | site strategies |
| Override and pilot files (`data/override.yaml`, `data/pilot.yaml`) | `override.py`, `strategy/pilot.py` | operators, `scripts/sc.py`, web pages |
| MQTT topics and payloads (`smartcampus/<site>/telemetry`, `/command`, `/command/feedback`, `/setpoint`, `/catalogue`) | collector, `server/bridge.py` | broker, bridge |
| MySQL schema of the `ems_*` tables | `sql/mysql/migrations/` | bridge, rollups, PHP API, site migrations (device rows) |
| JSON API of the pages (`api.php`, `overview-api.php`, `script-api.php`, `/api/monitoring.php`) | `web/` | the JavaScript; later the Python backend (Phase E) |
| PHP host adapter (`ems_host()` array and hooks) | `web/includes/host.php` (B4) | `smartcampus/EMS/ems_host.php` |
| Edge filesystem layout (`<PI_DIR>/EMS/{src,config,data,…}`, `SMARTCAMPUS_EMS_ROOT`, the service file) | `deploy/` | the Pis |

`SMARTCAMPUS_EMS_ROOT` already separates code from site files: the collector
reads `config/` and `data/` under that root, and the code can be elsewhere
(`PYTHONPATH`). Release 1.0.0 keeps the Pi layout exactly as it is today.

---

## 3. Production facts (measured 2026-12-20)

Placeholders (values in `smartcampus/EMS/deploy/HOSTS.md`):

| Placeholder | Meaning |
|---|---|
| `<SERVER>` | SSH alias of the web and database server, admin user |
| `<WEB_SSH>` | SSH login of the Unix user who owns the docroot |
| `<WEBROOT>` | the docroot: a git checkout of smartcampus |
| `<BRIDGE_USER>`, `<BRIDGE_DIR>` | Unix user and directory the bridge and the rollup cron run from |
| `<HTPASSWD>` | password file of the control pages |
| `<PI_B49>`, `<PI_B52>` | SSH aliases (root) of the two edge Pis |
| `<PI_DIR>` | install root on the Pis |
| `<SITE_URL>` | `https://smartcampus.fsa.uliege.be` (public) |

Facts (read-only checks of 2026-12-20):

- **Web server:** Ubuntu 24.04, MySQL 8.0.46 (not MariaDB), PHP 8.3, Python
  3.12, Apache. `<WEBROOT>` is the smartcampus checkout at `858a4f4` (=
  origin/main). The control pages use HTTP Basic Auth (`control/.htaccess`).
- **Bridge:** service `smartcampus-ems-bridge`, runs as `<BRIDGE_USER>` from
  `<BRIDGE_DIR>` (a manual copy, **not** from `<WEBROOT>`), with its own
  `.venv` and `config.yaml` (database and MQTT credentials). Its `bridge.py` and
  `rollup.py` are byte-identical to the imported ones (md5 checked).
- **Rollups:** cron of `<BRIDGE_USER>`, every 15 min:
  `cd <BRIDGE_DIR> && .venv/bin/python rollup.py --incremental`.
- **Migrations:** `<WEBROOT>/.migrations/` holds 32 stamp files, one per
  applied migration, named after the file: `002_booking.sql.done` …
  `032_ems_daily_stats.sql.done`. `EMS/deploy/update_server.sh` (run as
  `<WEB_SSH>` after a `git pull`; it does not pull) lints the PHP, then applies
  any `sql/migrations/*.sql` without a stamp. It passes the database password
  with `-p` on the `mysql` command line; B8 replaces that with an option file.
- **Database size:** `ems_readings` ≈ 21.5 M rows, 3.5 GB; `ems_readings_15m`
  233 MB; `ems_readings_1h` 68 MB; every other table < 5 MB. 19 devices
  (b49: 6, b52: 13), 171 channels. Triggers `ems_readings_ai`/`_au` keep
  `ems_latest` up to date. Event scheduler on.
- **Disk:** `/` (MySQL data) 8.9 GB free of 42 GB; `/home` 94 GB free. Backups
  go to `/home`, never to `/` or `/tmp`.
- **MQTT:** the bridge connects with a new client id at each start (clean
  session): **while it is stopped, telemetry is lost**, not queued. Keep bridge
  stops short.
- **Commands:** a `pending` command more than 10 min overdue is refused
  (`stale`) since 1.0.1. Still, do not queue commands during a maintenance window.
- **Pis:** no git; the assembled tree (core + site `config/`) is pushed by
  `deploy/push_pi.sh` into `<PI_DIR>/EMS/`, excluding `config/config.yaml`,
  `config/*.local.yaml`, `data/`, `.requirements.sha256`; venv
  `<PI_DIR>/.venv`; service `smartcampus-ems` with
  `SMARTCAMPUS_EMS_ROOT=<PI_DIR>/EMS` and `PYTHONPATH=<PI_DIR>/EMS/src`.
  Python 3.11.2 on both (`docs/deployments.md`).

---

## 4–6. Phases A, B and C (finished)

Import, release 1.0.0 and cut-over:
[docs/history/ROADMAP_phases_A-C.md](docs/history/ROADMAP_phases_A-C.md).
Steps named A, B1–B9, N1–N13 or C0 anywhere in this repository are described there.

---

## 7. Phase D — refactoring releases

Why these steps (evidence from the smartcampus history, 2026-12-20):
- Adding the Ambibox (commit `2c86e11`) changed 17 files (collector, config,
  driver base, setpoint hold, `modbus.py`, `monitoring.js`, `sc.py`, docs) and
  later needed a SQL migration; SolarEdge (`23693b0`) changed the collector,
  config, driver base, `monitoring.php`, `monitoring.js` and two migrations.
- The facts of one device live in five places: driver code (channels, units),
  `devices.<site>.yaml` (controls), one SQL migration per device (labels,
  units), `monitoring.js` (92 references to B49/B52 device keys), the overview
  (`ems-overview.js` 40, `overview-api.php` 17).
- `Collector`: 1,016 lines, 31 methods; `_on_command` 188 lines; `__init__` 121.
- The driver interface (11 methods) assumes one device = one IP endpoint; each
  driver opens its own connections and copies `update_endpoint`.
- Meter drivers are register tables written as code.
- Controls are shaped for batteries (charge/discharge modes, SoC, integer setpoints).

**Acceptance criteria of the whole phase** (checked on the house, Phase E):
1. Another unit of a known model: a few lines of site YAML. No code, no SQL
   migration, no JS or PHP change.
2. A new meter model: one register-map file and one recorded register dump.
3. A new device type: one driver file and its fixture test.
4. A new site: configuration only; no site name in the core.

Rules for every step: write the tests that pin today's behaviour **first**,
commit them, then change the code; the pinned tests must pass before and after.
Each step is a release (MINOR unless stated) with its CHANGELOG
production-impact block, deployed by moving the pin (§ 11).

### R0 — the rest of the safety net (PATCH; no production impact)

*Status 2026-12-22:* steps 1–6 done on `main`. Steps 1–4 and 6:
242 tests pass; CI green on Python 3.11–3.14, web, public, mysql and php-api (`bc68b5d`).
The first run (`d21e05d`) had failed on 3.14: a bad `%` in a help text of
`scripts/sc.py`, older than R0 and found by the new `--help` test; fixed.
- **1–2:** 9 fixtures for the 6 drivers in use, captured read-only on both Pis.
  They were taken in the evening: most powers are 0, so signs and scales of
  power are little covered. **To do:** capture again by day, with sun and a car
  charging and, if possible, discharging. `eniris_api` (cloud, not in use) has
  no fixture.
- **3–4:** contract test first, then the `@register` decorator; same 7 types.
- **6:** no server or Pi name left in code (the last one, a comment in
  `server/rollup.py`, went with step 5). Three comments in the reference copies
  under `config/` stay allowlisted.
- **Release 1.0.1** (steps 1–6 together: the bridge is the only production
  behaviour that changes): tagged `v1.0.1` 2026-12-22 (`741a744`, CI green on
  all jobs), pinned in smartcampus (`632e82e`, T-SITE 116 OK) and deployed the
  same day: bridge restarted 20:43:54 CET, `--check` → `identical`, service
  active, 0 errors, both sites' data complete. One real command
  (`script_get`, B52) sent once and `done` within 3 s. The Pis and the web server's copy stay on `v1.0.0` (no change
  for them in this release). Read-only check the same day:
  the server's bridge files are those of `v1.0.0`, session clock UTC, 0 pending
  commands. Local checks: 248 tests, MySQL test, package install, T-HOST,
  T-SITE (116) against this version, all OK.
- **5:** done on `main` 2026-12-22 (decision D9).
  The bridge also stops publishing while the broker is disconnected: paho kept
  each attempt queued (one per 3 s poll) and sent them all at reconnection, so
  the age check alone would not have been enough. Tests written first (5 failed
  before the change); 248 tests pass, plus `tests/test_bridge_sql.py` on a real
  MySQL (mysql job); CI green on all jobs (`fb77b08`). Limits: a scheduled *stop* is refused like any other
  command; a connection lost but not yet noticed can still delay a command
  already marked `sent`. The optional persistent MQTT session is not done.

1. **Register capture tool** `tools/capture_registers.py`: wraps the driver's
   Modbus calls (`smartcampus_ems.modbus.read_holding`, `read_input`, and the
   Sigen read helpers) with a recorder, calls `driver.read()` once, and writes
   `tests/fixtures/registers/<driver type>/<device>-<date>.json`:
   `{"driver": …, "device": {config without ip/mac}, "calls": [{"fn", "unit", "addr", "count", "regs"}], "readings": [[channel, value, unit], …]}`.
   For HTTP drivers (`eniris_api`, `eniris_local`, `solaredge` if HTTP), record
   the responses instead, with tokens and serial numbers removed.
   Run it **read-only** on the Pis, once per device type in use, while the
   collector runs (it is one extra read). Replace serial numbers and anything
   identifying in the recorded registers before committing (public repo); run
   `tools/check_public.py`.
2. `tests/test_driver_replay.py`: for every fixture, build the driver, serve the
   recorded registers (a call not in the fixture fails the test), compare
   `read()` with the recorded readings (floats within 1e-9).
3. `tests/test_driver_contract.py`, for every class in `DRIVER_TYPES`:
   constructor does no I/O (patch `socket.create_connection` to raise);
   `read()` returns a list of `(str, number|None, str)`; channel keys match
   `[a-z0-9_]+`; every mode in `controls()` maps to a command in
   `control_commands()` and `supports()` is true for it; `update_endpoint()`
   returns a bool.
4. Drivers register themselves with a decorator `@register("sma_tripower")`;
   `DRIVER_TYPES` is built from the registry. Test: the set of type names is the
   same 7 as before.
5. **Bridge safety (behaviour change, own PATCH release, decision D9):** a
   `pending` command older than `command_max_age_s` (config, default 600 s,
   `execute_at` counts from its due time) is not sent but set to `failed` with
   result `stale`. Test in `tests/test_bridge_dispatch.py`. Optionally, a fixed
   MQTT client id with a persistent session (QoS 1) so that the broker queues
   telemetry during a bridge restart; test with a fake broker client.
6. **Site names out of the code:** the server and Pi names that B1 allowlisted
   in code (`scripts/sc.py` and `deploy/sync_pi.sh` defaults, comments in
   `server/` and the drivers) become configuration (environment variables with
   no default, or the site's deploy wrapper) or placeholders. Remove their
   lines from `tools/public_allowlist.txt`; `check_public.py --strict` stays
   clean. Production impact: the operator tools need the variable set (say so
   in the CHANGELOG).

### R1 — split the collector (MINOR; edge restart; no DB)

*Status 2026-12-22:*
- **1:** done. `tests/test_collector_characterisation.py` plays 15 scenarios
  through the real `run()` loop on a fake clock (the 7 below, plus refused and
  accepted commands, `_ems` verbs, a lost override file, SSH fallback, silent
  devices with a MAC); 15 golden files recorded from the unsplit collector
  (90 % of `collector.py` covered; 12 of 12 deliberate faults caught; same
  output in 3 time zones).
- **2–3:** done on `main`, not released or deployed. `collector.py` 1,270 → 457
  lines. Difference from the plan: the new modules are mixins that `Collector`
  inherits from, not separate objects behind delegates. The state stays on
  `Collector` (the old tests read it there), so the move could be exact: 36 of
  38 functions have an identical syntax tree; only `__init__` and `_on_command`
  changed, to get under 80 lines. A fourth module, `readings.py`, holds the
  functions shared by the others. Goldens identical, 250 tests, T-SITE (116) OK.
  First CI run (`4b614f3`) failed: one golden held a Python traceback, with the
  path of the recording computer. Tracebacks are now masked; the corrected
  goldens match the collector before and after the split; CI green on all jobs
  (`849cabd`).
- **Release 1.1.0:** tagged 2026-12-22 (CI green) and deployed to both Pis the
  same evening (B49 21:41, B52 21:44 CET), no car charging. After: 0 errors, the
  same number of readings per minute (75 and 100), strategies resumed, operator
  files unchanged. Checks: 250 tests, MySQL test,
  package install, T-SITE (116); both sites' real device files with the network
  blocked, 1.0.0 against 1.1.0: identical output (B49 18 commands, B52 60).
  Dry run on both Pis (read-only): the same 18 files on each, all expected (14
  changed, 4 new), nothing under `config/`; both collectors active, 0 errors
  since the cut-over.

1. **Characterisation tests first**, `tests/test_collector_characterisation.py`:
   a fake site (a meter, a battery with controls, a `burst: true` device), a
   fake transport recording every publish (telemetry, feedback, setpoint
   mirror), a fake clock (patch `time.monotonic`, `time.time`, sleeps). Scenarios:
   1. five normal cycles;
   2. a battery setpoint with expiry: held and re-sent every `setpoint_refresh_s`, released at expiry;
   3. realtime on: burst of 10 s reads for 120 s after a command;
   4. « Mode rapide » (live): full cycle every 5 s for 300 s, readings in the setpoint mirror, not in telemetry;
   5. strategy enabled with one control in `auto`, one `manual`: manual wins;
   6. a device read error: alert raised, other devices still read;
   7. transport disconnected: telemetry spooled, then flushed in order.
   Record the outputs as golden JSON in `tests/golden/collector/` from the
   current code; commit.
2. Split `collector.py` into `scheduler.py` (cadence, bursts, live mode,
   per-device intervals), `command_handler.py` (`_on_command`, override
   patching, `_ems` verbs), `publisher.py` (telemetry, feedback, setpoint
   mirror, spool), keeping `setpoint_hold.py` and `alerts.py`. Pure moves: no
   logic change. `Collector` keeps its public methods as thin delegates (old
   tests use them).
3. Rule: no function longer than 80 lines in these modules
   (`tools/check_sizes.py`, run in CI).

Tests: golden outputs identical; every old test passes.
Production: restart both edge collectors (quiet time).

### R2 — buses separate from drivers (MINOR; edge restart; no DB)

**Status: code done 2026-12-22, deployed 2026-12-23.**
- `buses.py`: `Bus`, `ModbusTcpBus`, `ModbusRtuGatewayBus` (chosen by `bus:`),
  `join_bus`. The devices with the same MAC share a bus even when their `ip:`
  hints differ; two different MACs never do. Each request still opens its own
  connection. The Eniris drivers have a bus of their own until `HttpApiBus`.
- The main loop waits for all the buses, then decides and writes: a setpoint is
  never written during a cycle's reads.
- `interval_s` can only lengthen the cadence; shorter than the poll cycle has no
  effect (warning at startup).
- Tests: `tests/test_buses.py`; T-WIRE `tests/test_driver_requests.py`: same
  bytes as 1.1.0. The R1 goldens are identical, timing included: that test reads
  one device after the other, because threads would share its fake clock.
- Both sites' real device files, network blocked, against 1.1.0: same events.
- **Released 2026-12-23** (`v1.2.0`, branch `release-1.2`), deployed the same day as
  part of 1.3.0. **To do:** the comparison of the cycle times after a day.

1. `src/smartcampus_ems/buses.py`: `ModbusTcpBus(host, port)`,
   `ModbusRtuGatewayBus(host, port)` (one transaction at a time on the RS485
   line behind the gateway), later `S7Bus` and `HttpApiBus` (Phase E). A bus
   owns its connection, lock, timeouts and the IP/MAC follow-up
   (`update_endpoint`, removed from the drivers).
2. Drivers call `self.bus.read_holding(unit, addr, count)` (and the other
   function codes) instead of `modbus.read_holding(ip, …)`.
3. The scheduler runs **one worker thread per bus**; devices on the same bus are
   read one after the other; each device may have `interval_s` in the site YAML
   (default: the poll interval). The bus of a device is derived from
   `(ip, port)` unless the YAML names one (`bus: rs485-1`): existing YAML files
   keep working unchanged.
4. Tests: two devices on one RTU bus never overlap (a fake bus records start and
   end times); devices on different buses are read concurrently (cycle time ≈
   the slowest bus, with sleep-based fakes); `interval_s` respected (fake clock);
   a device that times out delays only its own bus; an endpoint change reaches
   every driver of that bus once; R0 replays identical; R1 goldens identical
   except timing fields (list them in the test).

Production: restart both edge collectors; compare cycle durations in the logs
for a day.

### R3 — one description per device, pages driven by it (MINOR; DB expand; all components)

*Status 2026-12-23:* **R3a and R3b done** (1.3.0). Differences from the plan, and why:
- **1.3.0 stops at R3b.** R3a and R3b only touch the collector. R3c needs a
  migration and a bridge restart: it gets its own release, so that `ems-top`
  does not wait for a night window.
- **R3a:** a limit, a rating or a setpoint in W has the kind `other`, not `power`:
  anything of kind `power` can be ranked and summed. Labels are those already in
  the database. Signs are in French, as shown on the pages, 32 characters at most.
- **R3b:** `role:` also takes a list, and an aggregate can hold a role. One role
  per device was not enough: the SMA is PV and battery, the Sigen battery and
  charger, and the grid of B52 is the sum of two meters. Each driver says which
  channel carries a role, and with which sign (`ROLE_CHANNELS`): site files name
  no channel. A meter in front of a PV inverter counts it negatively.
- **R3b:** a parent must hold a role (else nothing says which channel to
  subtract). Roles stay optional: a site without them runs as before.
- **R3c** (1.4.0): `roles JSON` instead of
  `role VARCHAR(16)`, because of the lists of R3b; each role comes with its channel and
  sign, so R3d can compute flows from the database alone.
- **R3c:** published once per start only: the registry is not read again while running.
  Aggregates and signals are in it too, else their rows would still need SQL.
- **R3c:** the registry wins over the hand-written names in the database (one home for
  each thing). Checked with the two real registries on a copy of the production
  rows: every published channel is described; 13 names, 5 stale addresses, 1 type and 25
  channel labels change; no row is lost. The labels that held a sign convention lose it to the
  new `sign` column, which the strategy editor now shows.
- **R3c:** T-SQL-3 used to expect that production lacks no migration. It now accepts
  new `ems-*` ones only, and T-SQL-4 runs those over the older schema, twice, and checks
  that the rows are intact. Add the name to `production_stamps.txt` once applied.
- **R3d:** the `web:` section has its own file, `web.<site>.yaml`, found by its name: it is
  read by the web server only, so changing a title touches neither the registry nor a
  Pi, and the host adapter did not have to change.
- **R3d:** both campus pages keep explicit formulas instead of the roles. B49 shows a
  *simulated* house and one of its two batteries; B52 reads its battery and its AC
  chargers from two sources each. Roles serve a node without a formula; R3e shows one.
- **R3d:** the script keeps what belongs to no site: two scenes (house, building), six
  kinds of node, two plots. The configuration picks and names; it does not hold coordinates.
- **R3d:** the references are the whole pages as node draws them, not only the `state`
  answers (which T-WEB-6 already compares with the old code, as it does all API
  answers): 26 situations, and all the dashboards.
- **R3e:** everything but the devices is real: collector, MQTT broker, bridge, MySQL, PHP,
  page scripts. A setpoint sent from the page reaches the simulated battery and comes
  back as a figure. The site has a second meter of the same type (criterion 1), and no
  `power:` formula: this is where the roles are shown to draw a page.
- **R3e found** that a repeated command erased the manual setpoints of the other devices,
  on every version so far (CHANGELOG), by asking what a site without an
  `override.sample` entry would do. The house had it until 1.6.0 (2026-12-24).
- **R3d:** the web YAML reader was replaced: dashboards need commas inside quotes. A test
  holds it to PyYAML on every site file.

The largest step. Sub-steps, each committed with its tests:

- **R3a Channel declarations.** Each driver class declares `CHANNELS`: key →
  unit, label, kind (`power`, `energy`, `voltage`, `current`, `frequency`,
  `temperature`, `soc`, `state`, `price`, `other`), sign convention (text, e.g.
  `"+ discharge"`). Test: every channel in the R0 replays is declared, with the
  same unit.
- **R3b Roles in the site YAML.** Per device: `role:` (`grid`, `pv`, `battery`,
  `ev`, `house`, `heatpump`, `circuit`, `signal`), `label:`, and `parent:` for
  circuits (gives the consumption tree). The config loader validates: unknown
  role → error; parent must exist; at most one `grid` per site. Update the
  reference configs here and the real ones in smartcampus (same release).
- **R3c Catalogue.** At start and when the registry changes, the collector
  publishes `smartcampus/<site>/catalogue` (retained JSON: devices with role,
  label, parent and channel specs, plus a hash). The bridge upserts
  `ems_devices` and `ems_channels` from it. Migration
  `sql/mysql/migrations/ems-0100-catalogue.sql` (expand only, idempotent, § 9):
  `ems_devices` + `role VARCHAR(16) NULL`, `parent VARCHAR(40) NULL`,
  `catalogue_hash CHAR(64) NULL`; `ems_channels` + `kind VARCHAR(16) NULL`,
  `sign VARCHAR(32) NULL`, `source ENUM('migration','catalogue') NOT NULL DEFAULT 'migration'`.
  The bridge never deletes a row (old channels keep their history). From then
  on, no per-device SQL migration is needed in a site repository.
  Tests: bridge upsert against the CI MySQL (new device, changed label,
  removed channel kept); T-SQL-1 updated snapshot.
- **R3d Pages from configuration.** The PHP site constants (`EMS_SITES`,
  `OV_CONTROLS`, `OV_DAY_SERIES`, `OV_FAST_CHANNELS`, `OV_BURST_INTERVAL`,
  `OV_INJECTION_COST`) and the overview logos move to a `web:` section of the
  site configuration (read by the host adapter); the flows of the overview are
  computed from roles; `monitoring.js` dashboards come from
  `/api/monitoring.php?action=layout&site=…`. Before changing the JS, save the
  current dashboard objects of `monitoring.js` as golden JSON (run the file in
  node with a stub `document`), and the overview `state` responses for B49 and
  B52 (saved from the T-WEB-5 server at that commit): both must be reproduced
  from the configuration.
  Test T-R3-grep: `grep -rnE "b49|b52|sma_b49|sigen_b52|ambibox_b49|eniris_b52|eem_b52" src web`
  finds nothing (only `config/`, `tests/` may contain site names).
- **R3e A demo site.** `tests/fixtures/sites/demo/`: a meter, a battery, a PV
  inverter with roles, fake drivers. CI runs the collector for a few cycles and
  the PHP pages against it: the overview shows the flows, the monitoring page
  its dashboards. This proves acceptance criteria 1 and 4.

Production (night window, § 11), in this order: 1. database expand migration
(instant: small tables); 2. bridge update (root restart); 3. Pis (collector
publishes the catalogue); 4. web (pin). Rollback in reverse order; the new
columns stay (nullable, ignored by old code).

### R4 — declarative register maps (MINOR; edge restart)

1. `drivers/modbus_map.py`: a generic driver `type: modbus_map`, `map: <name>`,
   reading `src/smartcampus_ems/maps/<name>.yaml`: blocks
   (`fc: holding|input`, `addr`, `count`) and channels (`key`, `block`,
   `offset`, `type`: `u16|s16|u32|s32|f32_lo_hi|f32_hi_lo|sigen_s32|…`,
   `scale`, `unit`, `kind`).
2. EEM-MA371 becomes the first map; the type name `eem_ma371` stays valid
   (alias to the map), so site YAML files do not change.
3. Tests: the EEM-MA371 replay (R0) gives identical readings through the map
   driver; a schema test checks every map (offsets inside their block, every
   channel has a unit and a kind); a second, synthetic meter map with its own
   fixture shows criterion 2.

**Done 2026-12-23.** The format is described in `drivers/modbus_map.py`. Decisions:
- Types are `u16`, `s16`, and `u32`, `s32`, `f32` followed by `_hi_lo` or `_lo_hi` (word
  order). No `sigen_s32`: drivers that also write stay code.
- `eem_ma371` is a type of its own bound to its map, so no site file changes. It keeps
  its file in `drivers/`: `push_pi.sh` refuses to delete code on a Pi.
- A device whose map has an error is left out at start-up, with an error in the journal
  naming the map and the channel; the other devices run.
- A float that is not a number is a missing value. The meter now obeys `timeout_s`.

### R5 — general controls (MINOR; edge restart + web)

1. `ControlInfo.kind`: `power` (today's controls), `switch` (on/off),
   `temperature`, `mode`. Setpoint values become decimal with a unit. Today's
   battery fields (`charge_mode`, `discharge_mode`, `soc_channel`…) become
   options of the `power` kind.
2. `ControlHandle` gets `on()`, `off()`, `set_temperature()`, `set_mode()`;
   existing methods unchanged. PHP `api.php` validates decimals for the
   `temperature` kind; for `power` the JSON `params` stay integers (parity).
3. Tests: every `control:` block of the reference configs parses to the same
   `ControlInfo` as before (golden); the new kinds parse; B5 contract tests
   extended with a decimal setpoint; strategy samples and the smartcampus site
   tests still pass; `override.yaml` round trip for the new kinds.

**Done 2026-12-23.** Decisions:
- The driver says the kind of each control, because the edge computer has the last word;
  the site file repeats it for the web pages. If they differ, the strategy leaves the
  control out, with a warning.
- The words are fixed: `on`/`off`; `temperature` with `temperature_c`, rounded to 0.01 °C.
  Drivers no longer need other words to avoid YAML's reading of `on` and `off` (the
  house's driver does; it may keep them).
- Off is a setpoint, different from a release.
- The page checks the bounds of a temperature; the driver must check its own, as for a power.
- Found on the way: NaN asked by a strategy became the maximum, for powers too. Now an error.
- Checked: B49 and B52 give the same `ControlInfo`, API answers and drawn control pages (7
  situations, requests sent included); the boiler of the demo site goes from the page to
  the device and back in CI. The overview has cards for powers only.

---

## 8. Phase E — the house and other new sites

*Status 2026-12-24:* the house has its private repository, with this one pinned
at 1.7.0. Its LOGO! driver, local transport, SQLite store and status page are now here
(E1), and its repository holds configuration and tools only. Deployed 2026-12-24 09:00,
owner's "go": 3 bases, 14 channels, no gap over the restart, history unchanged, averages
computed for all of it, no error. Rollback: the copy of 1.6.0 kept on its computer.

Seen there, in every version: when « Mode rapide » ends just before a publication is due,
the next one waits for a full interval, so one gap can last up to two minutes. Harmless.

| Step | Content | State |
|---|---|---|
| E1 | `transport: local`, SQLite store with averages, LOGO! driver, read-only status page ([local_site.md](docs/local_site.md)) | done (1.7.0) |
| E2 | control page of the local site, its own (owner's choice of 2026-12-24, not the campus pages) | in 1.8.0; not used by the house yet: it has nothing to control |
| E3 | zone thermostats ([thermostats.md](docs/thermostats.md)) | dry run in 1.9.0; driving the valves waits for E4 and the guard relay |
| E4 | heartbeat output and systemd watchdog | open; needed before a relay is driven |
| E5 | script editor and versions, daily statistics, in SQLite; the view « Vue d'ensemble » comes with the devices, in the house's repository | open |
| E6 | a login, before the pages are opened to the local network | open |

The house (a private site: heat pump, Siemens LOGO! controllers, thermostats,
consumption meters on RS485, part of the B49 equipment) runs everything on one
small computer: no MQTT broker, no MySQL, no PHP. Its configuration lives in its
own private project. Features to add to the core, each switched off by default
on B49/B52, each with its tests:

| Feature | Tests |
|---|---|
| `LocalTransport`: commands from a local SQLite queue instead of MQTT | same command-flow tests as MQTT, run against both transports |
| SQLite store: readings, rollups, alerts, daily stats, commands, script versions; schema in `src/smartcampus_ems/sqlite/` with the same table and column names as MySQL | T-SQL-SQLITE: every SQLite column exists in the MySQL snapshot with a compatible type; rollups give the same numbers as `server/rollup.py` on the same data |
| Pages of the local site, its own, on `ThreadingHTTPServer` with fixed routes (the plan of serving the campus pages from Python was dropped on 2026-12-24) | orders accepted and refused, orders from another web site, page to device and back |
| S7 bus and LOGO! driver | replay of recorded S7 reads; a fake LOGO! for write tests |
| Zone thermostats (hysteresis, minimum on/off times, sensor out of range → zone open) | scenario tests with a fake clock |
| Heartbeat output and systemd watchdog (`sd_notify`) | heartbeat keeps its 60 s period whatever the cycle rate |
| `ems-top`, a live console like htop, reading a snapshot file. **Done 2026-12-23** (1.3.0), decisions below | snapshot JSON contract test; curses rendering on a fake screen |

R2 (buses) comes first: the house needs one thread per RS485 line.

**E1, decisions of 2026-12-24:**
- The schema is in `src/smartcampus_ems/sqlite/`, not `sql/sqlite/`: only `src/` is copied
  to an edge computer, and the EMS creates and completes its databases itself. No migration
  files: a new column is added at the next start, nothing is removed.
- Two files, history and command queue, as the house had: a long write of one does not
  delay the other.
- The averages are computed by the EMS, in a thread, not by a timer: one service less.
- Relays are controls of kind `switch` (`on`, `off`), the words of R5; the house's own
  `engage` and `rest` go. No relay is configured anywhere yet.
- The store and the transport have their own tests, with the cases of the bridge (overdue
  commands, alerts, catalogue), rather than one command-flow test run on both transports.

**E2, decisions of 2026-12-24:**
- The page is off unless the server is started with `--control`, and shows only what has a
  `control:` block: two deliberate steps before anything can be driven from a browser.
- Same registry blocks, mode words and meaning of 0 as the campus pages; the bounds are
  checked by the page and the modes again by the EMS.
- No login while it listens on 127.0.0.1 only; orders need the page's own header and origin,
  and a local host name, so that another web site cannot send one.
- An order for a control under automatic control is refused: the EMS would answer « done »
  and keep the setpoint asleep.

**E3, decisions of 2026-12-24:**
- Dry run first (owner's choice): the module has no way to an output, and refuses a
  configuration that names one, so that nobody believes a valve is driven.
- The owner asked that this repository stay generic, each site's specifics and web interface
  being in the private repositories. So the rooms and their page are in the house's repository;
  this one got the general means, `pages:`. The status and control pages stay here: they
  are filled from the configuration and name nothing.
- Measured and simulated rooms use different channels: no simulated value can end up in the
  history of a real probe.
- An unreadable switch counts as open (reduced), an unknown temperature opens the room.
- Summer, a lost sensor and an open window do not wait for the minimum times.
- Left for the step that drives: forcing a room until an hour, a strategy that shifts a
  setpoint, the zones view of `ems-top`, preheating.

**`ems-top`, decisions of 2026-12-23** (specification: the house's software page, § 9.6):
- Off unless `snapshot_path:` is set, on every site.
- « Mode rapide » is asked through a small file next to the snapshot, not through
  the command queue: the campus Pis have no local queue, and going through the
  server would make a local tool depend on the network. Requests last 30 s and
  are renewed, so a cut SSH connection leaves nothing running fast.
- It asks for « Mode rapide » by default, as specified. That also runs the
  strategy every 5 s, exactly like the switch of the overview page. `--no-fast` or `b`.
- Energy of the day is integrated by the collector from the powers, and restarts
  with it; the column says since when. Meter indexes would be better, later.
- Not done: the zones view and the heartbeat (their features are not in the core
  yet), and keys that change setpoints (read-only at first, as specified).
- Found on the way: on SIGTERM the collector finished its sleep before stopping, up
  to a cycle. Fixed in 1.3.0.

---

## 9. MySQL policy

- **Ownership.** This repository owns the `ems_*` tables: `ems_devices`,
  `ems_channels`, `ems_readings`, `ems_readings_15m`, `ems_readings_1h`,
  `ems_readings_1d`, `ems_latest` (+ triggers `ems_readings_ai`, `ems_readings_au`),
  `ems_commands`, `ems_alerts`, `ems_setpoint`, `ems_scripts`, `ems_daily_stats`.
  Site repositories may add rows (device rows before R3), never columns or tables.
- **Names.** The 11 imported migrations keep their names (the server's stamps
  refer to them). New migrations are named `ems-NNNN-short-name.sql`, NNNN from
  `0100`: unique against the site's `NNN_…` names, which share the stamp folder.
  Never rename or edit a migration once applied anywhere: add a new one.
- **Order.** Core migrations run before site migrations (site rows need core tables).
- **Expand, then contract.** Within a release, only additive changes (new
  table, new nullable column, new index on a small table). Old code must keep
  working with the new schema, so that rolling back the code needs no database
  change. Destructive changes (drop, rename, narrowing a type) only in a later
  release, once no deployed code uses the old form, with the owner's approval.
- **Idempotent.** MySQL 8.0 has no `ADD COLUMN IF NOT EXISTS`. Use:
  ```sql
  SET @n := (SELECT COUNT(*) FROM information_schema.COLUMNS
             WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_devices' AND COLUMN_NAME = 'role');
  SET @q := IF(@n = 0, 'ALTER TABLE ems_devices ADD COLUMN role VARCHAR(16) NULL', 'DO 0');
  PREPARE s FROM @q; EXECUTE s; DEALLOCATE PREPARE s;
  ```
- **Big tables.** Never `ALTER` `ems_readings` or the rollup tables in a
  release: 21.5 M rows / 3.5 GB, while `/` has 8.9 GB free; MySQL would copy the
  table, could fill the disk, and would hold up inserts. If such a change is ever
  needed, it gets its own plan (new table, backfill, swap) and the owner's approval.
- **Triggers.** Any change to how readings are inserted must keep `ems_latest`
  up to date (triggers or equivalent), and test it in CI.
- **Backups before every release with a migration:** the dump without raw
  readings (C0 step 2) just before; the raw-readings dump the day before; both to
  `/home`, verified with `gzip -t`.
- **Credentials** only in option files of mode 600, created for the operation
  and deleted when the shell exits; never on a command line, never in this
  repository. On the Smart Campus server, build `$F` with one of these:
  - *as `<BRIDGE_USER>`* (backups, read-only queries), from the bridge's
    configuration:
    ```bash
    umask 077; F=$(mktemp); trap 'rm -f "$F"' EXIT
    <BRIDGE_DIR>/.venv/bin/python - "$F" <<'PY'
    import sys, yaml
    d = yaml.safe_load(open("<BRIDGE_DIR>/config.yaml"))["db"]
    def q(v):  # option-file value: \ doubled, quoted with " or '
        v = str(v).replace("\\", "\\\\")
        if '"' not in v: return '"%s"' % v
        if "'" not in v: return "'%s'" % v
        sys.exit("a database setting contains both quote characters")
    open(sys.argv[1], "w").write("[client]\nuser=%s\npassword=%s\nhost=%s\n"
                                 % (q(d["user"]), q(d["pass"]), q(d.get("host", "localhost"))))
    PY
    ```
  - *as `<WEB_SSH>`* (migrations, `update_server.sh`), from the site's PHP
    configuration:
    the same code as `EMS/deploy/update_server.sh` (which quotes and escapes
    the values): copy its `php -r '…' "<WEBROOT>/includes/config.php" > "$F"`
    block, after `umask 077; F=$(mktemp); trap 'rm -f "$F"' EXIT`.
  Check: `mysql --defaults-extra-file="$F" -N -e "SELECT 1" smartcampus` → `1`.
  Never print `$F`. `$F` lives as long as its shell: build it and run the
  commands that use it in **one** call (rule 12), for example
  ```bash
  ssh <login> 'bash -s' <<'EOF'
  set -euo pipefail
  umask 077; F=$(mktemp); trap 'rm -f "$F"' EXIT
  …build $F as above…
  mysql --defaults-extra-file="$F" -N smartcampus -e "SELECT 1"
  …the step's queries…
  EOF
  ```
- **Windows.** Any release that stops the bridge or applies a migration is
  deployed in a quiet window: preconditions of C0 step 0, no command queued
  during the window, the bridge stopped as briefly as possible (telemetry is lost
  while it is down, § 3).
- **SQLite (Phase E)** mirrors the MySQL table and column names, so that the
  same queries and the same JSON API work on both.

---

## 10. Test catalogue

| Id | What | Where | When | Step |
|---|---|---|---|---|
| T-PY | core Python tests (167 at the import) | local, CI | every commit | A |
| T-JS | `node --check` of the JavaScript | local, CI | every commit | A |
| T-PUB | `tools/check_public.py --strict`: exit 0 (no FAIL, no WARN outside the allowlist) | local, CI | every commit, before every push | A, B1 |
| T-PKG | `pip install .` in a fresh venv, import outside the repo | CI | every commit | B2 |
| T-PHP | `php -l` on `web/**/*.php` | CI; server (`update_server.sh`) | every commit; every deploy | B2 |
| T-APPLY | `apply.sh` with a fake `mysql`: order, stamps, output lines, exit codes, no `-p` | CI | every commit | B3 |
| T-SQL-1 | migrations on empty MySQL 8.0 reproduce `schema.snapshot.sql`, triggers included | CI | every commit | B3 |
| T-SQL-2 | second run of `apply.sh` applies nothing | CI | every commit | B3 |
| T-SQL-3 | with the production stamps, `--dry-run` applies only new `ems-*` migrations | CI | every commit | B3 |
| T-SQL-4 | those run on the older schema, twice, and keep its rows | CI | every commit | R3c |
| T-WEB-1 | GET endpoints: 200, JSON, no `ok: false`, no `no_db` / `unknown_action` | CI | every commit | B5 |
| T-WEB-2 | POST endpoints queue the right commands, reject bad input (400/403) | CI | every commit | B5 |
| T-WEB-3 | no hooks → `price` null, no `ocpp` key, stats costs null, `unknown_action` | CI | every commit | B5 |
| T-WEB-4 | host declaring `sc_*` without guards (like smartcampus) → every GET 200 and T-WEB-1 checks | CI | every commit | B5 |
| T-WEB-5 | production layout (submodule dir, 16 symlinks, example adapter by default path, smartcampus stubs): GETs, hooks, static files | CI | every commit | B5 |
| T-WEB-6 | parity: import's web code vs this checkout, same stubs and data, `web_snapshot.py pair` strict; files rewritten since are listed in `run.sh` (T-R3-pages covers them) | CI | every commit | B5 |
| T-HOST | `tests/web/check_host_deps.sh` (needs PHP): every require/include in an allowed list, only `sc_config/realtime/db/json`, no `SC_*` / `ov_ocpp_*` | CI | every commit | B4 |
| T-SNAPT | `tests/test_web_snapshot.py`: pair mode, masking, retry, auth and `denied` probes | CI | every commit | B8 |
| T-DEP-1 | `assemble.sh` produces the expected file list | CI | every commit | B6 |
| T-DEP-2 | `check_dry_run.py` (unit test in CI) on the dry run to both Pis: only the expected changes (`--expect`), complete dry run | CI; Pis, read-only | every commit; B6, B6a, C0 step 9 | B6 |
| T-DEP-3 | bridge files identical (`push_server.sh --check`) | server, read-only | B6, C0 step 10 | B6 |
| T-SITE | smartcampus strategy tests (116) against the pinned core | local (smartcampus) | every pin change | B8 |
| T-SC-PHP | smartcampus `php tests/run.php`, in the staging clone | server | every pin change | B8 |
| T-SNAP | staging: `pair` old vs new, 0 differ; production: snapshot before/after, 0 differ (volatile URLs by shape), auth and `denied` probes pass | staging, production | B8, C0, every release with web changes | A, B8 |
| T-CMD | « Mode rapide » round trip `_ems` pending → done | production | C0, every release | C |
| T-FLOW | new readings per site within 2 min; no gap around a window | production, read-only | C0, C+1, every release | C |
| T-REPLAY | driver register replays | CI | every commit | R0 |
| T-DRV | driver contract for every registered type | CI | every commit | R0 |
| T-STALE | stale pending command not sent | CI | every commit | R0 |
| T-CHAR | collector characterisation goldens | CI | every commit | R1 |
| T-WIRE | exact bytes each driver sends, against the 1.1.0 recording | CI | every commit | R2 |
| T-BUS | bus serialisation, concurrency, intervals, timeouts, endpoints | CI | every commit | R2 |
| T-TOP | `ems-top`: snapshot format, fast-mode requests, screens, keys, prompt stop | CI | every commit | E |
| T-CAT | channel declarations, roles validation, catalogue: content, upsert on MySQL | CI | every commit | R3 |
| T-R3-pages | the overview (26 situations) and monitoring pages of B49 and B52, drawn in node, same as the 2026-12-23 references | local, CI | every commit | R3d |
| T-R3-web | `web.<site>.yaml`: reader same as PyYAML, formulas, error messages, powers from roles, every named device, channel and control exists | local, CI | every commit | R3d |
| T-R3-grep | no site name in `src/` or `web/` | local, CI | every commit | R3 |
| T-DEMO | demo site end to end: simulated devices, collector, broker, bridge, MySQL, PHP, drawn pages, a setpoint and back | CI | every commit | R3 |
| T-LOCAL | a site on one computer: store, averages, queue, transport; then the real processes on a fake LOGO!, without the MQTT library | local, CI | every commit | E1 |
| T-LOCAL-CTRL | orders from the local page: accepted, refused, from another web site, page to simulated device and back | local, CI | every commit | E2 |
| T-SQL-SQLITE | every SQLite column exists in the MySQL snapshot with a compatible type | local, CI | every commit | E1 |
| T-ROLLUP | averages of a local site same as `server/rollup.py` on the same readings | CI (MySQL) | every commit | E1 |
| T-LOGO | LOGO! driver on a fake LOGO!, with values real bases answered | local, CI | every commit | E1 |
| T-MAP | register maps: replay identical, schema valid | CI | every commit | R4 |
| T-CTRL | control kinds: old blocks unchanged, new kinds, decimals end to end | CI | every commit | R5 |

---

## 11. Releases and versions

- **Versions:** `vMAJOR.MINOR.PATCH`. MAJOR: a contract of § 2.3 changes and
  sites must change. MINOR: new feature or refactoring with a production impact.
  PATCH: fixes. Tags are annotated (`git tag -a`) and pushed with the owner's approval.
- **CHANGELOG:** every release has a "Production impact" block: database
  migrations (names), edge restart (yes/no), bridge update (yes/no; root restart),
  web change (yes/no), site changes required (list).
- **Upgrading a site (smartcampus):** on a branch, move the pin
  (`git -C EMS/core fetch --tags && git -C EMS/core checkout vX.Y.Z && git add EMS/core`), apply the site
  changes the CHANGELOG lists, run T-SITE, run the staging test (B8) if the web
  changed, merge, deploy in a window if the release touches the database, the
  bridge or the edge (C0 steps 0–2 and 4–11 apply). Rollback: move the pin back
  (database: nothing to undo, § 9).
- **Fixes while in production:** made here, released as a PATCH, pinned in
  smartcampus. Never edit files under `smartcampus/EMS/core/`.
- **Contributors:** anyone who changed the EMS in smartcampus needs write access
  here (owner) and must know that, after the cut-over, smartcampus's `EMS/`
  holds only site files.

---

## 12. Decisions for the owner

Status as of 2026-12-22. "Open" decisions are asked, never guessed (rule 8).

| Id | Decision | Needed by |
|---|---|---|
| D1 | Publish the devices' private IP and MAC addresses (recommended), or remove them from the files that do not run in production (B1 step 3). **Decided:** publish (B1) | B1, before the first push |
| D2 | Source and licence of the household profile; keep or replace. **Decided:** keep, UCI dataset, CC BY 4.0, attributed in `config/profiles/README.md` (B1) | B1 |
| D3 | Rotate the control-page password (recommended: it equals the server name and is in smartcampus's history). **Decided 2026-12-22:** keep it for now | B1 |
| D4 | Cut-over date and freeze date; cut over with 1.0.0 (recommended) or with a later tag. **Open** (N8) | B7 |
| D5 | Redeploy the Pis at the cut-over (brings the timer fix `62a1f74`; needs B6a first) or at the next release. **Decided 2026-12-22:** at the cut-over | C0 step 9 |
| D6 | Keep the package name `smartcampus_ems` (recommended: no churn). **Decided:** keep (B2) | B2 |
| D7 | Supported Python versions, after B2 step 1. **Decided:** 3.11–3.14 (B2) | B2 |
| D8 | Branch protection on `main`, required CI, who reviews. **Open** (GitHub settings, owner) | B2 |
| D9 | Bridge: refuse stale commands (recommended) and persistent MQTT session. **Decided 2026-12-22:** refuse commands more than 10 minutes overdue. Persistent session (optional): **open** | R0 |
| D10 | Bring both Pis to smartcampus `main` with the old tooling (B6a), before the freeze. **Decided 2026-12-22:** yes; the `*.bak-20261215` file on B52 may be deleted; the executor picks a quiet window and asks the owner's "go" that day | B6a |
| D11 | This repository must stay generic (owner, 2026-12-24). Still tied to B49 and B52 on that day, and where to move it: the site files in `config/` (tests to be rewritten on the demo site), the device tables of `scripts/sc.py`, the project name, logo and site names in the pages of `web/`, the default broker name in `config.py`, site history in `docs/`, comments and this file. **Open:** what to move, and when | before a third site |
