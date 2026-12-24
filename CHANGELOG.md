# Changelog

Every release lists its production impact ([docs/releasing.md](docs/releasing.md)): database
migrations, edge restart, bridge update, web change, site changes required.

## Unreleased

Documentation only.

- ROADMAP.md is finished and removed. What lasts is in [docs/architecture.md](docs/architecture.md) (contracts, choices,
  limits, open points), [docs/releasing.md](docs/releasing.md) (production, releases, database) and
  [tests/README.md](tests/README.md). The step numbers of older entries (R3c, B8, D9…) were those of that file.
- `tools/test.sh` also checks the size of the functions, as CI does.

## 2.2.1 — 2026-12-24

### Fixed
- Page « Jours »: an input without a probe, which gives a false reading now and then, no longer gets a
  chart. Channels without a single day of one hour of readings are only named under the charts.

### Production impact
- As 2.2.0, which was not installed anywhere.

## 2.2.0 — 2026-12-24

What a site on one computer lacked before it drives anything. Everything is off until configured, except
the page « Jours ».

### Added
- **Heartbeat for a guard relay**: `heartbeat: <output>` in the options of a LOGO! toggles that output
  every minute, only while the full cycles succeed. A relay that watches it takes over when the EMS
  stops deciding. Shown in `ems-top`, with an alert when it fails ([docs/heartbeat.md](docs/heartbeat.md)).
- **Login on the pages of a local site**: accounts made on the command line; orders need one as soon as
  there is an account, and always from a public name listed under `web: names:`. Reading stays open.
  Such a name could give no order before ([docs/local_site.md](docs/local_site.md), "Login").
- **systemd watchdog**: with `WatchdogSec=` in the unit, systemd restarts an EMS whose main loop is
  stuck. Without it, nothing changes.
- **Strategy page of a local site**: editor, versions, state and journal of the script, behind a login
  ([docs/local_site.md](docs/local_site.md), "The strategy page").
- **Figures per day of a local site**: mean, minimum, maximum, energy; page « Jours ».

### Changed
- On a phone, the table of readings of a local site scrolls sideways instead of being cut.
- `jours` and `strategie` can no longer name a page or a folder of a site.

### Production impact
- Site with `transport: local`: update, then restart the EMS and the pages. The first start computes
  the past days. Two tables are added to the SQLite files by themselves; an older version ignores them.
- B49, B52, web server, bridge, MySQL: nothing to do. The collector behaves as before
  without `heartbeat:` and `WatchdogSec=`.
- Site changes: none.

## 2.1.0 — 2026-12-24

### Added
- **A folder of the site on the local pages**: `pages:` in `config.yaml` also takes
  `{ folder: docs, title: Documentation }`: the files of `pages/docs/` at `/docs/`, with a link in the menu
  ([docs/local_site.md](docs/local_site.md)). `file:` entries are unchanged.
- The local pages ask search engines not to list them (`X-Robots-Tag`), should a proxy publish them.

### Production impact
- Only a site with `transport: local`: update, then restart the pages. Nothing for B49, B52, the web
  server, the bridge or the database.

## 2.0.0 — 2026-12-24

Nothing of the campus is left outside the tests. No device is driven differently. 2.0.0 because a
site with web pages must bring its mark (below).

### Changed
- **`sc.py` reads the site's registry** instead of tables of the B49 and B52 devices: any site can
  use it. `status` shows every value the EMS last read (`ems-top`) instead of asking two devices.
  Where several devices know a command and none is a battery, it lists them instead of choosing
  (before: the first DC charger of B52). Setting something needs the packages of
  `requirements.txt` on the operator's computer; `status`, `show`, `template`, `clear` do not.
- **Pages without a project name**: neutral titles; the tab icon and the link home of the overview
  are `/assets/img/site_mark.svg`, supplied by the host; the host's `site.js` may complete the
  texts. The banner of the control page is hidden for a site without `warning:`, and begins with
  « Attention » instead of « Conflit Eniris ».
