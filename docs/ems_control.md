# EMS control interface (`/control<site>/`) — web control of the EMS

> **B49 and B52** in the examples are two real installations, a domestic lab and a university
> building; their files are in [`tests/fixtures/sites/campus/`](../tests/fixtures/sites/campus/README.md).

Operator web page that sends setpoints to the Smart Campus EMS **without SSH**,
plus the mechanism that makes the EMS apply them immediately (instead of at its
next ~30 s override-file read).

> **Manual control is one of two layers.** Above it sits the optional *site
> strategy* — an editable Python script the EMS runs every cycle
> ([`ems_strategy.md`](ems_strategy.md)). Each control carries a **Pilotage**
> switch on the control page: *Manuel* (this page drives it, everything below applies
> unchanged) or *Automatique* (the script drives it, the handles below go
> inert). **Manual always wins**: a setpoint the script requests on a manual
> control is dropped and reported. With the strategy disabled on the EMS the
> switch is not rendered and this page is exactly as documented below.

- **URLs:** `<SITE_URL>/controlb49/` (site **b49**) and `<SITE_URL>/controlb52/`
  (site **b52**). One codebase: `controlb49` / `controlb52` are git-tracked **symlinks** to `control/` (the
  Apache vhost allows `FollowSymLinks`), `control/api.php` derives the site
  from the URL, and everything downstream (queue `site`, device YAML, telemetry
  `?site=`) follows. The legacy `/control/` URL is **308-redirected** to
  `/controlb49/` by `control/.htaccess`.
- **Access:** HTTP Basic Auth configured by the host site (credentials are
  site secrets and are not documented in this repository). Credentials live in `includes/ems-control.htpasswd` on the
  server (dedicated file, separate from the price-table login since this page
  actuates hardware).
- **Scope:** every device with a `control:` block in the site's registry —
  `EMS/config/devices.b49.yaml` (`sma_b49`, `sigen_b49`, `ambibox_b49`) or
  `EMS/config/devices.b52.yaml` (`sigen_b52_stack`, `sigen_b52_dc_152..156`,
  `solaredge_b52_inv_1..3`).

## 0. What the operator sees (v4 UI — hierarchical selectors + consigne timeline)

The page is **one idea repeated**: a full-width **timeline of consignes**, one
slider per line, newest state on top — now under a **two-level selector**:

| Level | Role |
|---|---|
| **Device-type tabs** (top) | select the apparatus **type**. Devices sharing a `group:` in the registry collapse into ONE tab (B52: *Bornes DC Sigen (P52)* for the 5 EVDC, *Sigenstack*, *Onduleurs PV SolarEdge*); ungrouped devices get their own tab (all of B49). A dot marks a group with an active override, a badge counts its pending consignes. |
| **Pilotage switch** (timeline header) | *Manuel* / *Automatique* for the selected control. Only shown when the EMS runs a site strategy. Switching, either way, releases that control. See [`ems_strategy.md`](ems_strategy.md). |
| **Control banner** (underneath) | one pill per reachable **(device, control) pair** of the selected tab: the **sub-devices** inside a group (*Borne DC 1…5*), or the **controls** of a multi-control device (SMA *Batterie* / *Limite PV*; Sigen *Batterie ESS* / *Borne DC*). Each pill carries its own timeline, plot, measured chip, SoC window and action buttons; a device bundling several subsystems inside a group shows both (« Borne DC 1 · Borne DC »). Hidden when there is a single pair. A pill shows a dot while its override is active; on **exclusive** devices (SMA) the released sibling is shown *« relâché »*. |

The timeline itself is unchanged in spirit:

