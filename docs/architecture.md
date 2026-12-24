# Architecture: parts, contracts and choices

What the parts are, what they promise each other, and why some things are the way they are.
The code map is in [AGENTS.md](../AGENTS.md); releases and production in [releasing.md](releasing.md).

## Words

| Word | Meaning |
|---|---|
| core | this repository: what is the same for every site |
| site | one installation, with its registry, configuration and strategies, in a private repository |
| edge | the computer of a site that talks to the devices |
| host | the website that shows the pages of one or more sites, with its own look, login and extras |
| server | the machine with MQTT, MySQL, the bridge and the host. A site can do without ([local_site.md](local_site.md)) |

## What the core must keep allowing

1. One more device of a known model: a few lines of the site's YAML. No code, no SQL, no JS, no PHP.
2. A new meter model: one register map and one recorded register dump.
3. A new device type: one driver file and its fixture.
4. A new site: configuration only. No site or device name in `src/` or `web/` (a test checks it).

A feature for one site is off by default for the others.

## A site's repository

```
<site>/EMS/
  core/                 git submodule: this repository, at a release tag
  config/               config.sample.yaml, devices.<site>.yaml, override.sample.<site>.yaml,
                        strategy.<site>.*.py, web.<site>.yaml
  scripts/  pages/      its own tools and pages, if any
  tests/                its strategies and registry, run against the core
  deploy/               host names, deployment, list of URLs for tools/web_snapshot.py
  ems_host.php          host adapter of the web pages, if it has a website (hosting.md)
```

`deploy/assemble.sh` puts core and site together for the edge. A website serves the pages through symlinks
into `EMS/core/web/`: PHP resolves them in `__DIR__`, so the relative `require`s work. A site also keeps
the record of its deployments.

## Contracts

Sites depend on these. A change that old site files survive is a MINOR release; one that makes
sites change is a MAJOR one.

| Contract | Defined by | Used by |
|---|---|---|
| `config.yaml` | `config.py` | each edge |
| `devices.<site>.yaml` (devices, roles, `control:`, aggregates) | `config.py`, `web/includes/ems_devices.php` | registries |
| `web.<site>.yaml` | `web/includes/ems_web.php` ([web_config.md](web_config.md)) | web pages |
| strategy API (`step(ems)`, controls, prices) | `strategy/api.py` ([ems_strategy.md](ems_strategy.md)) | strategies |
| `data/override.yaml`, `data/pilot.yaml` | `override.py`, `strategy/pilot.py` | operators, `sc.py`, pages |
| MQTT topics `smartcampus/<site>/…` | [server/README.md](../server/README.md) | collector, bridge |
| `ems_*` tables | `sql/mysql/migrations/`; same names in `src/smartcampus_ems/sqlite/` | bridge, averages, PHP |
| JSON API of the pages | `web/` | the pages' JavaScript |
| host adapter | `web/includes/host.php` ([hosting.md](hosting.md)) | each host |
| driver interface | `drivers/base.py` | drivers |
| folders of an edge, `SMARTCAMPUS_EMS_ROOT` | `deploy/` | edges |
| snapshot file | `snapshot.py` ([ems_top.md](ems_top.md)) | `ems-top` |

## Choices, and why

**Collector**
- Devices with the same MAC share a bus, even if their `ip:` differ; two MACs never do. An RS485 line
  behind a gateway takes one request at a time.
- The loop waits for every bus, then decides and writes: no setpoint is written during a cycle's reads.
- `interval_s` of a device can only lengthen the cadence.
- `scheduler.py`, `command_handler.py` and `publisher.py` are mixins of `Collector`; the state stays on it.
  No function there is over 80 lines (`tools/check_sizes.py`).
- The registry is read once, at the start.

**Devices, channels, roles**
- A driver declares its channels, and which one carries a role, with its sign: site files name no
  channel. A meter in front of a PV inverter counts it negatively.