- Defaults and samples name no server: `mqtt.host` is `localhost` when absent;
  `install_mosquitto.sh` needs `BROKER_HOST`; `web_snapshot.py` needs `--urls`.
- `deploy/assemble.sh` adds the `scripts/` of a site to those of the core.

### Moved
- To the repository of the campus: `scripts/sma.py`, `ambibox.py`, `autel.py`, the tests of the
  B49 and B52 registries, the list of URLs, `docs/history/`, `docs/deployments.md`, the production
  facts and deployment records.
- The B49 and B52 example files: from `config/` to `tests/fixtures/sites/campus/config/`.

### Production impact
- DB migrations: none. Bridge: none.
- Edge: nothing changes in what the collector does; installed at the next deployment.
- Web: yes, texts only (above).
- **Site changes (campus):** `assets/img/site_mark.svg`; `EMS/scripts/` with its three tools;
  optional texts in `site.js`. A site without web pages: none.

## 1.9.0 — 2026-12-24

### Added
- **Room thermostats, in dry run**: a `thermostats:` block in the device registry makes the EMS
  work out, record and show what each room would ask for. Nothing is driven, and a room that names
  an output is refused. Rooms without a probe can be simulated.
  [docs/thermostats.md](docs/thermostats.md).
- **Pages of the site**: a local site brings its own pages in `pages/`, listed under `pages:` in
  `config.yaml`. The page of the rooms is such a page: none is in this repository.

### Production impact
- DB migrations: none. Bridge: none. Web: none. Site changes: none.
- Edge: nothing for a site without `thermostats:` or `pages:` (B49, B52).

## 1.8.0 — 2026-12-24

### Added
- **Control page for a site on one computer**: `python -m smartcampus_ems.status_page --control`
  adds the page « Commande »: powers, switches, temperatures and modes, held for a time or until
  further notice, now or planned, given back, automatic or manual, with the list of the orders.
  Off by default. [docs/local_site.md](docs/local_site.md).

### Changed
- The status page shows whole watts and percents without a decimal.

### Production impact
- DB migrations: none. Bridge: none. Web: none. Site changes: none.
- Edge: nothing for B49 and B52. The house stays read-only until its service is started with
  `--control` and a device has a `control:` block.

## 1.7.0 — 2026-12-24

### Added
- **A site on one computer**: `transport: local` in `config.yaml` keeps readings, averages
  (15 min, 1 h, 1 day), alerts, names and the command queue in SQLite files, without broker,
  server or `paho-mqtt`. The default stays `mqtt`. [docs/local_site.md](docs/local_site.md).
- Read-only **status page** for such a site: `python -m smartcampus_ems.status_page`.
- Device type **`logo_s7`**: Siemens LOGO! 8 over S7; RTD temperatures, digital inputs, and
  the relays listed in `outputs` as controls of kind `switch`.

### Production impact
- DB migrations: none. Bridge: none. Web: none. Site changes: none.
- Edge: nothing changes for a site without `transport:`; no need to update B49 and B52 for this.
- The house: replaces its own start-up module, driver, storage and page. Its databases are
  kept and completed at the first start. The modes of a relay are `on` and `off`.

## 1.6.1 — 2026-12-24

### Changed
- **`ems-top` opens on every value the EMS reads** (view `canaux`, now key `1`) instead of the
  consumers or the powers (keys `2` and `3`, or `--view`). When the list is longer than the
  screen, the bottom rule says which lines are shown.

### Production impact
- DB migrations: none. Bridge: none. Web: none. Site changes: none.
- Edge: update both Pis for the new console; the collector itself does not change.

## 1.6.0 — 2026-12-23

### Added
- **Register maps**: a Modbus device that is only read is described in
  `src/smartcampus_ems/maps/<name>.yaml` (blocks, addresses, types, units) and used with
  `type: modbus_map`, `map: <name>`; no code. The EEM-MA371 meter is the first; its type
  `eem_ma371` stays, and it sends the same requests and gives the same readings.