| Line | Role |
|---|---|
| **Maintenant** | the live line. Its slider parks on the **measured power** (`control.measure` of the selected control) — or on the active override when there is one — and stops following as soon as the operator touches it. `✓` applies immediately, `↺` restores (override lifted, the EMS base logic takes back over). A small triangle above the rail always marks the latest measurement, so measured-vs-consigne is readable at a glance. |
| following lines | scheduled consignes: an **hour field** (interpreted as the next occurrence of that wall clock, with a countdown underneath) plus its own slider. `+ Consigne planifiée` adds a line (pre-filled 30 min after the last one, value copied from the line above), `✕` cancels it, `✓` (re)schedules it. A line whose time has passed **disappears and the lines below shift up**. |

- **Slider** — 0 in the middle for bidirectional devices: left = discharge,
  right = charge; the scale header above the rows states the bounds. The value
  readout is also an editable field for exact entry. **0 on a bidirectional
  device = `mode: none` = restore**, so "stop at 18:00" is simply a 0 line at
  18:00 — which is why there is no duration select any more. **Except on a
  control declared `zero: hold`** (`power.zero` in the device YAML — the six
  Sigen DC chargers): there 0 is a real **0 W** setpoint (`charge` 0 → both
  limits 41002/41004 at 0, the car pauses) and only `↺` releases. A release
  on those hands the car the full rated power — the opposite of what a 0 asks
  for (2026-11-09: a 0 on the B49 charger was a release, the car went on at
  9.5 kW). The trade-off: a scheduled release is not expressible on them —
  schedule the power you want instead. With no override
  and no comparable measurement a slider rests on its *neutral* position: 0 for
  a bidirectional device, but the top of the scale for a curtailment slider
  (100 % on the SMA = no limit; 0 % would curtail the PV completely).
- **SoC window** — the two small fields flanking every slider are the SoC
  **floor** (left, discharge side) and **ceiling** (right, charge side),
  `0` / `100 %` by default = no stop condition. Charging sends
  `target_soc = ceiling`, discharging `target_soc = floor`, so the EMS clears
  the override when the device SoC reaches the bound that matters for the
  direction being driven.
- **Device tabs** (top) + **control banner** (level 2, multi-control devices
  only) switch the timeline; badges count the consignes pending elsewhere so
  nothing is ever hidden by the selection.
- **Actions immédiates** (wake, charger_on/off, remote_ems) are **standalone
  buttons** — control-scoped ones inline in the banner, device-level ones in
  the side card — deliberately kept out of the schedule: applying a consigne
  on a sleeping charger already implies waking it.
- Below the timeline: a **plot** (6 h of measured power + SoC, plus the planned
  consignes as a dashed step line into the future — this replaces the old
  "Planificateur" list), **Override actif** (the Pi mirror), **Mesures en
  direct** and **Historique**.
- Still supported by the API but no longer in the UI: `duration_s` and the free
  text `note` (a schedule line expresses "until" better than a duration, and
  the history already records what was applied).

The control items (slider min/max/step, measured channel, SoC window, action
buttons) are **defined per device in the YAML registry** — the same file the Pi
collector reads. Devices with **several controllable subsystems** list one
item per control under `items:` (the web UI then shows the level-2 banner);
single-subsystem devices keep the flat v1 form:

```yaml
- dkey: sma_b49
  label: "SMA Tripower — onduleur PV + batterie"
  control:
    exclusive: true          # only ONE of these controls may be active
    items:
      - id: battery          # control id — key of the driver's controls()
        label: "Batterie"
        power:               # slider; min < 0 → bidirectional
          min: -7500         #   negative = discharge
          max: 7500
          step: 250
          unit: W
          charge_mode: charge        # override mode for values ≥ 0
          discharge_mode: discharge  # for negative values (omit → one-way)
        measure:             # where the "Maintenant" slider parks + plot
          channel: battery_power
        soc:                 # optional SoC window (floor / ceiling fields)
          channel: battery_soc       # telemetry the Pi watches (per control!)
          min: 0
          max: 100
          step: 5
      - id: pv
        label: "Limite PV"
        power:
          min: 0             # one-way curtailment slider
          max: 100
          step: 5
          unit: "%"
          charge_mode: limit
        measure:
          channel: ac_power
          unit: W            # measured in W, driven in % — slider keeps its
                             # own scale; the measurement lives in the chips

- dkey: ambibox_b49         # v1 flat form = single anonymous control ("")
  label: "Ambibox ambiCHARGE — borne DC V2G"
  control:
    power: { … }
    measure: { channel: ac_power, scale: -1 }
    soc: { channel: vehicle_soc, … }
    # no `actions:` — the « Réveiller la borne » button was removed on
    # 2026-11-26 (it replaced the held setpoint, and a wake cannot
    # renegotiate a direct-charge session)
```

