# Command-line tools

| Tool | Runs on | Does |
|---|---|---|
| `ems-top` | the edge computer | live console ([docs/ems_top.md](../docs/ems_top.md)) |
| `sc.py` | the operator's computer | reads and changes the manual setpoints over SSH |

A site may add tools of its own (direct access to one device, for example) in the `scripts/` of
its repository: `deploy/assemble.sh` puts them next to these.

## `sc.py`

It edits one small file on the edge computer, `EMS/data/override.yaml`, which the EMS reads at
every cycle (within about 30 s). No server and no MQTT. The web page of controls changes the same
file and acts in 1 to 4 s: prefer it when it exists, because `sc.py` **writes the whole file again
from the template** and so cancels what was set on the page for other devices
([docs/ems_control.md](../docs/ems_control.md)).

> ⚠ **Stop any other controller of the device first** (a vendor's gateway, a manual charge): it
> would win within seconds. Then check with `sc.py status` that the measured power follows.

```bash
export SC_PI=<ssh host>                 # required
sc.py status                            # everything the EMS last read
sc.py status --device car_charger
sc.py show                              # the file on the edge computer
sc.py charge 0                          # battery: no charge, until cleared
sc.py charge 0 --for 5m                 # the same, for five minutes
sc.py discharge 2000                    # W
sc.py limit 40                          # PV, %
sc.py charge 2000 --device storage --control ess --soc 90
sc.py wake                              # the charger
sc.py clear                             # everything back to `mode: none`
```

| Setting | Meaning |
|---|---|
| `SC_PI` | SSH host of the edge computer, no default |
| `SC_PI_DIR` | its install folder |
| `SC_CONFIG` | folder of `devices.<site>.yaml` and `override.sample.<site>.yaml` on this computer; by default `config/` next to `scripts/`, or that of the site repository this one is a submodule of |
| `SC_SITE` | the site; by default, read from the `config.yaml` of the edge computer |

Devices and controls come from the site's registry. Without `--device`: the first device with the
role `battery` that knows the command, else the only device that knows it; when several do, the
tool lists them and changes nothing. `--control` is needed when a device has the same command on
two controls. The commands that set something need the packages of `requirements.txt`; `status`,
`show`, `template` and `clear` need nothing. `status` needs the state file of `ems-top`
(`snapshot_path` in `config.yaml`).

## The file itself

```yaml
storage:                  # a device with several controls: one block for each
  ess:
    mode: charge          # word of the control; none = not driven by hand
    value: 2000
    expires_at:           # local time, 2026-06-24T10:30:00; empty = until cleared
    note: test
car_charger:              # a single control: flat
  mode: none
```

While an entry is active the setpoint is sent again at the rhythm the device needs (30 s, or 2 s
for a charger that forgets it). `mode: none`, a removed entry or the end time write the control's
rest value once and give it back.