- **Controls that are not a power**: `kind: switch` (on, off), `temperature` (°C, decimals)
  and `mode` (a choice). From the control page, its planning, `data/override.yaml` and the
  strategy (`on()`, `off()`, `set_temperature()`, `set_mode()`) to the driver.
  [docs/ems_control.md](docs/ems_control.md). No device of B49 or B52 uses them yet.

### Changed
- The EEM-MA371 obeys `timeout_s` of its site file, like the other devices.
- A Modbus float that is not a number is a missing value for the EEM-MA371.

### Fixed
- **A strategy that asked for NaN got the maximum**: `charge(float("nan"))` charged at full
  power, without a message. It is now a script error. Present in every version so far.
- A bare `mode: on` or `mode: off` in `data/override.yaml`, which YAML reads as true or
  false, is understood.

### Production impact
- DB migrations: none. Bridge: none.
- Edge: update and restart both Pis (same requests to the devices).
- Web: update; the pages and API answers of B49 and B52 are the same.
- Site changes: none.

## 1.5.0 — 2026-12-23

### Added
- `web.<site>.yaml`: what the web pages of a site show: titles, the overview (nodes,
  formulas, controls, plot, logos), the monitoring dashboards, the batteries with daily
  statistics. [docs/web_config.md](docs/web_config.md). A node of the overview without a
  formula takes its power from the roles of the registry.
- `overview-api.php?action=layout` and `/api/monitoring.php?action=layout[&site=…]`.
- A demo site (`tests/fixtures/sites/demo/`): simulated devices, three configuration
  files. CI runs it from the devices to the drawn pages, setpoint included.

### Changed
- No site or device of B49 and B52 is named in the code any more. Their pages are drawn
  as before (26 situations of the overview, all dashboards, all API answers compared).
- A `config.yaml` without `site:` stops the collector with a message. It used to publish
  as `b49`.

### Fixed
- **A setpoint or a release sent twice erased the manual setpoints of all the other
  devices of the site.** When a command changed nothing in `data/override.yaml`, the
  collector took the device's block for missing and started the file again from its
  template. Present in every version so far.
- A command for a device without a block (deleted by hand, or not in
  `override.sample.<site>.yaml`) had the same effect, and in the second case was
  answered "done" without being applied. The block is now added at the end of the file.
- Overview: a node without `href` or `title` showed « undefined » and an arrow to nowhere.
- The YAML reader of the web pages kept the quotes of a value followed by a comment, and
  cut a quoted text at its commas inside `{…}`. No current site file was affected.

### Production impact
- DB migrations: none. Bridge: none.
- Edge: update and restart both Pis, for the fix of the lost setpoints. Check first that
  `config.yaml` has `site:`.
- Web: update, **with the site change below in the same pull**. Pages open during the
  update go on working until they are reloaded.
- Site changes required: add `web.b49.yaml` and `web.b52.yaml` to the site configuration.
  Without them the overview pages say that they are not configured and the monitoring
  menu is empty; the control pages work.
- The before/after snapshot shows differences in the HTML, JavaScript and CSS files, and in no
  API answer.

## 1.4.0 — 2026-12-23

### Added
- The device catalogue: at start, each collector publishes its devices (role, label,
  parent) and channels (label, unit, kind, sign) on `smartcampus/<site>/catalogue`,
  retained. The bridge stores it in `ems_devices` and `ems_channels` and never deletes
  a row. A new device no longer needs a SQL migration in the site repository.
- The strategy editor shows the sign convention of a channel next to its unit.

### Production impact
- DB migrations: `ems-0100-catalogue.sql` (six new columns on two small tables; older
  code works with them).
- Bridge: update and restart (as root), after the migration. Without the migration it
  runs as before and logs one warning.
