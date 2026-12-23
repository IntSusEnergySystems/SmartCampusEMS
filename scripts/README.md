# EMS control — from the workstation over SSH

The EMS runs **on the Pi** as a service (`smartcampus-ems`). It has its own loop
and (for now empty) base logic, and every cycle it reads a small **override file**
(`EMS/data/override.yaml`) and applies any manual setpoint listed there. The
labothap server is **not** involved in control — only telemetry/display.

`scripts/sc.py` is the operator CLI: it edits that file over SSH. No venv, no
server, no MQTT. Set `SC_PI` to the SSH host of the Pi first. (`scripts/sma.py` / `scripts/ambibox.py` are low-level
direct-Modbus tools, for status or for when the service is stopped.)

A **web control interface** also exists (`/control/` on the site, Basic Auth):
it sends commands through the `ems_commands` queue → MQTT → the Pi patches the
same override file and applies it within ~1–4 s (no SSH needed). Prefer it when
both are in use — `sc.py` **regenerates the whole file from the template** on
every run, which silently reverts any concurrent web/hand edit of *other*
devices' blocks. Reference: [`docs/ems_control.md`](../docs/ems_control.md).

> ⚠ **Disable Eniris control** of the target device first — otherwise it overrides
> your setpoint within seconds. For the Ambibox, also **stop manual charge** in
> the sid-os web UI. Verify with `sc.py status`.

## sc.py — everyday control (run from the workstation)

```bash
python3 EMS/scripts/sc.py status                 # live SMA + Ambibox (read-only)
python3 EMS/scripts/sc.py status --device ambibox_b49
python3 EMS/scripts/sc.py show                   # current override file on the Pi
python3 EMS/scripts/sc.py template               # install the commented template (all mode: none)

python3 EMS/scripts/sc.py charge 0               # cap SMA battery charge at 0 W (until cleared)
python3 EMS/scripts/sc.py charge 0 --for 5m      # auto-clear after 5 minutes
python3 EMS/scripts/sc.py charge 1000            # cap SMA charge at 1 kW
python3 EMS/scripts/sc.py discharge 2000         # SMA discharge/export setpoint (W)
python3 EMS/scripts/sc.py limit 40               # SMA manual PV limit (%)
python3 EMS/scripts/sc.py clear                  # restore default template (all mode: none)

# SigenStor — two independent controls; --control is optional when the mode
# word is unambiguous (remote_ems → ess, charger_on → ev) but REQUIRED for
# charge/discharge, which exist on both:
python3 EMS/scripts/sc.py charge 2000 --device sigen_b49 --control ess --soc 90
python3 EMS/scripts/sc.py charge 5000 --device sigen_b49 --control ev
python3 EMS/scripts/sc.py charger_on --device sigen_b49
python3 EMS/scripts/sc.py charger_off --device sigen_b49

# Ambibox ambiCHARGE (BiDi DC @ 10.0.0.151) — rewrite every 2 s while held
python3 EMS/scripts/sc.py charge 5000 --device ambibox_b49 --for 5m
python3 EMS/scripts/sc.py discharge 3000 --device ambibox_b49 --for 2m
python3 EMS/scripts/sc.py wake --device ambibox_b49
```

Controls per device: SMA `battery` (charge/discharge W) + `pv` (limit %) —
**hardware-exclusive**, applying one releases the other; Sigen `ess`
(charge/discharge W, remote_ems) + `ev` (charge/discharge W max limits,
charger_on/charger_off); Ambibox single control (charge/discharge W, wake).

`SC_PI` (SSH host of the Pi, required) and `SC_PI_DIR` (default: `<PI_DIR>`)
select the target; the examples assume `export SC_PI=<PI_B49>`. Off-LAN, jump through the server:
`ssh -J <BRIDGE_USER>@<SERVER> <PI_B49> …` (or set `SC_PI` accordingly).

