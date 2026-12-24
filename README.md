# SmartCampusEMS

The energy management system (EMS) of the [Smart Campus V2G](https://smartcampus.fsa.uliege.be/)
project: it reads PV inverters, batteries, EV chargers and meters, runs an
operator-editable control strategy, and keeps a history that web pages display
and control.

**Status:** in production on two sites since 2026-12-22 (B49, a domestic lab, and
B52, a university building); a third site, a house without server, MQTT or MySQL,
runs since 2026-12-23 (reading only). Releases: [CHANGELOG.md](CHANGELOG.md).
Each site's repository records what it runs.

## Where to start

| I want to… | Go to |
|---|---|
| change the code, as a person or an AI agent | [AGENTS.md](AGENTS.md): rules, commands, code map |
| add a Modbus meter or sensor (reading only) | a register map, no code: `src/smartcampus_ems/maps/eem_ma371.yaml` is the example, `drivers/modbus_map.py` the format |
| add another device type | `src/smartcampus_ems/drivers/__init__.py` (three steps) and `drivers/solaredge.py`; controls: `Driver.controls()` in `drivers/base.py` |
| add a device of a known type, or a site | `devices.<site>.yaml` in the site's repository; examples in [config/](config/README.md) |
| choose what the web pages show | [docs/web_config.md](docs/web_config.md) |
| write a control strategy | [docs/ems_strategy.md](docs/ems_strategy.md) |
| send a setpoint, from the web or over SSH | [docs/ems_control.md](docs/ems_control.md), [scripts/README.md](scripts/README.md) |
| watch a site live in a terminal (`ems-top`) | [docs/ems_top.md](docs/ems_top.md) |
| run a site on one computer, without server or MQTT | [docs/local_site.md](docs/local_site.md) |
| calculate what each room asks for (thermostats, dry run) | [docs/thermostats.md](docs/thermostats.md) |
| make sure the site is safe when the EMS stops (guard relay, watchdog) | [docs/heartbeat.md](docs/heartbeat.md) |
| install or run the server side | [server/README.md](server/README.md), [docs/hosting.md](docs/hosting.md) |
| understand the stored data | [docs/monitoring_data_strategy.md](docs/monitoring_data_strategy.md) |
| understand the parts, the contracts and the reasons; see the known limits and open points | [docs/architecture.md](docs/architecture.md) |
| release, deploy, or change the database | [docs/releasing.md](docs/releasing.md), then the site's own deploy script |

## How it works

```
 edge computer on each site (Raspberry Pi)        server
 ┌───────────────────────────────────┐    MQTT    ┌─────────────────────────────┐
 │ collector  src/smartcampus_ems    │  (TLS)     │ bridge     server/bridge.py │
 │  drivers   (Modbus TCP, APIs)     │ ─────────▶ │ MySQL      sql/mysql/       │
 │  strategy  step(ems) script       │ ◀───────── │ rollups    server/rollup.py │
 │  overrides, setpoint hold, alerts │  commands  │ web pages  web/ (PHP + JS)  │
 └───────────────────────────────────┘            └─────────────────────────────┘
```

- **Collector** (`src/smartcampus_ems/`): polls the devices through drivers,
  publishes telemetry, applies commands and manual overrides, re-sends held
  setpoints, and runs the site's strategy script (`step(ems)`). Manual control
  always wins over the strategy.
- **Drivers** (`src/smartcampus_ems/drivers/`): one per device type (SMA
  Tripower, Sigenergy, Ambibox, Phoenix Contact EEM-MA371, SolarEdge, Eniris, Siemens LOGO!).
  New device types are added here.
- **Buses** (`src/smartcampus_ems/buses.py`): one per address or RS485 line, one
  request at a time on each; the collector reads the buses in parallel.
- **Server** (`server/`): the MQTT ↔ MySQL bridge (telemetry in, command queue
  out) and the 15 min / 1 h / 1 day rollups.
- **Web** (`web/`): control, overview, strategy-editor and monitoring pages, and
  their PHP API over MySQL. A host site provides the database access and its own
  extras through a small adapter ([docs/hosting.md](docs/hosting.md)).

A site can also run on one small computer, with SQLite files and its own
status and control pages instead of MQTT, MySQL and PHP ([docs/local_site.md](docs/local_site.md)).

## Layout

| Path | Content |
|---|---|
| `src/smartcampus_ems/` | the collector package (Python ≥ 3.11) |
| `server/` | MQTT ↔ MySQL bridge, rollups, install scripts |
| `web/` | pages, JavaScript, CSS, PHP API (no project name, no device) |
| `sql/mysql/migrations/` | schema of the EMS tables |
| `scripts/` | command-line tools: `ems-top`, `sc.py` (manual setpoints over SSH) |
| `deploy/` | `assemble.sh` + `push_pi.sh` (collector to an edge computer), `push_server.sh` (bridge) |
| `config/` | samples a site starts from ([config/README.md](config/README.md)) |
| `tests/` | unit and integration tests; example sites in [`tests/fixtures/sites/`](tests/fixtures/sites/) |
| `docs/` | how the strategy, control pages, real-time mode and history work |
| `tools/` | test runner, public-repository scan, register capture, web snapshots |

## Running the tests

```bash
tools/test.sh
```

It runs the Python tests, checks the JavaScript (and PHP, if installed) syntax,
and scans the repository for anything that must not be published.
[tests/README.md](tests/README.md) says what each test guarantees.

## How a site uses this repository

A site keeps its own (private) repository with its device registry
(`devices.<site>.yaml`), its configuration samples and its control strategies,
and includes this repository at a pinned release tag (git submodule). The
deployment assembles the two. [docs/architecture.md](docs/architecture.md) describes both sides and
the contracts between them.

## Licence

MIT, see [LICENSE](LICENSE).
