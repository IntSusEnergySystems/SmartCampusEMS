# Smart Campus EMS — server side

MQTT broker + MySQL bridge, running on the web and database server.
Paths below starting with `EMS/` are those of a site checkout: `EMS/server/` is
now `EMS/core/server/`, and the EMS migrations are in `sql/mysql/migrations/`
(applied by `sql/mysql/apply.sh`).
Receives telemetry from site Raspberry Pis, stores time-series readings, and
dispatches supervisory commands back to the Pi.

The existing website `measurements` table is **not** touched; EMS data lives in
dedicated `ems_*` tables (migration `sql/migrations/003_ems.sql`).

---

## ⚠ Eniris conflict warning

**Before issuing any supervisory command** (`power_limit`, `battery_charge`,
`battery_discharge`, `restore`, …) to a device through this EMS, **manually
configure Eniris to stop controlling that same device**.

Both systems can drive the same inverter or meter. Concurrent control causes
conflicting setpoints, unpredictable behaviour, and possible equipment stress.
Telemetry-only operation (no commands) is safe alongside Eniris.

**A `status=done` command does NOT mean the inverter obeyed it.** If Eniris is
still writing, it wins the setpoint race within seconds and the measured power
will not match your setpoint. Symptoms observed on B49 (see
`docs/B49_local_network.md` § Field test 2026-06-24):

- `battery_charge 0 W` held → battery kept charging at ~2.8 kW (Eniris override).
- After setting Eniris storage to **“Don’t control”** → `battery_charge 0 W`
  held → charge dropped to a stable 0 W.

**Always verify with a live read** (`sc.py status` — see
[`scripts/README.md`](../scripts/README.md)) the first time after any Eniris
change. Eniris state is not queryable from the Pi (gateway `10.0.0.151` is not
Modbus-accessible), so the only reliable check is the inverter's measured
behaviour.

---

## Install order

1. **Deploy code** — git pull on the server so `EMS/server/` and
   `sql/migrations/003_ems.sql` are present under
   `<WEBROOT>/`.

2. **Mosquitto (root)** — TLS listener on port **8883**, password auth, no
   anonymous clients:

   ```bash
   sudo bash <WEBROOT>/EMS/server/install_mosquitto.sh
   ```

   Credentials are written to `/etc/mosquitto/smartcampus_ems_credentials.txt`
   (root-readable). Copy the bridge username/password into `config.yaml`.

3. **Database migration** — as any user with MySQL access:

   ```bash
   mysql -u smartcampus -p smartcampus \
     < <WEBROOT>/sql/migrations/003_ems.sql
   ```

4. **Bridge service (mostly non-root)** — as `<WEB_SSH>`:

   ```bash
   cd <WEBROOT>/EMS/server
   # Edit config.yaml: mqtt + db credentials (never commit this file)
   bash install_bridge.sh
   # Then as root:
   sudo cp smartcampus-ems-bridge.service.local \
     /etc/systemd/system/smartcampus-ems-bridge.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now smartcampus-ems-bridge
   ```

5. **Verify** — `journalctl -u smartcampus-ems-bridge -f` should show MQTT
   connected; Pi telemetry should appear in `ems_readings`.

---

## Configuration

Copy `config.sample.yaml` → `config.yaml` (gitignored). Real secrets live only
in `config.yaml` on the server — **not** in `includes/config.php`.

| Section | Purpose |
|---------|---------|
| `mqtt` | Broker at `smartcampus.fsa.uliege.be:8883` (TLS), bridge credentials |
| `db` | MySQL `smartcampus` database credentials |
| `sites` | Known site codes (informational / CLI validation) |
| `bridge` | Poll interval, batch size for readings flush |

Both the Pi and the bridge connect using the **FQDN**
`smartcampus.fsa.uliege.be:8883` — **not** `127.0.0.1` — because TLS verifies the
broker hostname against the certificate (SAN `smartcampus.fsa.uliege.be`).
Connecting to `127.0.0.1` would fail certificate hostname verification.

---

## MQTT contract

| Direction | Topic | QoS | Payload |
|-----------|-------|-----|---------|
| Pi → server | `smartcampus/<site>/telemetry` | 1 | `{"site","ts","readings":[…],"alerts":[{"id","status","severity","message","detail"}]}` |
| Pi → server | `smartcampus/<site>/setpoint` | 1 | `{"site":"b49","ts":"<ISO8601 UTC>","setpoints":{"<dkey>":{"command":"<name>","params":{...},"expires_at","note"}}}` (active override; empty `{}` = base logic) |
| Pi → server | `smartcampus/<site>/catalogue` | 1, retained | `{"format":1,"site","hash","devices":{"<dkey>":{"type","label","ip","parent","roles":[{"role","channel","sign","label"}],"channels":{"<ckey>":{"label","unit","kind","sign"}}}}}`, once per collector start |
| Server → Pi | `smartcampus/<site>/command` | 1 | `{"id","device","command":"<override mode>","params":{...}}` — rows from `ems_commands` (web control interface) |