**Other kinds of controls** (`kind:`, default `power`, the slider above):

```yaml
      - { id: pump, kind: switch, label: Circulateur, measure: { channel: pump_on } }
      - id: room
        kind: temperature
        label: Séjour
        temperature: { min: 5, max: 25.5, step: 0.5 }     # °C; min and max required
        measure: { channel: room_temperature }
      - id: program
        kind: mode
        label: Programme
        modes:                       # words of the driver, in the order of the buttons
          - { mode: eco, label: "Éco" }
          - { mode: off, label: "Arrêt" }
```

A temperature is the same slider with decimals. A switch (Arrêt, Marche) and a choice
of modes show one button per state in place of the slider; « Appliquer » sends the state
chosen. All can be planned and released like a power. The driver says the kind of each of
its controls (`Driver.controls()`, `drivers/base.py`); a block that says another kind is
left out of the strategy, with a warning in the journal. Off is a setpoint (`mode: off`),
different from releasing (`mode: none`).

`control/api.php?action=devices` parses this file (small YAML-subset parser —
no PHP extension needed) and returns one `controls[]` entry per item; the Pi
re-validates every command against the driver's `controls()` map (per
control). Read-only devices (EEM meter) have no `control:` block and do not
appear. `measure.unit` is only needed when the measured channel is **not** in
the slider's unit. Keep the block in the simple subset the parser understands
(nested scalars + flat action lists; **no `>`/`|` block scalars** — the PHP
parser does not implement them).

### Mode words per (device, control)

From the drivers' `controls()` maps — the mode is always resolved **within a
control** (`params.control` in the queue payload disambiguates; the mode word
alone works when only one control owns it, e.g. `limit` → SMA `pv`):

| Device | Control | Modes (value) | Value-less |
|---|---|---|---|
| `sma_b49` | `battery` | `charge` (W 0–7500), `discharge` (W) | — |
| `sma_b49` | `pv` | `limit` (% 0–100) | — |
| `sigen_b49` | `ess` | `charge` (W), `discharge` (W) | `remote_ems` |
| `sigen_b49` | `ev` | `charge` (W max), `discharge` (W max) | `charger_on`, `charger_off` |
| `ambibox_b49` | *(sole)* | `charge` (W), `discharge` (W) | `wake` (file / `sc.py` only — no button, see above) |
| `sigen_b52_stack` | `ess` | `charge` (W 0–50000), `discharge` (W) | `remote_ems` |
| `sigen_b52_dc_152..156` | `ev` | `charge` (W max 0–25000), `discharge` (W max) | `charger_on`, `charger_off` |
| `solaredge_b52_inv_1..3` | `pv` | `limit` (% 0–100) | — |

Same words for every device: a switch has `on` and `off` (value-less), a temperature has
`temperature` (°C, decimal, may be negative). In `data/override.yaml` the EMS writes
`mode: "on"`, because YAML reads a bare `on` as true; written by hand without quotes, it
is understood too.

**B52 specifics** (same code, different registry):