- Edge: restart both collectors.
- Web: update. The device names and channel labels shown by the monitoring API and the
  strategy editor become those of the site registry and the drivers.
- Site changes required: none. Device rows in site migrations are no longer needed.
- Order: migration, web, bridge, edge. Rollback in reverse; the columns stay, and so do
  the new names (the old ones are in the site migrations and the dump).

## 1.3.0 — 2026-12-23

### Added
- `ems-top`, a live console in the terminal, and the snapshot file it reads
  (`snapshot_path:`, off by default). While open it asks for « Mode rapide ».
  [docs/ems_top.md](docs/ems_top.md).
- Every driver declares its channels: unit, label, kind and sign convention
  (`CHANNELS`, `channels.py`). Same readings as before; only `ems-top` uses it so far.
- `role:` and `parent:` in the site registry (devices and aggregates), optional:
  `ems-top` shows the balance of the site and the tree of its meters.

### Fixed
- The collector stops at once on SIGTERM. It used to finish its sleep first, up to a
  whole cycle: every restart could take a minute.

### Production impact
- DB migrations: none. Bridge: none. Web: none. Site changes required: none
  (`role:` is optional; an older collector and the web pages ignore it).
- Edge: restart both collectors. The update links `/usr/local/bin/ems-top`; the
  command says so when `snapshot_path:` is not set.
- Rollback: push the previous version with `deploy/push_pi.sh`. A site file with
  `role:` or `snapshot_path:` can stay as it is.

## 1.2.0 — 2026-12-23

### Added
- Buses (`buses.py`): the devices of one address (or of one RS485 line named
  with `bus:`) share a bus, which sends one request at a time and follows the
  gateway's MAC → IP changes for all of them. Drivers no longer hold an address.
- `interval_s:` per device in the site file: read a slow or fragile device less
  often than every cycle. Between two reads its channels are not published
  again; aggregates and alerts use the last reading. It cannot be shorter than
  the poll cycle.
- Journal: the buses at startup, and an hourly line with the read times (with
  what they would be one bus after the other).
- T-WIRE: the exact bytes every driver sends, recorded with 1.1.0.

### Changed
- The buses are read in parallel (one worker per bus); the devices of one bus
  stay one after the other. A cycle lasts as long as the slowest bus, and a
  device that times out delays only its own bus. The strategy, the setpoints and
  the publication still wait for all the reads, as before.
- After an address change the journal has one ARP line per bus, with all its
  devices, instead of one per device.
- The version is written once, in `smartcampus_ems.__version__`.

### Fixed
- `deploy/install_pi.sh` stopped on a new Pi: it copied an override template that
  does not exist. The collector creates the file at its first start.

### Removed
- `deploy/sync_pi.sh` (use `assemble.sh` and `push_pi.sh`) and the import and
  upstream tools of the move out of smartcampus, finished on 2026-12-22.

### Production impact
- DB migrations: none. Bridge: none. Web: none. Site changes required: none
  (existing site files keep working; `bus:` and `interval_s:` are optional).
- Edge: restart both collectors, in a quiet period. Several devices are now
  asked at the same moment. For a day, compare the hourly "Device reads" lines
  and the number of read errors with the days before.
- Rollback: push the previous version with `deploy/push_pi.sh`.

## 1.1.0 — 2026-12-22

### Added
- Characterisation tests of the collector (T-CHAR): 15 scenarios on a fake
  clock, compared with golden files recorded before the split.
- `tools/check_sizes.py` (CI): no function over 80 lines in the collector modules.

### Changed
- `collector.py` (1,270 lines) is split into `scheduler.py`,
  `command_handler.py`, `publisher.py` and `readings.py`; `Collector` inherits
  from the first three. No behaviour change: functions moved as they were,
  except `__init__` and `_on_command`, cut into shorter ones.

