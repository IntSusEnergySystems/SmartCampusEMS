# ems-top — the EMS live in a terminal

```bash
ssh -t <edge computer> ems-top
```

A console in the manner of `htop`: health of the EMS, read time of each bus,
powers with their last ten minutes, every channel, the controls, the alerts. It
reads a file written by the collector, never a device, and sends no setpoint.

| Key | |
|---|---|
| `v`, Tab, `1`…`5` | view: puissances, canaux, contrôles, appareils, alertes |
| `s` | next sort of this view |
| `/` | filter (Enter keeps it, Esc clears it) |
| `b` | « Mode rapide » on or off |
| `p` | pause |
| arrows, PgUp, PgDn, Home, End | scroll |
| `q` | quit |

Red: no value, or a silent device. Grey: a value older than three read
intervals. Green: an engaged control. `ems MUET`: the collector has not
finished a cycle for three intervals. The energy column counts from midnight, or
from the start of the EMS that day (its title says which).

`ems-top --once [--view canaux]` prints one view and exits, without a terminal;
its exit code is 1 when the EMS is stopped or silent.

## Turning it on

It is **off by default**. In `config.yaml`, then restart the collector:

```yaml
snapshot_path: /run/ems/snapshot.json
```

The folder must be in memory (`/run`), since the file is rewritten at each
cycle, and writable by the service. A service that runs as root creates it. For
another user, add `RuntimeDirectory=ems` to the unit. `ems-top` looks for that path; for
another one, use `--file` or `EMS_SNAPSHOT`.

`deploy/install_pi.sh` and `deploy/update.sh` link the command to
`/usr/local/bin/ems-top`. It needs only the system's Python (3.11 or later).

## « Mode rapide »

On a site with `realtime: true`, an open console asks for a full cycle every
5 s, as the overview page does ([ems_overview.md](ems_overview.md)), **strategy
included**. `ems-top --no-fast` or `b` prevents it. The console writes in
`/run/ems/snapshot.fast`; the collector looks at that file once per second.

- Each request lasts 30 s and is renewed every 10 s: whatever way the console
  ends, a cut SSH connection included, the normal cadence returns within 30 s.
- The collector applies the bounds of the overview page (3 to 30 s per cycle).
- The file belongs to the service and is writable by its group. Another user
  sees « rapide refusé : droits »; everything else works.

## The snapshot file

One JSON object, replaced atomically after each cycle, each burst read and each
change of setpoint; removed when the collector stops. `format` is 1. Keys may be
added; removing or renaming one changes `format`. Times are Unix seconds.

| Key | Content |
|---|---|
| `site`, `version`, `started_at`, `cycles` | |
| `ts`, `cycle_s` | end and duration of the last full cycle |
| `interval_s`, `base_interval_s` | current cadence, and cadence outside « Mode rapide » |
| `realtime`, `fast_until` | is « Mode rapide » allowed; when it ends (null = off) |
| `transport` | `connected`, `spooled` (payloads waiting) |
| `buses` | `name`, `devices`, `silent` (dkeys), `read_s` |
| `devices` | `dkey`, `label`, `type`, `ok`, `interval_s` |
| `readings` | `device`, `channel`, `label`, `kind`, `sign` (channels.py), `value` (null = invalid now), `unit`, `ts` (last valid value); for the kind `power`: `today_kwh` (net), `trend` (last value of each of the last 10 minutes) |
| `energy_since` | where `today_kwh` starts |
| `controls` | every control: `device`, `control`, `label`, `pilot`, `applied` (null = free) |
| `strategy` | `state`, `errors`, `last_error`; null when off |
| `alerts` | active ones: `id`, `severity`, `message` |

`today_kwh` is computed from the powers read each minute, and starts again when
the collector does: an indication, not a meter.

Code: `src/smartcampus_ems/snapshot.py` (collector side), `top.py` (console).
Tests: `tests/test_snapshot.py`, `tests/test_ems_top.py`.