- `sigen_b52_stack` `ess` uses the **Eniris-style limit registers** — the
  driver's `options.ess_setpoint: limit` switches `charge`/`discharge` to
  mode 3/5 + ceiling via **40032/40034** (field-verified) instead of the B49 fixed target 40001.
  Plant caps ≈ +96/−48 kW; the slider is bounded to ±50 kW. ⚠ Eniris
  normally pilots this plant — disable its control first. `restore`
  writes `40029=0`: re-enable remote EMS afterwards if Eniris must keep
  controlling (the « Activer le remote EMS » button does exactly that).
- `sigen_b52_dc_*` `ev` commands are routed at the unit the registry maps
  (DC 1 direct TCP 502; DC 2–5 as plant uids through the stack gateway).
  The 41002/41004 power limits remain **bench-verify** items; Eniris does **not** control these chargers.
- `solaredge_b52_inv_*` `pv` writes the SolarEdge active-power limit
  (holding **62810**, % of nominal — Power Control app note) via the
  driver's `options.limit_register`. ⚠ **Non testé** and normally
  Eniris-owned (RS485): needs *External Control* enabled via SetApp and
  Eniris pilotage disabled first. `restore` writes 100 % (no limit).

**Exclusive controls (SMA):** the hybrid inverter multiplexes battery
setpoints (external mode, `WMod`=1079) and the PV manual limit (`WMod`=1078)
through the *same* operating-mode register — only one can be active. Applying
one control **automatically resets the other to `mode: none`** (both in the
override patch and in the EMS parser as a defensive guard against hand
edits), and the per-control `restore` only writes its own registers. The UI
shows the released pill as *« relâché »*. The Sigen controls are fully
**independent** (plant-level ESS registers vs device-level charger
registers) and may be active simultaneously — e.g. ESS charging 2 kW while
the vehicle DC-charges capped at 5 kW.

---

## 1. Architecture

```
Browser
  │ POST control/api.php  {device, control?, mode, value?, duration_s?, note}
  ▼
ems_commands (existing MySQL queue) ── status: pending → sent → done/failed
  ▲                                             │
  │ feedback (…/command/feedback)               │ bridge polls ≤ 3 s, publishes
  │                                             ▼
smartcampus-ems-bridge (server) ──── MQTT smartcampus/<site>/command
  ▲                                    QoS 1, TLS :8883
  │ …/setpoint mirror (→ ems_setpoint, nested per control)
  │                                             │ existing OUTBOUND Pi→broker
  │                                             │ MQTT session (no new firewall
  │                                             ▼ hole — broker pushes down it)
  │                              Pi — smartcampus-ems (already subscribed)
  │                                Collector._on_command():
  │                                  1. validate device + control + mode
  │                                  2. patch data/override.yaml (atomic;
  │                                     exclusive devices reset the sibling)
  │                                  3. invalidate read throttle + wake event
  └──────────────────────────── 4. publish feedback {id, done|failed}
                                    main loop wakes (~ms) → applies override →
                                    Modbus write; setpoints re-sent on the
                                    device's hold interval (SMA 30 s, Ambibox 2 s)
```

**Why MQTT (and not scp/ssh/HTTP-polling):** the Pi already holds an outbound
TLS MQTT session to the broker for telemetry. Broker→Pi commands ride that
same session (the Pi subscribes to `smartcampus/<site>/command`), so **no new
network channel, key or firewall rule is needed** — the firewall only ever saw
the Pi connecting out. Payloads are ~200 B; idle cost is zero. The queue
(`ems_commands`) provides the audit trail and the `done`/`failed` feedback for
free — all of this infrastructure already existed for the legacy command path.

**Why the override file (and not direct execution):** `data/override.yaml`
remains the **single source of truth** for manual control. Web commands patch
it exactly like `sc.py` does, so all three control paths (web, `sc.py`, `nano`
on the Pi) stay mutually consistent, and expiry / hold / restore semantics are
unchanged. A direct-Modbus command issued beside the file would be reverted by
the next override sync within 30 s.

### Latency budget

