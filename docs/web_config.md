# What the web pages of a site show — `web.<site>.yaml`

One file per site, next to its `devices.<site>.yaml`, in the folder the host adapter
calls `site_config_dir` ([hosting.md](hosting.md)). Only the web server reads it, at
every request: a change shows at the next page load, and no EMS restarts. The
shortest complete example is the [demo site](../tests/fixtures/sites/demo/config/web.demo.yaml);
the two real ones are [web.b49.yaml](../tests/fixtures/sites/campus/config/web.b49.yaml) (a house) and
[web.b52.yaml](../tests/fixtures/sites/campus/config/web.b52.yaml) (a building).

The sites of a host are its `web.*.yaml` files; without any, its `devices.*.yaml`
files: the control pages then work with default titles, the overview answers that it
is not configured, and the monitoring menu is empty.

```yaml
web:
  label: Maison                    # short name; default: the site name in capitals
  title: "Contrôle — Maison"       # of the control pages
  warning: "…"                     # banner of the control pages (none by default)
  default: true                    # the site of /control/ without a name
  order: 1                         # place in the menus
  overview: …                      # /control<site>/overview.html
  monitoring: …                    # /monitoring/
  stats: …                         # daily battery statistics
```

The YAML reader is a small one (`web/includes/ems_yaml.php`): one value per line, `[…]`
and `{…}` on one line, no anchors, no text over several lines. Put quotes around any
text with a colon, a comma or a `#`.

## `overview:`

| Key | Meaning |
|---|---|
| `title`, `sub`, `project` | heading, line below, end of the browser tab title and name of the link home |
| `links`, `logos` | header: `{ label, href, new_tab }`, `{ src, alt, class }` |
| `scene` | the drawing: `house` or `building`; `hub`: the word under the central point |
| `full_scale_w`, `idle_w` | power of the thickest link; below `idle_w` a flow is drawn as idle |
| `kw_only` | never show W |
| `stale` | devices without which no figure is shown (5 min) |
| `fast` | « Mode rapide »: `interval_s` (EMS cycle), `refresh_ms` (page), `channels` (default: those of the plot) |
| `price_channel` | day-ahead price when the host has no price table |
| `injection_cost_eur_mwh` | subtracted from the market price of an exported kWh |

**`nodes:`** — one entry per element of the drawing.

| Key | Meaning |
|---|---|
| `id` | its name in the formulas |
| `kind` | `pv`, `grid`, `battery`, `house`, `car`, `chargers`: icon, colour, words, direction |
| `at` | house: `top`, `left`, `right`, `bottom-left`, `bottom-right`; building: `right-top` and `right-bottom` instead of `right` |
| `label`, `href`, `title` | text; link and tooltip, both optional; `icon: building` and `color: ac` / `dc` replace those of the kind |
| `power` | formula, below. **Without it, the power comes from the roles** |
| `idle_w` | for this node only |
| `soc`, `capacity` / `capacity_kwh` | battery or car; a formula, or a fixed number of kWh |
| `plugged` | car: a channel worth 1 when connected |
| `fleet`, `slots` | chargers: where the host puts their state (`ocpp.ac`), number of charge points |
| `note` | house: small text |

Signs: grid + import, PV + production, everything else + consumption (a battery or a
car that charges).

**Roles.** A node without `power:` adds up the devices that hold its role in
`devices.<site>.yaml` (`pv`, `grid`, `battery`, `house`; `ev` for a car or chargers),
with the signs of their drivers. This needs the catalogue in the database (core 1.4.0
on the edge). A house nobody measures is what is left of the balance.

**Formulas.** `device/channel` is a reading, a word is another node, `a.b.c` a figure of
the server's answer (`ocpp.ac.power_w`). `+ - * ( )`, `max(…)`, `min(…)`. What is missing
makes the result missing, except: `a ?? b` takes `b` when `a` is missing, and
`sum(a, b)` ignores what is missing.

```yaml
power: "max(0, inverter/ac_power + inverter/battery_power) ?? inverter/dc_power"
power: "house + car - inverter/ac_power"
```

Write a formula when the page must not show the measured site. B49 has one for each
node: it is a lab without occupants, and its page shows a *simulated* house.

A mistake (unknown word, circle, missing bracket) is written under the page title.

**`controls:`** — beside its `node`: `device` and `control` (as in the registry; bounds
and modes come from there), `title`, `auto` (tooltip in automatic), `health: ambibox`
(says why this type of charger cannot obey). Or `locked: "why"` with `max_w` and `note`:
shown, never sent.

**`plot:`** — `type: balance` (stacked powers, with self-consumption and
self-sufficiency) or `price` (buy price and battery), `title`, and `channels`: every
reading the formulas of the plot need. A channel left out leaves the plot empty.

## `monitoring:`

`label` heads the site in the menu. `pages:` has `id` (the `#…` of the address: keep it,
people bookmark it), `title`, `widgets`, and if needed `enabled: false`, `showAlerts: true`
(active alerts under the widgets), `note`, `source: ocpp` (readings from the host's
`monitoring_action` hook). `lists:` names a list of `devices` or `rows` that several
widgets share: `devices: dc_chargers`.

Keep the pages in the order of the tabs of the control page, with one widget per control,
so that both tell the same story.

| `type` | Shows | Options |
|---|---|---|
| `flow` | instant powers | `bindings` (below); `generation: false` without PV or battery |
| `timeseries` | curves of one device | `device`, `channels`, `secondaryChannels` (right axis) |
| `multiseries` | one channel of several devices | `channel`, `devices: [{ device, label, color }]` |
| `table` | last readings of one device | `device`, `rows: [{ channel, label }]` |
| `pivot` | the same for several devices, in columns | `devices`, `rows` |
| `balance` | energy balance of a week, stacked | `device`, `range`, `grid`, `pv`, `battery`, `demand`: `{ channel, label, color }`; `consumption: […]` |
| `battery_stats` | operation over `days` days | `device` (also in `stats:`), `note` (how a kWh is priced) |

Curves: `defaultRange` (`day`, `week`, `month`, `all`), `yLabel`, `y2Label`, `maxpoints` (500),
`labels: { channel: "text" }`, `styles: { channel: { color, fill, dashed: [6, 4], stepped: true } }`
(a setpoint: stepped and dashed).

`bindings` of `flow`: `pv`, `inverter`, `battery` (with `soc:`), `meter`, `grid`
(`importLabel`, `exportLabel`), `house`, `chargerDc`, `chargerAc`. Each is
`{ device, channel, unit, label, scale }`, or `compute: sum` with `terms:`, or
`{ static: 0 }`. The grid is the meter itself: what is produced behind it is already
deducted. Take the house from an aggregate of the registry, not from a sum here: its
`required:` sources then give no value instead of a wrong one.

## `stats:`

`{ device, price, since }` per stationary battery: the channel of its buy price and its
first day ([ems_battery_stats.md](ems_battery_stats.md)).

## Checks

`tests/test_web_config.py` checks that every device, channel and control named in the two
examples exists; `tests/test_web_pages.py` that the pages of B49 and B52 are drawn as
recorded (26 situations, node and PHP, no database).