The bridge stores `…/telemetry` in `ems_readings`, optional `alerts` in
`ems_alerts` (migration 014), and mirrors `…/setpoint` into `ems_setpoint`
(migration 016) for the web control interface. It stores `…/catalogue` in
`ems_devices` and `ems_channels` (migration `ems-0100`; before it, the message is
ignored with one warning): a new device needs its entry in the site registry and no
SQL. The registry and the drivers win over the names, types, labels and units in the
database; `description` and `active` are never touched, nothing is deleted, and an
empty label or address leaves the old one. A device whose `catalogue_hash` is not the
one of its site's other devices is no longer in the registry. Pending `ems_commands` rows are
published on `…/command`; the Pi patches its override file, applies it
immediately (wake event) and replies on `…/command/feedback`, which the bridge
writes back into `ems_commands.status`. Supervisory control still **lives on
the Pi** — the server only transports the request. Full reference:
[`docs/ems_control.md`](../docs/ems_control.md).

---

## Database tables

| Table | Role |
|-------|------|
| `ems_devices` | Devices per site: name, type, address, `parent` and `roles` from the catalogue; `description` by hand |
| `ems_channels` | Channel metadata: label, unit, `kind`, `sign`; `source` says whether a migration or the catalogue wrote it last |
| `ems_readings` | Time-series `(ts, site, device, channel, value)` |
| `ems_alerts` | Reachability and operator-file alerts: `active` / `resolved` (migration `014`). File-injected ids are `manual:<id>` and auto-resolve when the file entry disappears. |
| `ems_setpoint` | Active-override mirror from `…/setpoint`, one row per site (migration `016`) — read by the web control interface |
| `ems_commands` | Web control command queue: `pending` → `sent` → `done`/`failed` (status closed by `…/command/feedback`) |

Migration also seeds B49 devices `sma_b49` (SMA Tripower), `eem_b49`
(EEM-MA371), and `sigen_b49` (Sigenergy DC charger + ESS) with French channel labels.
Apply `sql/migrations/004_sigen_b49.sql` for the Sigen device.

### Reading telemetry: schema & channel names

- **`ems_readings` has no `unit` column** — only `(ts, site, device, channel, value)`.
  Units live in `ems_channels` (metadata), even though the MQTT payload carries `unit`.
- **Channel keys are lowercase `snake_case`**, not the human labels. Querying
  `Battery_SOC` or `ac power` returns nothing. The live `sma_b49` channels are:

| Channel | Meaning |
|---------|---------|
| `battery_soc` | Battery state of charge (%) |
| `battery_charge_w` / `battery_discharge_w` | Instant charge / discharge power (W) |
| `ac_power` | Inverter AC output (W) |
| `dc_power`, `dc_power_a`, `dc_power_b` | PV DC power (W) |
| `dc_voltage_a`, `dc_voltage_b`, `grid_v_l1/l2/l3`, `grid_hz` | Electricals |
| `daily_yield_wh` | Daily PV yield (Wh) |
| `health`, `grid_relay`, `interlock`, `wmod`, `wmax`, `int_temp_c` | Status |

Run `SELECT DISTINCT channel FROM ems_readings WHERE device='sma_b49';` to list
all current channels on any site.

### Migration state

Migrations are tracked by **file stamps** in
`<WEBROOT>/.migrations/*.done` (not a DB table).
`EMS/deploy/update_server.sh` bootstraps stamps from the live schema, then
applies any un-stamped `sql/migrations/*.sql`. `006_ems_command_schedule.sql`
(adds `ems_commands.execute_at`) is required by `ems_command.py` and is
auto-detected by the bootstrap.

---

## Components

| File | Role |
|------|------|
| `bridge.py` | MQTT subscriber → MySQL writer (telemetry, alerts, setpoint mirror) + dispatcher of pending `ems_commands` to `…/command` (web control interface). |
| `rollup.py` | Raw `ems_readings` → 15 m / 1 h / 1 d rollup aggregator (`--backfill` once, `--incremental` via cron). See `docs/monitoring_data_strategy.md`. |
| `install_mosquitto.sh` | Root: apt install, TLS :8883, passwd auth |
| `install_bridge.sh` | Venv, deps, systemd unit install helper |
| `smartcampus-ems-bridge.service` | systemd unit (`Restart=always`) |

> **No direct command issuance here.** The bridge transports queued commands
> (from the auth-gated web UI) to the Pi, which applies them to its own override
> file. Supervisory control lives on the Pi — see
> [`scripts/README.md`](../scripts/README.md) (`sc.py` + the override file)
> and [`docs/ems_control.md`](../docs/ems_control.md).

---

## Where the bridge runs

```
# /etc/systemd/system/smartcampus-ems-bridge.service
User=<BRIDGE_USER>
WorkingDirectory=<BRIDGE_DIR>
ExecStart=<BRIDGE_DIR>/.venv/bin/python bridge.py
```

