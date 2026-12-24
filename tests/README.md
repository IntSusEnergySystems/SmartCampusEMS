# Tests

`tools/test.sh` runs everything that needs no server (about a minute). CI adds PHP, MySQL 8.0, a package install and
Python 3.11 to 3.14. The names below appear in the tests and in CI.

**Rules.** Write the test that pins today's behaviour first, then change the code. Never weaken a test to
make it pass. The references in `golden/` and `fixtures/registers/` are recorded, not written by hand:
before recording one again, explain each difference.

| Name | What it guarantees | Where |
|---|---|---|
| T-PUB | nothing secret or private is published | `tools/check_public.py --strict` |
| T-PKG | the package installs and imports outside the repository | CI |
| **Collector and drivers** | | |
| T-CHAR | what the collector does second by second, 15 scenarios on a fake clock | `test_collector_characterisation.py` |
| T-REPLAY | recorded registers give the recorded readings | `test_driver_replay.py` |
| T-DRV | every driver respects the interface; no network in its constructor | `test_driver_contract.py` |
| T-WIRE | the exact bytes each driver sends | `test_driver_requests.py` |
| T-BUS | one request at a time per bus, buses in parallel, intervals, timeouts, address changes | `test_buses.py` |
| T-MAP | register maps are valid | `test_modbus_map.py` |
| T-CTRL | the kinds of controls, decimals end to end | `test_controls.py`, `web/test_demo.py` |
| T-CAT | channels declared, roles valid, catalogue published and stored | `test_catalogue.py`, `test_roles.py`, `test_bridge_sql.py` |
| T-TOP | `ems-top`: snapshot file, screens, keys | `test_snapshot.py`, `test_ems_top.py` |
| T-BEAT | heartbeat at any cadence, stops when cycles fail; watchdog | `test_heartbeat.py` |
| T-THERMO | thermostats, scenarios on a fake clock | `test_thermostats.py` |
| **A site on one computer** | | |
| T-LOCAL | store, averages, queue; then the real processes on a fake LOGO!, without the MQTT library | `test_local_store.py`, `test_local_site.py` |
| T-LOCAL-CTRL, T-LOGIN, T-LOCAL-SCRIPT | who may give an order, or see and change the strategy, and from where | `test_local_control.py`, `test_local_auth.py`, `test_local_scripts.py` |
| T-DAYS | figures per day: energy, holes, days of 23 and 25 h | `test_local_store.py` |
| T-ROLLUP | same averages as the server on the same readings | `test_bridge_sql.py` (MySQL) |
| T-SQL-SQLITE | every SQLite column exists in MySQL with a compatible type | `test_local_store.py` |
| T-LOGO | the LOGO! driver, with values real bases answered | `test_logo_s7.py` |
| **Server and database** | | |
| T-STALE | an overdue command is not sent | `test_bridge_dispatch.py`, `test_bridge_sql.py` |
| T-APPLY | the migration runner: order, stamps, exit codes, no password on the command line | `sql/mysql/test_apply.sh` |
| T-SQL-1 to 4 | migrations give the recorded schema; a second run does nothing; only new `ems-*` ones are pending in production; those keep the rows and can run twice | `sql/mysql/ci_schema_check.sh` |
| T-DEP | the assembled tree, and what a dry run may show | `test_assemble.py`, `test_check_dry_run.py` |
| **Web pages** | | |
| T-HOST | the pages reach the host only through its adapter | `web/check_host_deps.sh` |
| T-WEB-1 to 5 | API answers, bad input refused, no hooks, a host with its own helpers, the production layout | `web/test_api.py` |
| T-WEB-6 | same answers as the first version of the code, except the files listed in `web/run.sh` | `web/run.sh` |
| T-R3-pages, T-R3-web | the pages drawn from the configuration are the recorded ones; `web.<site>.yaml` is read as PyYAML reads it | `test_web_pages.py`, `test_web_config.py` |
| T-R3-grep | no site or device name in `src/` or `web/` | `test_web_config.py` |
| T-SNAPT | the tool that compares a website before and after | `test_web_snapshot.py` |
| T-DEMO | a whole site from simulated devices to drawn pages, a setpoint and back | `web/test_demo.py` |

A site tests its registry and strategies against the core it pins, in its own repository.

**Known gap.** The register fixtures were recorded in the evening, with most powers at 0. The cloud driver
`eniris_api` has none, and cannot be recorded (it needs POST). To record another:
`tools/capture_registers.py` (reads only); check that no serial number is left.