### Production impact
- DB migrations: none. Bridge: none. Web: none.
- Edge: restart both collectors, in a quiet period. Log lines carry the new
  module names (`[smartcampus_ems.scheduler]`…): adapt any journal filter on
  `smartcampus_ems.collector`.
- Pis still on 1.0.0 also get the 1.0.1 change to the drivers (`@register`, no
  behaviour change).
- Site changes required: none.
- To deploy: pin `v1.1.0` in the site repository and run its strategy tests; dry
  run; then one Pi at a time with `deploy/push_pi.sh` (restarts the collector).
  After each: service active, no new error in the journal, fresh readings with
  the usual number of channels, `override.yaml` unchanged.
- Rollback: assemble and push the previous version the same way.

## 1.0.1 — 2026-12-22

### Added
- `tools/capture_registers.py`: records what one `driver.read()` exchanges with
  a real device (read-only: Modbus writes and HTTP methods other than GET are
  refused) as a scrubbed test fixture.
- Fixtures of the 6 drivers in use, and tests: register replay (T-REPLAY),
  driver contract for every registered type (T-DRV).

### Changed
- **Bridge, behaviour change (D9):** a pending command more than
  `bridge.command_max_age_s` (default 600 s) overdue is no longer sent; it is
  closed as `failed` with result `stale`. A scheduled command counts from its
  due time. This includes scheduled stops.
- Drivers register themselves with `@register("<type>")`; same 7 types.
- `scripts/sc.py` and `deploy/sync_pi.sh` no longer default to the B49 Pi: they
  stop with a message when `SC_PI` is not set.
- `server/smartcampus-ems-bridge.service` is a template;
  `server/install_bridge.sh` fills in the user and the directory, and refuses
  to run the bridge as root.

### Fixed
- Bridge: during a broker outage a pending command was queued again at every
  poll (3 s) and all copies were sent at reconnection; it now stays pending and
  is sent once.
- `server/install_bridge.sh` stopped at step 3 on a new installation: it
  compiled `ems_command.py`, which is not in this repository.
- `scripts/sc.py`: a bad `%` in a help text crashed every command on Python
  3.14, and `sc.py limit --help` on older versions.

### Production impact
- DB migrations: none. Web: none.
- Bridge: `bridge.py` changed, restart as root needed; `rollup.py`: comment
  only. Until both are deployed, `push_server.sh --check` reports a difference.
  `config.yaml` needs no change (default 600 s).
- To deploy: pin `v1.0.1` in the site repository and run its strategy tests;
  `deploy/push_server.sh <SERVER> <BRIDGE_DIR>` (keeps a dated `.bak`); restart
  the bridge as root; `--check` → `identical`, service active, fresh telemetry,
  one command `done`. Pending commands already more than 10 minutes overdue are
  refused at the restart: look at the queue first.
- Rollback: copy the `.bak` files back, restart the bridge.
- Edge: no behaviour change; restart only when the Pis are next deployed.
- Site changes required: none. Operators must set `SC_PI` to use `sc.py`.

## 1.0.0 — 2026-12-22

### Added
- Import of the generic EMS from the private smartcampus repository at commit
  `858a4f43b2bf` (2026-12-20): collector, drivers, strategy runtime, bridge,
  rollups, web pages and their PHP API, the EMS schema migrations, generic
  documentation, and reference copies of the B49/B52 site files for the tests.
  115 files; `tools/import_manifest.tsv` lists each one with its source and
  checksum. Two documents were redacted (control-page credentials).
- Tools: `import_from_smartcampus.py`, `check_upstream.sh`, `check_public.py`
  (with `--strict`: fails on any WARN outside `tools/public_allowlist.txt`),
  `web_snapshot.py` (shape comparison tolerates `null` values and empty lists),
  `test.sh`.
- ROADMAP.md: the plan up to the cut-over and the refactoring releases,
  corrected after an independent review against both repositories.
