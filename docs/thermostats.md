# Room thermostats (dry run)

One thermostat per room: the EMS works out whether the room asks for heat, records it and
shows it. **In this version nothing is driven.** The module knows no output, and a room that
names one stops the EMS at its start. Driving valves needs a guard relay first ([heartbeat.md](heartbeat.md)).

Off unless the device registry (`devices.<site>.yaml`) has a `thermostats:` block:

```yaml
thermostats:
  rooms:
    - { id: living, label: Séjour, sensor: base1/am1, switch: base1/i1 }
    - { id: attic, label: Grenier, simulated: { start: 17, outside: 5, occupied: [7, 22] } }
  hysteresis: 0.3          # °C on each side of the setpoint
  min_on_s: 600            # a valve head takes minutes to move
  min_off_s: 600
  max_age_s: 300           # an older measurement is unknown
  valid: [-10, 50]         # °C; anything else is a broken sensor
  window: { drop: 1.0, within_s: 300, closed_s: 1200 }      # off unless written
```

`sensor` and `switch` are `<device>/<channel>`. A mistake in the block stops the start.

## What a room asks for

| Situation | Setpoint | Decision |
|---|---|---|
| season `summer` | none | closed |
| season `away` | frost | regulated |
| switch closed, or room without switch | comfort | regulated |
| switch open, or not read for `max_age_s` | reduced | regulated |
| no valid temperature for `max_age_s`, outside summer | unchanged | **open**: better to heat for nothing than to freeze |
| temperature falling by `drop` within `within_s` (open window) | unchanged | closed for `closed_s`, except at or below frost |

"Regulated" is on/off: opens at setpoint − hysteresis, closes at setpoint + hysteresis, and
changes only after `min_on_s` or `min_off_s`. A lost sensor, an open window and summer act at
once. All durations are on the monotonic clock: neither a clock correction nor « Mode rapide »
changes them. They start again with the EMS.

An analog input without a probe can now and then give one plausible value. A room whose probe
is cut may then be regulated on it for `max_age_s` before it opens again.

An alert (`thermostat_sensor`) names the rooms without a valid temperature.

## Settings

The season and the setpoints belong to the people who live there. They are in
`data/thermostats.yaml`, written by the EMS on an order or edited by hand; a deployment never
touches it, and an unreadable file changes nothing.

```yaml
season: normal             # normal | away | summer
rooms:
  living: { comfort: 20.0, reduced: 16.0, frost: 8.0 }     # the defaults
```

As an order: device `_ems`, command `thermostats`, with `{"season": "away"}` or
`{"room": "living", "comfort": 21}`. From a page of a local site, only with `--control`:
`post('/api/order', {thermostats: {…}})`.

## Data

Channels of the virtual device `thermostats`: `<id>_setpoint` (°C, empty in summer) and
`<id>_open` (1 = would heat). The current decision, its reason and the settings are under
`_thermostats` in the mirror of the setpoints. `/api/state` of a local site gives them ready to
show, under `thermostats`. The page itself is the site's ([local_site.md](local_site.md), "Pages of the site").

Reasons: `comfort`, `reduced`, `away`, `summer`, `waiting` (minimum time), `window`, `no_sensor`.

## Simulated rooms

For trying the thermostat before the probes are there. The room cools towards `outside` and
warms by 1.5 °C per hour when its thermostat asks; `occupied` stands for its switch. Its
channels `<id>_temperature` and `<id>_present` are labelled « simulée » and are recorded like the
others. It starts again at `start` with the EMS. A room is simulated or measured, never both.