The bridge is a **manual copy** at `<BRIDGE_DIR>/`
(user `<BRIDGE_USER>`) — not the git checkout at `<WEBROOT>/EMS/server/`
(which has no venv/`config.yaml`). After changing `bridge.py`, copy it across and
restart (root):

```bash
deploy/push_server.sh <BRIDGE_USER>@<SERVER> <BRIDGE_DIR>      # add --check to compare only
ssh <SERVER> 'systemctl restart smartcampus-ems-bridge'
```

---

## Inspecting telemetry (MySQL)

```bash
ssh <BRIDGE_USER>@<SERVER> 'cd <BRIDGE_DIR> && .venv/bin/python - <<"PY"
import yaml, pymysql
d=yaml.safe_load(open("config.yaml"))["db"]
c=pymysql.connect(host=d["host"],user=d["user"],password=d["pass"],database=d["name"]); cur=c.cursor()
cur.execute("""SELECT channel,value,ts FROM ems_readings WHERE device="sma_b49"
               AND channel IN ("battery_soc","battery_charge_w","ac_power","wmod")
               AND ts > NOW()-INTERVAL 5 MINUTE ORDER BY ts DESC LIMIT 12""")
for r in cur.fetchall(): print(r)
PY'
```

`ems_readings` columns: `(ts, site, device, channel, value)` — **no `unit` column**
(units live in `ems_channels`). Channels are lowercase `snake_case`:
`battery_soc`, `battery_charge_w`, `battery_discharge_w`, `ac_power`, `wmod`, …

---

## Security notes

- Mosquitto requires TLS + username/password on port 8883; anonymous access is
  disabled.
- TLS uses the existing Let's Encrypt certificate
  (`/etc/letsencrypt/live/autoconso.fsa.uliege.be/`), which covers
  `smartcampus.fsa.uliege.be`.
- Port 443 is OpenVPN; Apache SSL is on localhost 4443 — MQTT is intentionally
  on **8883** for Pi/EWON firewall rules.
- `config.yaml` must be mode `600`, owned by `smartcampus`.
- Do not expose MySQL or MQTT credentials in the git repository.

---

## Troubleshooting

| Symptom | Check |
|---------|-------|
| Pi cannot connect | `ss -tlnp \| grep 8883`, firewall, Pi credentials |
| Bridge not starting | `config.yaml` credentials, `journalctl -u smartcampus-ems-bridge` |
| No readings | Pi publishing to `smartcampus/b49/telemetry`? Bridge subscribed? |
| Command stuck `pending` | Bridge running? MQTT connected? |
| Command `failed` with result `stale` | Not sent within `bridge.command_max_age_s` (default 600 s) of its due time, after an outage; queue it again if still wanted |
| Command stuck `sent` | Pi received command? Check Pi logs / feedback topic |

Local MQTT test (on server, bridge user):

```bash
mosquitto_sub -h smartcampus.fsa.uliege.be -p 8883 \
  --cafile /etc/ssl/certs/ca-certificates.crt \
  -u smartcampus_bridge -P '<password>' -t 'smartcampus/#' -v
```

---

## Data retention & performance strategy

Default policy: **keep all** raw 1-minute readings forever (storage is small and
predictable — see the sizing/extrapolation in
[`docs/monitoring_data_strategy.md`](../docs/monitoring_data_strategy.md)).

For performance, medium/long-range monitoring charts read from **pre-aggregated
rollup tables** (`ems_readings_15m` / `_1h` / `_1d`, migration `008`) instead of
scanning raw history each request, and migration `007` adds the covering index
that makes the 60 s `latest` poll constant-time. The rollups are filled by
`rollup.py` (below), which — like `bridge.py` — runs from the manual copy at
`<BRIDGE_DIR>/`:

```
rollup.py --backfill       # once, over all existing raw history
rollup.py --incremental    # cron every 15 min (idempotent UPSERT of last ~2 h)
```

`<BRIDGE_USER>` crontab entry (no root needed):

```cron
*/15 * * * * cd <BRIDGE_DIR> && .venv/bin/python rollup.py --incremental >> <BRIDGE_DIR>/rollup.log 2>&1
```

Optional raw-purge escape hatch (only if storage ever needs capping — the UI keeps
full history via rollups) and the full strategy/sizing are documented in
[`docs/monitoring_data_strategy.md`](../docs/monitoring_data_strategy.md).
The commented templates in `sql/migrations/004_ems_retention.sql` are superseded
by this automated multi-tier rollup.

## Battery energy content (input needed)

The SMA page can plot the battery's stored **energy (kWh)** in addition to SoC %.
This needs the pack's usable capacity, set once in
`assets/js/monitoring.js` → page `b49-sma` → `batteryCapacityKwh`
(currently `null` → SoC-only). Energy ≈ `SoC/100 × batteryCapacityKwh`.