## The override file (edit by hand with `nano` on the Pi)

`/home/pi/smartcampus/EMS/data/override.yaml` — created from
`config/override.sample.<site>.yaml` at the first start (or `sc.py template` /
`sc.py clear` to restore). Edit on the Pi:

```bash
nano ~/smartcampus/EMS/data/override.yaml
```

```yaml
# Devices bundling several controllable subsystems use one nested entry per
# control (SMA: battery + pv — exclusive; Sigen: ess + ev — independent):
sma_b49:
  battery:                # control id (see the driver's controls())
    mode: charge          # generic mode — each control maps it to a command:
                          #   battery:  charge|discharge     (value: W)
                          #   pv:       limit                (value: %)
    value: 0
    expires_at:           # local time, e.g. 2026-06-24T10:30:00  (empty = forever)
    note: stop charging
  pv:
    mode: none

# Single-control devices stay flat (ambibox_b49: charge|discharge|wake):
ambibox_b49:
  mode: charge
  value: 5000
  expires_at:
  note: Modbus charge 5 kW
```

The EMS re-reads this every ~30 s and applies it (setpoints are held and re-sent
while active: **30 s** for SMA, **2 s** for Ambibox — the charger times out in
~8 s). Remove the entry, set `mode: none`, or let `expires_at` pass → it writes
that control's `restore` once and returns to base logic. Adding a new appliance
= a new top-level block + a `controls()` map on its driver.

**Time:** `expires_at` is naive local time (no timezone suffix). DB/MQTT
timestamps remain UTC — see root README §6b.

## How it works

```
workstation                Pi (smartcampus-ems service)           inverter / wallbox
  sc.py charge 0 ──SSH──► data/override.yaml ──read each cycle──► Modbus write
                               │
                               ├─ also publishes smartcampus/b49/setpoint (MQTT)
                               │  so the server can display/audit the active setpoint
                               │
browser ──► ems_commands ──MQTT──► same file patched + loop woken (~1–4 s)
  /control/                      (web control interface — docs/ems_control.md)
```

- Latency: an override written by `sc.py`/`nano` takes effect within ~30 s
  (next file read); a **web** command wakes the loop and applies in ~1–4 s.
- Hold: the EMS re-sends the setpoint on each device's refresh interval while
  the override is active (SMA 30 s, Ambibox 2 s).

## sma.py / ambibox.py — low-level direct Modbus (advanced)

Bypass the service and write the device directly. Stop the service first, or
use them only for `status` while the service runs:

```bash
ssh <PI_B49> 'cd ~/smartcampus/EMS && python3 scripts/sma.py status'
ssh <PI_B49> 'cd ~/smartcampus/EMS && python3 scripts/sma.py charge 0 --hold'  # Ctrl-C restores

ssh <PI_B49> 'cd ~/smartcampus/EMS && python3 scripts/ambibox.py status'
ssh <PI_B49> 'cd ~/smartcampus/EMS && python3 scripts/ambibox.py discharge 3000 --hold'
```

Ambibox `--hold` rewrites every **2 s** (not 30 s). Stop sid-os manual charge
first. From Paused, `wake` or a discharge setpoint restarts the session.

## autel.py — B52 Autel AC chargers, read-only

```bash
ssh <PI_B52> 'cd ~pi/smartcampus/EMS && python3 scripts/autel.py status'             # all ten
ssh <PI_B52> 'cd ~pi/smartcampus/EMS && python3 scripts/autel.py watch --every 10 10'  # Borne 10
```

Never writes: Eniris is the chargers' Modbus master (Autel EMS mode). Finds the
units by MAC (they are on DHCP), retries the ~10 % of requests the firmware
silently drops. Register map and quirks: `docs/B52_autel_modbus.md` in the site repository.

## Deploying script changes

```bash
EMS/deploy/deploy.sh --pi-only      # site repository: B49 Pi (--b52-pi-only: B52)
```
