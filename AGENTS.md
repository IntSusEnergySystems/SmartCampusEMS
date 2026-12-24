# Working on SmartCampusEMS

[README.md](README.md) says what it is and where things are;
[docs/architecture.md](docs/architecture.md) gives the contracts, the reasons and the open points.

## Rules

1. **This repository is public.** No password, key, host name, SSH alias or user
   name, not even in a comment: write `<PLACEHOLDERS>` ([list](docs/releasing.md)). `tools/test.sh`
   checks it; run it before every push.
2. **Production is off limits** (two edge Pis, web/database server) unless the
   owner says "go" for that action in the conversation. Read-only checks are fine.
3. **One home for each thing.** Generic code here; device registries, strategies
   and host names in the site repositories, which pin a release of this one as
   the submodule `EMS/core`. Never edit files under a site's `EMS/core/`.
4. The B49/B52 files in `tests/fixtures/sites/campus/` are copies for the tests, not what
   runs. Elsewhere, no file of this repository depends on a site.
5. A behaviour change comes with a test and a CHANGELOG line under "Unreleased",
   with its production impact. Never weaken a test to make it pass.

## Commands

```bash
tools/test.sh                                              # everything that runs locally, ~1 min
PYTHONPATH=src python3 -m unittest tests.test_buses -v     # one test module
```

CI adds PHP, MySQL and Python 3.11 to 3.14; [tests/README.md](tests/README.md) says what each test guarantees. The version is in
`src/smartcampus_ems/__init__.py` only.

## Code map (`src/smartcampus_ems/`)

One cycle: read the buses in parallel → aggregates, alerts → strategy → overrides
→ write setpoints → publish.

| File | Role |
|---|---|
| `collector.py` | start-up, state, the cycle; inherits from the next three |
| `scheduler.py` | cadence, bursts, « Mode rapide » |
| `command_handler.py` | commands from the pages → `data/override.yaml` |
| `publisher.py` | telemetry, feedback, setpoint mirror |
| `readings.py`, `buses.py`, `modbus.py`, `arp.py` | reading devices; one bus per address; following IP changes |
| `drivers/` | one file per device type: `CHANNELS`, `read()`, `controls()` (with the `kind` of each: power, switch, temperature, mode), `execute()` |
| `drivers/modbus_map.py`, `maps/` | devices that are only read, described by a register map (YAML) instead of code |
| `heartbeat.py` | guard relay and systemd watchdog ([docs/heartbeat.md](docs/heartbeat.md)) |
| `override.py`, `setpoint_hold.py` | manual setpoints: file format, holding, expiry, release |
| `thermostats.py` | room thermostats, calculated only; drives nothing |
| `strategy/`, `signals/` | the site script `step(ems)` and its inputs (prices, simulated house) |
| `snapshot.py`, `top.py` | the local state file and the `ems-top` console that reads it |
| `channels.py`, `roles.py`, `catalogue.py` | what a channel is; what a device is for the site (`role:`, `parent:`); both, published for the database |
| `config.py`, `alerts.py`, `spool.py` | site files, alerts, offline buffer |
| `transport/` | where data goes and commands come from: MQTT, or `local` (this computer) |
| `local_store.py`, `sqlite/`, `status_page.py`, `local_control.py`, `local_auth.py`, `local_scripts.py`, `static/` | a site on one computer: storage, averages, figures per day, pages, orders, login, strategy editor |
| `s7.py` | S7 client, for `drivers/logo_s7.py` |

On the web side, `web/includes/ems_web.php` reads what each site shows from
`web.<site>.yaml` ([docs/web_config.md](docs/web_config.md)); no file of `src/` or `web/`
names a site or one of its devices.

Paths written `EMS/src/…`, `EMS/config/…` in `docs/` are those of an installed edge
computer. In a site repository the code is in `EMS/core/src/…`.
