# SmartCampusEMS

The energy management system (EMS) of the [Smart Campus V2G](https://smartcampus.fsa.uliege.be/)
project: it reads PV inverters, batteries, EV chargers and meters, runs an
operator-editable control strategy, and keeps a history that web pages display
and control.

> **Status (2026-12-20): imported, not yet deployed from here.** The files were
> copied from the private smartcampus repository (commit `858a4f4`). The two
> Smart Campus sites still run the copy in that repository until the cut-over
> described in [ROADMAP.md](ROADMAP.md). Read the roadmap before changing anything.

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
  Tripower, Sigenergy, Ambibox, Phoenix Contact EEM-MA371, SolarEdge, Eniris).
  New device types are added here.
- **Buses** (`src/smartcampus_ems/buses.py`): one per address or RS485 line, one
  request at a time on each; the collector reads the buses in parallel.
- **Server** (`server/`): the MQTT ↔ MySQL bridge (telemetry in, command queue
  out) and the 15 min / 1 h / 1 day rollups.
- **Web** (`web/`): control, overview, strategy-editor and monitoring pages, and
  their PHP API over MySQL. A host site provides the database access and its own
  extras through a small adapter (ROADMAP.md, step B4).

A planned second deployment mode runs everything on one small computer, with
SQLite and a Python web server instead of MQTT, MySQL and PHP (ROADMAP.md,
Phase E).

## Layout

| Path | Content |
|---|---|
| `src/smartcampus_ems/` | the collector package (Python 3; the minimum version is set in ROADMAP step B2) |
| `server/` | MQTT ↔ MySQL bridge, rollups, install scripts |
| `web/` | pages, JavaScript, CSS, PHP API (same layout as the Smart Campus docroot) |
| `sql/mysql/migrations/` | schema of the EMS tables |
| `scripts/` | operator command-line tools (`sc.py` for overrides; device probes) |
| `deploy/` | installing and updating the collector on an edge computer |
| `config/` | reference copies of the B49 and B52 site files, used by the tests ([config/README.md](config/README.md)) |
| `tests/` | unit and integration tests |
| `docs/` | how the strategy, control pages, real-time mode and history work |
| `tools/` | import, upstream sync, public-repository scan, web snapshots, test runner |

## Running the tests

```bash
tools/test.sh
```

It runs the Python tests, checks the JavaScript (and PHP, if installed) syntax,
and scans the repository for anything that must not be published.

## How a site uses this repository

A site keeps its own (private) repository with its device registry
(`devices.<site>.yaml`), its configuration samples and its control strategies,
and includes this repository at a pinned release tag (git submodule). The
deployment assembles the two. ROADMAP.md, § 2, describes both sides and the
contracts between them.

## Licence

MIT, see [LICENSE](LICENSE).