| Hop | Typical | Worst |
|---|---|---|
| bridge poll of `ems_commands` | ≤ 3 s (`bridge.poll_interval_sec`) | 3 s |
| MQTT publish → Pi (existing session) | ~0.1 s | — |
| wake → override applied (Modbus write) | ~0.1 s | ~poll cycle* |
| **total** | **~1–3.5 s** | |

\* the wake event interrupts the collector's inner sleep loop; if it arrives in
the narrow window between the last inner iteration and the next poll cycle, the
override applies at the next cycle start (≤ `poll_interval_s`, 60 s default).
Optional: lower `poll_interval_sec` to `1` in `<BRIDGE_DIR>/config.yaml`
for a snappier worst case (~1.5 s typical).

**Seeing the effect** is a separate delay: the override applies in ~1 s, but the
device is only read again at the next poll cycle (≤ 60 s). With `realtime: true`
in the Pi's `config.yaml` ([`realtime.md`](realtime.md)), a command on a
`burst: true` device opens a 120 s window in which those devices are read every
10 s, and the « done » feedback no longer waits ~10 s on paho's network thread.

### Bandwidth

~200 B per command, ~150 B per feedback, one small setpoint mirror publish per
change. Nothing while idle (history/setpoint polling is browser↔Apache only).

---

## 2. Payload contract

`smartcampus/<site>/command` (bridge → Pi), QoS 1:

```json
{
  "id": 123,                    // ems_commands.id (0 = manual test publish)
  "device": "sma_b49",          // device dkey
  "command": "charge",          // override MODE word (not the driver command!)
  "params": {
    "control": "battery",       // control id — WHICH subsystem; omit for
                                //   single-control devices, or when the mode
                                //   word is unambiguous (limit → sma/pv)
    "value": 1000,              // W or % — required for value modes
    "target_soc": 80,           // optional → Pi clears the override when the
                                //   control's SoC reaches it (charge ≥ / discharge ≤)
    "duration_s": 300,          // optional → expires_at = now + duration
    "note": "PV-first charge"   // optional free text (≤ 80 chars)
  }
}
```

The control discriminator **rides the existing `params` JSON** — no schema
change (queryable via `params->>'$.control'`). Mode resolution: explicit
`control` → the device's sole control → the unique control owning the mode
word; ambiguous combinations (e.g. bare `charge` on the Sigen) are rejected
by both `api.php` and the Pi with an explicit error.

The web API also accepts `execute_at` ("YYYY-MM-DDTHH:MM", Brussels local) on
`action=set` — stored UTC in `ems_commands.execute_at`; the bridge only
dispatches pending rows whose `execute_at` has passed (migration 006), which
is the whole scheduler. `action=cancel` turns a still-pending scheduled row
into `status='cancelled'` (migration 017) so it is never dispatched but stays
in the audit trail.

Two further command families ride the same queue and topic, both introduced by
the site strategy ([`ems_strategy.md`](ems_strategy.md) §5.1): `pilot` on a
real device (`params.control`, `params.pilot: manual|auto`), and the script
verbs on the reserved pseudo-device `_ems` (`script_put`, `script_get`,
`script_reload`, `script_status`). Neither needs a bridge change — `params`
was already forwarded verbatim.

`command: "none"` restores the control (writes `mode: none` in that control's
entry → the EMS executes its per-control `restore` once). On a control whose
driver says `release_always` (the Sigen `ev`: its limits live in the charger,
not in the EMS process) the restore runs even when the EMS holds nothing on it
— after a Pi restart, or for a cap written from outside the EMS (README §9.22). Mode words per
(device, control) are tabulated in §0 above.

`smartcampus/<site>/command/feedback` (Pi → bridge), as before:
`{"id", "ts", "status": "done|failed", "result"}` — the bridge updates
`ems_commands.status`. `id: 0` feedback is ignored by the DB update (harmless;
used for manual `mosquitto_pub` tests).

