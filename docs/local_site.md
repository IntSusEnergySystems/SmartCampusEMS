# A site on one computer (`transport: local`)

For a site without broker, server, MySQL or PHP: one small computer reads the
devices, decides, records and shows. The devices, strategy, overrides, alerts and
`ems-top` are the same as elsewhere; only the place of the data changes.

```yaml
# config/config.yaml
site: <site>
transport: local          # default: mqtt; no `mqtt:` block needed
```

| Process | Command | Reads / writes |
|---|---|---|
| EMS | `python3 -m smartcampus_ems` | the devices; writes both files |
| status page | `python3 -m smartcampus_ems.status_page [--port 8080]` | the history, read-only |

Both take the site folder from `SMARTCAMPUS_EMS_ROOT`. Neither needs `paho-mqtt`.

## The files

| File | Content |
|---|---|
| `data/history.sqlite` | readings, averages (15 min, 1 h, 1 day), last values, alerts, names of the devices and channels, active setpoints |
| `data/control.sqlite` | the command queue `ems_commands` |

Tables and columns have the names of the MySQL schema
([sqlite/](../src/smartcampus_ems/sqlite)); times are UTC. A database made by an
older version gets the new tables and columns at the next start; nothing is
removed. Nothing is ever deleted from the history: one channel read every minute
adds 525 600 rows a year.

- **A channel without a sensor** has a last value (empty), but no rows in the
  history. The first empty value after a real one is recorded: a sensor just lost.
- **Averages** are brought up to date by the EMS at its start and every 15 minutes,
  going back two hours to count late readings. The first time, they are computed for
  the whole history. Same numbers as `server/rollup.py` (tested).

## Commands

A row added to `ems_commands` (`site`, `device`, `command`, `params` in JSON,
optionally `execute_at` in UTC) is taken within a second; the EMS writes `done` or
`failed` and the reason. A command more than 10 minutes overdue is refused, as on the
server: an EMS that was stopped must not act on old orders. The commands are those of
[ems_control.md](ems_control.md); for a relay of a LOGO!, for example:

```sql
INSERT INTO ems_commands (site, device, command, params)
VALUES ('<site>', '<device>', 'on', '{"control": "q2"}');
```

## The status page

Read-only: last values, active alerts, curves from 6 hours to a year. It listens on
127.0.0.1 only and has no login; open it through SSH:

```bash
ssh -L 8080:127.0.0.1:8080 <user>@<computer>
```

## Example

[tests/fixtures/sites/local](../tests/fixtures/sites/local) is a complete site with two
Siemens LOGO! bases; [tests/test_local_site.py](../tests/test_local_site.py) runs it on
a fake LOGO! (`tests/fake_logo.py`). The options of the LOGO! are at the top of
[drivers/logo_s7.py](../src/smartcampus_ems/drivers/logo_s7.py).