- `tools/web_snapshot.py pair <A> <B> <out>`: strict side-by-side comparison
  of two servers on the same data (staging, B8): identical bodies after
  masking the clock fields, 3 rounds against readings that land between two
  requests, the differing bodies kept. New probes in the URL list: login
  variants (`status401`), source and host files that must never be served
  (`denied`: 403 or 404), `action=stats` and `action=ocpp_series`.
- CI parity test (T-WEB-6): the import's web code against this checkout in
  smartcampus's production layout (T-WEB-5: `EMS/core`, the symlinks, the
  example host adapter found by its default path), both on stubs of the
  smartcampus files (`tests/web/make_docroots.sh`, `tests/web/sc_stub/`).
- Tests for the snapshot tool and the port tool.

### Changed
- `.gitignore`: test files in sub-folders of `tests/` are no longer ignored;
  `snap/` (web snapshots) is ignored.
- `tools/web_snapshot.py take` refuses to run without `EMS_WEB_AUTH` (exit 2;
  `EMS_WEB_NO_AUTH=1` for a server without login), and fails (exit 1) when a
  protected page answers 401 with the given credentials. Before, it only
  warned: a before/after pair taken without credentials recorded 401
  everywhere and compared as identical.
- **Collector (edge):** `override.py` and `setpoint_hold.py` no longer use
  `0.0` as "never read" for their monotonic timers (`62a1f74`). On a Pi booted
  less than 30 s before the collector started, `override.yaml` was not read and
  newly activated set-point holds were not refreshed until 30 s of uptime;
  they now apply at once. No other behaviour change.
- `deploy/update.sh` (Pi): no longer copies `config/override.sample.yaml`,
  which does not exist, when `data/override.yaml` is absent (the script
  stopped before the restart); the collector creates that file itself.
- `deploy/check_dry_run.py`: reads the push format of rsync (`<f…`; it parsed
  the receive format and refused every real change), requires the end line of
  `push_pi.sh --dry-run` (an empty or cut output passed before), and has two
  modes: `parity` (only `--expect` paths, the new deploy scripts and `.md`
  files may change) and `deploy` (only protected deletions are refused).
- `deploy/push_pi.sh`: a real push first checks its own dry run (`deploy`
  mode) and copies nothing if it is refused; a dry run that fails says so.
- `sql/mysql/apply.sh`: refuses a missing stamp directory instead of treating
  every migration as new, and a missing or unreadable migrations directory;
  warns when there is no `*.sql` file.
- `tools/port_upstream.py`: handles binary files, deletions, renames, merge
  commits, non-UTF-8 content and hostile git settings; refuses edits of
  applied migrations; flags new upstream files next to imported ones; one
  line per file with a fixed prefix, a summary, `--dry-run`.
- PHP tests: T-HOST fails without PHP and checks every require/include, every
  `sc_*` call and smartcampus constant; T-WEB-1 checks content (no
  `ok: false`, no `no_db`); the planned goldens are dropped (time-relative
  fixtures); CI lints `examples/` and `tests/web/` too.

### Fixed
- `tools/web_snapshot.py compare` dropped the login check of a URL listed
  twice (`status401` and `exact`): records are now keyed by mode and path.
- `tools/web_snapshot.py pair` fetches A and B in parallel with a 90 s timeout
  so slow endpoints with live `ts` fields (e.g. `ocpp_latest`) do not drift
  apart or time out.

### Production impact
- DB migrations: none.
- Edge: the timer fix `62a1f74` and `update.sh`, applied when the Pis are
  deployed (D5; restart ~10 s). Three runtime files differ from smartcampus
  `main` (`src/smartcampus_ems/override.py`,
  `src/smartcampus_ems/setpoint_hold.py`, `deploy/update.sh`).
- Bridge: identical, no restart.
- Web: files served from the submodule through symlinks, same URLs and
  responses (T-WEB-6, staging `pair`: 38/38 identical).
- Site changes required: smartcampus branch `ems-split`.