`smartcampus/<site>/setpoint` (Pi → bridge) — **nested per control**: one
entry per dkey **and control**, each carrying `command`/`mode`/`params` plus
`control`, `expires_at` (naive site-local), `note` and `target_soc`.
`mode` is the **generic mode word** (`charge` / `discharge` / `limit` — what
the YAML sliders declare); `command` is the driver-level name. The UI reasons
in mode words and falls back to `command` for a Pi that has not been updated
yet. `source: "script"` marks a setpoint decided by the site strategy rather
than by an operator:

```json
{"site": "b49", "ts": "…", "setpoints": {
  "sigen_b49": {
    "ess": {"command": "ess_charge", "mode": "charge", "params": {"power_w": 2000},
            "control": "ess", "target_soc": 90, "expires_at": "", "note": "…"},
    "ev":  {"command": "ev_charge", "mode": "charge", "params": {"power_w": 5000},
            "control": "ev", "expires_at": "", "note": "…"}
  },
  "_strategy": {"state": "ok", "sha": "…", "pilot": {"sma_b49/battery": "auto"},
                "conflicts": [], "logs": [], "interval_s": 15}
}}
```

Keys starting with `_` are **reserved, not devices**: `_strategy` carries the
site-strategy status so the editor and the pilot switch need no extra channel
(the bridge stores the object verbatim in the existing JSON column). Consumers
must skip them when iterating.

Published **retained**, so a restarted bridge receives the last state
immediately. The bridge mirrors it into `ems_setpoint` (migration 016, JSON
column — shape change needs no migration); `control/api.php?action=setpoint`
serves it to the UI, which understands both this and the pre-v4 flat shape
(a Pi still running the old collector keeps displaying until its update).

---

## 3. Files

| File | Side | Role |
|---|---|---|
| `controlb49`, `controlb52` → `control/` | website | git-tracked **symlinks** — one codebase, two site URLs (site derived in api.php) |
| `control/index.html` | website | Control page (unlisted, no nav entry) — includes the level-2 `#control-row` banner; title/warning are site-driven |
| `control/api.php` | website | Auth-gated API: site resolver (URL alias → b49/b52), YAML-driven control config (`controls[]` per device), queue inserts (incl. `execute_at`, `control` in params), scheduler list, cancel, history, setpoint, `?action=pilot` |
| `control/.htaccess` | website | 308 `/control/` → `/controlb49/` + Basic Auth → `includes/ems-control.htpasswd` |
| `includes/ems_devices.php` | website | Shared, non-web-reachable helpers: the site resolver, the YAML-subset parser, `ems_control_devices()`, `ems_enqueue()` and the strategy-status readers — used by both `api.php` and `script-api.php` |
| `control/script.html`, `control/script-api.php`, `assets/js/ems-script.js`, `assets/css/ems-script.css` | website | Site-strategy editor — see [`ems_strategy.md`](ems_strategy.md) |
| `assets/js/ems-control.js` | website | Hierarchical selectors (device tabs + control banner), consigne timeline per control, SoC window, standalone actions, Chart.js plot, polling, Brussels/UTC conversion |
| `assets/css/ems-control.css` | website | Page styles (incl. level-2 pills, *relâché* state) |
| `EMS/config/devices.b49.yaml`, `devices.b52.yaml` | both | `control:` blocks = the UI items — v2 `items[]` (one per subsystem) or v1 flat; `exclusive: true` for hardware-mutually-exclusive controls; `group: {id, label}` to collapse several devices into one level-1 tab (B52); per-device driver `options:` (Sigen `ess_setpoint: limit`, SolarEdge `limit_register`). Parsed by api.php server-side; the Pi reads `items[].soc.channel` per control |
| `sql/migrations/016_ems_setpoint.sql` | server | `ems_setpoint` mirror table (JSON — nests per control without migration) |
| `sql/migrations/017_ems_command_cancel.sql` | server | `cancelled` status for scheduled commands |
| `sql/migrations/019_b52_evdc_rated.sql` | server | B52 EVDC rated-power channels (`dc_rated_charge_w`/`_discharge_w`) |
| `EMS/server/bridge.py` | server | site-agnostic (wildcard topics + `ems_commands.site`): params (incl. `control`) forwarded verbatim; the setpoint mirror stores whatever JSON the Pi publishes |
| `EMS/src/smartcampus_ems/command_handler.py` | Pi | `_on_command` (control resolution + validation, exclusive-sibling reset) + wake event |
| `EMS/src/smartcampus_ems/collector.py` | Pi | per-control SoC channels fed to the override sync; per-site `override.sample.<site>.yaml` template |
| `EMS/src/smartcampus_ems/override.py` | Pi | nested per-control entries (+flat legacy), `patch_override_text()`, `apply_patch()` (atomic, sibling reset), **exclusive rule**, per-control SoC stop (`target_soc` auto-clear) |
| `EMS/src/smartcampus_ems/drivers/*.py` | Pi | `controls()` per subsystem + `exclusive_controls()`; per-control `restore`; per-device `options:` (Sigen limit registers, SolarEdge limit register) |
| `EMS/tests/test_command_flow.py` | both | unit tests (B49 + B52 classes): `python3 -m unittest discover -s EMS/tests` |