- A limit, a rating or a setpoint in W has the kind `other`: anything of kind `power` can be ranked and summed.
- `role:` can be a list (one inverter is PV and battery), and an aggregate can hold a role. A `parent:`
  must have a role. Without roles, a site runs all the same.
- The catalogue published at each start describes the devices in the database. The registry wins over names
  written there by hand; no row is deleted, so old channels keep their history.
- A device whose register map has an error is left out at the start; the others run. Drivers that also write stay code.

**Controls**
- Manual always wins over the strategy. The driver has the last word on the kind and bounds of a control;
  the site file repeats the kind for the web pages. If they differ, the strategy leaves it out, with a warning.
- The pages check the bounds written in the site file. A driver must check its own: an order from the
  override file passes no page.
- « Off » is a setpoint, not a release.
- An order for a control under automatic control is refused on a local site: the EMS would answer « done »
  and leave it asleep.
- A command more than 10 minutes overdue is refused (`stale`), a scheduled stop too: an old order must not
  reach a device after an outage.

**Web pages**
- `web.<site>.yaml` is apart from the registry because only the web server reads it: a title changes without
  touching an edge. It picks and names; scenes and coordinates stay in the script.
- Roles draw a node that has no `power:` formula; a formula wins.

**A site on one computer**
- The schema is in `src/`, because only `src/` is copied to an edge. The EMS adds missing tables and
  columns by itself, and removes nothing.
- Two SQLite files, history and command queue: a long write of one does not delay the other.
- It has its own small pages rather than those of the web host. They are filled from the configuration; what
  is particular to a site is a page of its repository (`pages:`).
- Driving from a browser takes two deliberate steps: `--control`, and a `control:` block. A strategy is code
  that the computer runs, so its page always needs an account.
- The pages listen on 127.0.0.1 only. From a network, go through an HTTPS proxy, else the password travels in clear.
- Figures per day have no cost in euros: price formulas belong to a host.

**Thermostats:** measured and simulated rooms use different channels, so that no simulated value enters the
history of a real probe. An unreadable switch counts as open (reduced); an unknown temperature
opens the room. Summer, a lost sensor and an open window do not wait for the minimum times.

**Heartbeat:** it belongs to the device that has the output, and beats from the main loop: a thread of its own
would go on beating while the loop is stuck. The watchdog, where the unit enables it, gets 90 s, so that a slow cycle does not look stuck.

**`ems-top`:** it asks for « Mode rapide » through a small file and not through the server, so that a local
tool does not depend on the network. Requests last 30 s and are renewed: a cut connection leaves nothing
running fast. In « Mode rapide » the strategy runs at that pace too.

**Repository:** the package and the MQTT topics keep the name `smartcampus`, to avoid breaking installed sites. The private
IP and MAC addresses in the example sites are published on purpose. Python 3.11 to 3.14.

## Known limits

- While the bridge is stopped, telemetry is lost: it connects with a new MQTT client id each time.
- A broker connection lost but not yet noticed can delay a command already marked `sent`.
- When « Mode rapide » ends just before a publication, one gap between two readings can reach two minutes.
- The register fixtures were recorded in the evening, most powers at 0: signs and scales of powers
  are little covered ([tests/README.md](../tests/README.md)).
- The overview has cards for powers only, not for switches or temperatures.
- Thermostats drive nothing. Before they do: a guard relay ([heartbeat.md](heartbeat.md)). Also missing:
  forcing a room until an hour, a strategy that shifts a setpoint, preheating.
- `ems-top` only reads, has no view by room, and its energy of the day comes from powers, not meter indexes.

## Open points

Each needs the owner's decision or agreement.

- Record the register fixtures again by day, with sun and a car charging
  (`tools/capture_registers.py`: one extra read of each device).
- Protection of `main` on GitHub: CI required, who reviews.
- A persistent MQTT session for the bridge, so that the broker keeps telemetry while it restarts.