---

## 4. Install / deploy

Routine (after any change): `EMS/deploy/deploy.sh --push --all-pis` — website
git pull + migrations, both Pi collectors rsync + restart. No root. **Adding a
site needs no SQL migration** (the control discriminator rides `params` JSON;
the setpoint mirror nests into the existing JSON column) and **no bridge
change**. Deploy order matters for the Pis: the new collector understands both
override file formats, so website-first or Pi-first are both safe; after a Pi
restart, re-install the template (`sc.py template` or `sc.py clear`, per site —
`SC_PI=<PI_B52>` for B52) so `data/override.yaml` carries the nested
per-control blocks **of that site** (templates are per-site:
`EMS/config/override.sample.<site>.yaml`). Sanity check after deploy:
`python3 -m unittest discover -s EMS/tests` (on the Pi or the workstation),
then `?action=devices` on each alias shows `controls[]` per device.

One-time, already done at rollout (documented for reference):

1. **htpasswd** (no root, on the server as `<WEB_SSH>`):
   ```bash
   htpasswd -c <HTPASSWD> <user>
   # or without apache2-utils:
   #   printf '<user>:%s\n' "$(openssl passwd -apr1 '<password>')" > …/ems-control.htpasswd
   chmod 640 …/ems-control.htpasswd   # readable by Apache (www-data) via group
   ```
   If group permissions block Apache, `chgrp` may need root once — same
   procedure as `includes/config.php` (root README §5).
2. **Bridge update + restart** (root, once): copy the new `bridge.py` to the
   manual service copy with `deploy/push_server.sh`, which prints the root
   restart command.

### Rollback

```bash
git revert <commit> && EMS/deploy/deploy.sh --push     # website + Pi
EMS/core/deploy/push_server.sh <BRIDGE_USER>@<SERVER> <BRIDGE_DIR>   # old bridge
ssh <SERVER> 'systemctl restart smartcampus-ems-bridge'
```
The old bridge simply ignores the `…/setpoint` topic; the Pi ignores commands
if the callback is reverted. `ems_commands` rows stay as audit history.

---

## 5. Security notes

- **One auth boundary:** `control/` (including `api.php`) is behind Basic Auth
  with dedicated credentials. The whitelisted device/mode validation happens
  server-side in `api.php`; the Pi re-validates against the driver's
  `controls()` map (per control).
- **CSRF:** POST requires the `X-Requested-With: XMLHttpRequest` header
  (cross-origin requests cannot set custom headers without a CORS preflight,
  which the endpoint never grants).
- **MQTT path is not web-reachable:** only the bridge publishes commands; it
  reads exclusively from `ems_commands` rows created by the auth-gated API.
- **Eniris conflict** — see the warning banner and `EMS/server/README.md`.
  `done` ≠ obeyed: always confirm with the live readings card / `sc.py status`.

---

## 6. Troubleshooting

| Symptom | Meaning / check |
|---|---|
| Command stuck `pending` | bridge down or MQTT down — `journalctl -u smartcampus-ems-bridge -f`; is `ems-bridge` connected? Scheduled commands stay `pending` on purpose until `execute_at` |
| Scheduled command never dispatched | check `ems_commands.execute_at` is stored UTC (the web API converts from Brussels local); bridge clock (`timedatectl`) |
| «Annuler» refuses (409) | the row already left the queue (`sent`) or was executed/cancelled |
| `target_soc` never clears | device telemetry has no value for the `soc.channel` of that **control's** item (check *Mesures en direct*); the stop condition needs a live SoC reading |
| `failed`, result `stale` | the bridge could not send it within `command_max_age_s` (default 10 min) of its due time: bridge, broker or MySQL was down. Never sent; queue it again if still wanted. **This includes scheduled stops**: after an outage, check the active setpoint |
| Command stuck `sent` | Pi offline / collector not running (commands are **not** queued across Pi downtime — deliberate: a stale control command applying hours later would be unsafe). Check Pi: `systemctl status smartcampus-ems`, `journalctl -u smartcampus-ems -n 50` |
| `failed`, other result | rejected by the Pi: unknown device / unknown or ambiguous control / unsupported mode / invalid value — `result` column says which |
| Applied but power doesn't follow | Eniris still controls the device, or (Ambibox) manual charge in sid-os; (Sigen `ev`) firmware < V2.9 ignores the 41002/41004 limits — see `docs/B49_sigen_modbus.md`; see `EMS/server/README.md` |
| «Override actif» shows stale data | `ems_setpoint` mirror — check bridge restarted with the new `bridge.py` (root finalize script), migration 016 applied |
| SMA battery consigne vanished when a PV limit was applied | expected — the two controls are hardware-exclusive (shared WMod register); the pill shows *« relâché »* |
| Latency > 5 s | bridge `poll_interval_sec` (3 s default); Pi wake only optimises the apply step |
| Sliders greyed out, « piloté par la stratégie » | that control is in *Automatique* — switch it back to *Manuel* to take over ([`ems_strategy.md`](ems_strategy.md)) |
| « La stratégie a demandé … : ignorée » | expected — the script addressed a control left in *Manuel*; manual wins |
| Test without the website | `mosquitto_pub` (bridge user, TLS) to `smartcampus/<site>/command` with `id: 0` — watch the Pi journal; multi-control devices need `"control"` in params |

---

## 7. Relationship with the other control paths

| Path | Writes | Notes |
|---|---|---|
| **Web `/controlb49/` · `/controlb52/`** | override file (via MQTT + wake) | full audit (`ems_commands`), ~1–4 s, scheduler + SoC stop, per-control |
| `sc.py` (workstation, SSH) | override file (**regenerates the whole file from the site template**) | may clobber concurrent web edits of *other* devices — prefer the web UI when both are in use. Site-aware: detected from the Pi's `config.yaml` (`SC_PI=<PI_B52>` → B52, `SC_SITE` overrides). Supports `--soc 80` like the web UI and `--control battery\|pv\|ess\|ev` on multi-control devices (optional when the mode word is unambiguous: `limit` → SMA `pv`) |
| `nano` on the Pi | override file directly | applied within ~30 s (no wake); nested per-control entries documented in the template header |
| **Site strategy** (`/controlb49/script.html` or `data/strategy.<site>.py`) | nothing — it requests setpoints in memory each cycle | only on controls switched to *Automatique*; never touches the override file, so the manual layer stays clean. See [`ems_strategy.md`](ems_strategy.md) |

All three converge on the same file; the Pi's setpoint mirror reflects whichever
wrote last.
