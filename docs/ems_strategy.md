# Site strategy — an editable Python script drives the EMS

Supervisory control for the Smart Campus EMS: **one Python script per site**,
running on the EMS host, deciding setpoints every cycle from the site's
telemetry and from external variables (day-ahead prices for now).

- **Editor (unlisted):** https://smartcampus.fsa.uliege.be/controlb49/script.html (and
  `/controlb52/script.html`) — same Basic Auth as the control pages
- **On the EMS host:** `nano ~/smartcampus/EMS/data/strategy.b49.py`
- **Master switch:** `strategy.enabled` in `EMS/config/config.yaml` —
  `false` (the default) means the EMS behaves exactly as it did before this
  feature existed.
- Companion documents: [`ems_control.md`](ems_control.md) (the manual control
  path this builds on), `EMS/README.md`, root `README.md` §6b.

---

## 0. The four rules

Everything below follows from these. They are enforced in code and covered by
tests (`EMS/tests/test_strategy*.py`).

| # | Rule | Why |
|---|---|---|
| 1 | **Manual always wins.** A control left in *Manuel* on the control page ignores the script; the request is dropped and reported as a *conflict*. | The operator must never be surprised. A script may address three devices while only one has been handed over — the other two simply warn. |
| 2 | **Declarative.** Each cycle the script states the **complete** desired state. A control in *Automatique* for which it requests nothing is **released**. | A crashed, stopped or half-written script releases the hardware instead of freezing a stale setpoint. |
| 3 | **No I/O in the script.** It reads a snapshot and records intentions; the EMS applies them through the same path the web sliders use. | A hung script can be abandoned mid-cycle with no half-written Modbus transaction, and a strategy is unit-testable without hardware. |
| 4 | **Off means off.** `strategy.enabled: false` loads no script, reads no pilot file, publishes nothing extra. | Rolling back is one flag and one restart. |

---

## 1. Who drives what — the *pilotage* switch

Every **control** (a device's controllable subsystem: SMA `battery` / `pv`,
Sigen `ess` / `ev`, Ambibox's sole control) is in one of two modes:

| Mode | Meaning |
|---|---|
| **Manuel** (default) | The operator drives it from the control page — sliders, schedule, override file. The script is ignored on this control. |
| **Automatique** | The site strategy drives it. The manual handles stay visible (you must still *see* what the strategy applies) but are inert, and the override-file entry for that control sleeps. |

The switch sits in the header of the consigne timeline on the control page, next to
the measurement chips — two buttons, nothing else. It is **not rendered at all**
when the EMS runs no strategy, so the page keeps its original shape.

Switching mode, in either direction, **releases that control** (its manual
override entry is set to `mode: none`). Coming back to manual must not
resurrect a setpoint typed an hour earlier, and handing a control over while a
manual setpoint is active would leave a contradictory entry in the file.

The map lives in its own small file on the EMS host — `EMS/data/pilot.yaml`:

```yaml
sma_b49:
  battery: auto
  pv: manual
sigen_b49:
  ess: manual
  ev: manual
ambibox_b49: manual        # single-control device — flat string
```

Deliberately **not** inside `override.yaml`: that file keeps its exact
pre-existing meaning (*what* the setpoint is), so `sc.py` — which regenerates
it wholesale from the template — cannot silently flip a control back to manual.
A missing or unreadable pilot file means **everything is manual**.

---

## 2. What a script looks like

A plain Python module. It may define anything a module can (functions,
classes, constants); the EMS only requires `step(ems)`, and calls `setup(ems)`
once per (re)load if it exists.

```python
def setup(ems):
    ems.state.setdefault("cycles", 0)
    ems.log("stratégie B49 chargée")


def step(ems):
    soc = ems.read("sma_b49", "battery_soc")
    bat = ems.control("sma_b49", "battery")

    if not bat.auto or soc is None:
        return                       # nothing requested = released

    if ems.prices.is_cheap() and soc < 90:
        bat.charge(2000, target_soc=90, note="heure creuse")
    elif ems.prices.is_expensive() and soc > 20:
        bat.discharge(2000, target_soc=20)
        ems.set_interval(5)          # watch this more closely while it lasts
```

A second, complete example is `EMS/config/strategy.b49.dayahead.py`: day-ahead
arbitrage on both batteries, with the economics worked out in its header (why a
behind-the-meter battery must *never* export, and what spread makes charging
worthwhile) — but with discharge capped at the site's measured consumption.
Its behaviour is pinned by `EMS/tests/test_strategy_dayahead.py`. It ran on B49
from 2026-08-26 to 2026-08-27, until the site turned out to be so lightly
loaded (~140 W by day) that the cap made every peak decision "rien à faire".

**Since 2026-11-25 B49 runs `EMS/config/strategy.b49.autoconso.py`**: the
house of the overview page (`docs/ems_overview.md`) in self-consumption —
a simulated household, the car first on the PV surplus then the SMA battery,
the battery covering the deficit, driven through ONE setpoint (SMA AC output
= house + car). Pinned by `EMS/tests/test_strategy_autoconso.py`.
For the extreme-price days of 3–5 Dec 2026 both sites ran dated variants that
are the usual scripts outside their window: `strategy.b52.optim.py` (a
dynamic-programming optimiser on the Sigenstack) and
`strategy.b49.autoconso_v2g.py` (ID. Buzz V2G cycles). Results, +154 € net, in
`docs/tests/2026-12-03_extreme_prices.md` (site repository).
Before that, **from 2026-09-03, B49 ran `EMS/config/strategy.b49.arbitrage2.py`
(v3b)**: pure **retail-price
arbitrage** — consumption is out of the loop. One gain formula, evaluated at
buy and sell time, valuing the returned MWh at **retail**:
`gain = p_achat(p_pointe) − p_achat(p_creux)/η ≥ 10 €/MWh` (operator's
choice; the caveat — exported energy earns only `p_DAM − 5` — is documented
in the script header). Cheap tier of the [−6 h, +24 h] price window → both
batteries charge from the grid; expensive tier → the SMA discharges at full
power (export included) while the Sigen ESS is *released* — its firmware
ignores discharge commands, but released, its own logic feeds a load if one
exists (a plugged-in car). Flat markets and missing prices release
everything; the meter only bounds charging headroom; the journal line always
reflects the actual decision. Its behaviour is pinned by
`EMS/tests/test_strategy_arbitrage2.py`. History: v1 (retail-valued but
import-blind) exported 6 kWh at a loss — v3a (02-09) over-corrected with an
injection-priced gain that no real market day ever satisfies (permanently
inert for a day, `B49_strategy_review_2026-08.md`) — v3b keeps the retail
valuation the operator asked for. Full evidence and bench results in
`docs/B49_strategy_review_2026-08.md` (site repository).

The fully commented reference lives in **`EMS/config/strategy.b49.sample.py`**
(and `strategy.b52.sample.py`), which is what a fresh EMS installs as its first
script. That file is the model shipped with the code; the live script is
`EMS/data/strategy.<site>.py`, which a deploy never overwrites.

### 2.1 API reference (`ems`)

Implemented in `EMS/src/smartcampus_ems/strategy/api.py`.

**Measurements** — device and channel names are exactly those of
`EMS/config/devices.<site>.yaml` and of the monitoring pages.

| Call | Returns |
|---|---|
| `ems.read(device, channel, default=None)` | last known value, `default` if absent/null |
| `ems.age(device, channel)` | seconds since that value was read (`None` if never) |
| `ems.has(device, channel)` | `True` when a non-null value exists |

A channel name the EMS has never published is reported **once**, in the journal
and in the web console (`eem_b49 ne publie pas de canal 'p_total' — connus : …`).
A typo would otherwise read as `None` forever and the strategy would silently do
nothing — the worst failure mode there is. A channel that exists but reads null
this cycle (unreachable device) stays quiet: that is an outage, not a mistake.
| `ems.devices` | tuple of devices that reported at least once |
| `ems.channels(device)` | tuple of that device's channels |

Values are the **last known** ones, not "this cycle only": one missed Modbus
poll must not make a SoC vanish mid-decision. Use `ems.age()` to refuse acting
on something stale.

**Controls** — `ems.control(device, control)`; `control` may be omitted on
single-control devices.

| Member | Meaning |
|---|---|
| `.auto` / `.pilot` | is this control handed to the strategy? |
| `.measured` | last measured power, slider convention (**+ = charge**) |
| `.soc` | last SoC of this control (%) |
| `.kind` | `"power"`, `"switch"`, `"temperature"` or `"mode"` |
| `.min` `.max` `.unit` `.label` `.modes` | from the device YAML / driver |
| `.applied` | setpoint currently in force, whatever its source |
| `.charge(v, target_soc=None, note="")` | charge / absorb `v` (≥ 0) |
| `.discharge(v, target_soc=None, note="")` | discharge / export `v` (≥ 0) |
| `.limit(pct)` | curtail (SMA `pv`) |
| `.power(signed)` | `>0` charge, `<0` discharge, `0` release — `0` W on a `zero: hold` control (Sigen DC chargers), like the slider |
| `.on()` `.off()` | a switch. Off is a setpoint; `.release()` lets go |
| `.set_temperature(v)` | °C, decimals kept |
| `.set_mode(mode)` | one of `.modes` |
| `.action(mode)` | value-less action (`wake`, `charger_on`, `remote_ems`…) |
| `.release()` | explicitly request nothing (same as not calling anything) |

Values are **clamped** to the YAML slider bounds with a warning in the console.
An unsupported mode, or a value that is not a number (NaN included), raises
`StrategyError`, reported as a script error rather
than crashing anything. Two calls on the same control in one cycle: the last
one wins.

`target_soc` is the same stop condition as the web SoC window: the request is
dropped as soon as the control's SoC reaches it (charge ≥, discharge ≤). For a
script request this only drops the request — it never writes into the
operator's override file.

**Prices** (`ems.prices`, €/MWh — see §4):
`available`, `now`, `next`, `at(when)`, `series`, `today`, `window(hours)`,
`rank(when, hours=24)` (0 = cheapest slot of the window), `cheapest(n)`,
`most_expensive(n)`, `is_cheap(quantile=0.25)`, `is_expensive(...)`, `stats`,
`updated_at`, `source`, `error`.
**Always handle the unavailable case**: no network, no data, `now is None`.

**Housekeeping:** `ems.now` (site-local naive datetime), `ems.site`,
`ems.log(msg, level="info")` (journal **and** the web console),
`ems.state` (dict kept across cycles *and* across script edits),
`ems.interval`, `ems.set_interval(seconds)` (§3),
`ems.controls`, `ems.auto_controls()`, `ems.any_auto()`.

### 2.2 Editing it

**In the browser** — `/controlb49/script.html`:

- a plain textarea with a line-number gutter (no editor library, nothing from a
  CDN), `Tab` = 4 spaces, `Ctrl+S` = save;
- a **components palette** on the right, built from the real device registry
  and the live telemetry channels: click an entry to insert the exact accessor
  (`ems.read("sma_b49", "battery_soc")`) at the cursor. Type in its search box
  and press `Enter` to insert the first match — that is the autocompletion, and
  it costs no dependency;
- **Enregistrer** pushes to the EMS, which **compiles the file before
  installing it**: a syntax error is refused with file/line/column, the
  previous script keeps running, and clicking the error jumps to the line;
- **Relire depuis l'EMS** fetches the file actually on the host (someone may
  have used `nano`); **Relancer** reloads it / clears a suspension;
- **Versions…** restores any of the last 20 saved versions into the editor;
- the **console** shows `ems.log()` lines, the last traceback, the cycle
  duration and the price-feed status.

**On the EMS host** — `nano ~/smartcampus/EMS/data/strategy.b49.py`. The file is
re-read automatically when its mtime changes; no restart needed.

Both paths edit the same file. The EMS is the authority: the website stores
versions for history and convenience, never for execution.

---

## 3. Cadence — how fast the EMS runs

Three different rates, deliberately decoupled:

| Rate | Set by | Default | Effect |
|---|---|---|---|
| **Poll / control cycle** | `poll_interval_s`, or `strategy.poll_interval_s` while a strategy runs, or `ems.set_interval()` at runtime | 60 s (15 s is a sensible strategy base) | how often devices are read **and** the strategy decides |
| **One device, less often** | `interval_s` on the device in `devices.<site>.yaml` | every cycle | a slow or fragile device is read at most this often (never faster than the cycle); aggregates use its last reading |
| **Telemetry publication** | `telemetry_interval_s` | = the configured poll interval | how often readings are pushed to MQTT → MySQL |
| **Setpoint hold refresh** | `setpoint_refresh_s`, per device | 30 s (Ambibox 2 s) | how often an active setpoint is re-sent to the hardware |

`ems.set_interval(5)` is **declarative like everything else**: it applies to the
next cycle, and a cycle that does not call it falls back to the base interval.
A fast mode therefore has to be re-asserted while it is needed and ends by
itself when the condition disappears. Bounds: `strategy.min_interval_s` …
`max_interval_s` (2 s … 900 s); the value is clamped with a warning.

**Why publication is decoupled.** Driving the loop at 2 s multiplies the Modbus
reads by 30 — that is the point — but it must not multiply the
`ems_readings` write rate by 30 as well. So telemetry goes out on its own
cadence, **plus immediately** whenever something changed that an operator would
want to see at once: an alert appearing or clearing, or a control engaging,
releasing or changing mode (a mere value retune — every few seconds for a
self-consumption strategy — rides the setpoint mirror only, since 2026-11-25). With the default configuration (60 s polls, no strategy) a publish
happens on every cycle, exactly as before.

**Honest limits of "fast reaction".** The strategy only sees the world once per
cycle. At a 60 s base cadence, an event is noticed up to 60 s late and *then*
`set_interval(5)` takes effect — the ladder does not make the first detection
faster. To react quickly to an event you must already be polling quickly; pick
`strategy.poll_interval_s` accordingly (10–15 s is a good compromise for B49).
A poll that takes longer than the interval is logged once and the loop simply
runs back-to-back.

**What speeds up with the loop, and what does not:**

- ✅ Modbus reads and the strategy decision (the whole point).
- ✅ Setpoint application — a new setpoint is written immediately when it
  changes, not on the hold timer.
- ✅ The per-device hold refresh, which already has its own (shorter) interval —
  the Ambibox's 2 s rewrite is unaffected by the poll cadence.
- ➖ **Operator** commands from the web: those still cross the server bridge
  (≈ 3 s poll) — see [`ems_control.md`](ems_control.md) § latency. The
  strategy path has **no server hop at all**: it runs on the EMS host, so it is
  the fast path by construction.
- ➖ Telemetry publication, on purpose (above).

---

## 4. External variables (day-ahead prices)

`EMS/src/smartcampus_ems/signals/` is the pattern for any input the site cannot
measure — prices now, weather forecasts or occupancy later. Rules:

- **never on the control thread** — a background thread refreshes, the loop
  reads an in-memory snapshot;
- **always degrade** — no network, no key, an HTTP 500 → the last cached value;
  if there is none, `ems.prices.available` is `False` and the strategy copes;
- **cache on disk** (`data/signals/dayahead.json`) so a reboot with the WAN
  down still knows today's prices;
- **local naive time** for slot start times, per the project convention.

Configuration (`EMS/config/config.yaml`):

```yaml
signals:
  dayahead:
    enabled: true
    source: energy_charts      # or: file
    zone: BE
    refresh_s: 3600
    cache: data/signals/dayahead.json
    publish_device: signals_b49
```

`energy_charts` is <https://api.energy-charts.info/price?bzn=BE> — free, no API
key, no registration, CC BY 4.0, quarter-hourly for the Belgian zone. It needs
**outbound HTTPS from the EMS host**; if that is blocked, set
`source: file` and point `file:` at a JSON someone else keeps up to date
(`{"slots": [["2026-08-26T00:00", 42.1], …]}`).

With `publish_device` set, the price is published as ordinary telemetry on a
virtual device (`signals_b49.dayahead_eur_mwh`, `…_next_…`, `…_day_min_…`,
`…_day_max_…`, `dayahead_age_s`) — so it lands in `ems_readings` like any
measurement and is plotted by the *B49 — Signaux externes (prix)* monitoring
page. Migration `021` gives those channels their labels.

> Prices are a **market signal, not a tariff**. What a kWh is actually worth at
> B52 (network charges, taxes, VAT, injection) is derived in
> `docs/B52_marginal_price.md` (site repository); a strategy that optimises
> money should use those formulas on top of `ems.prices`.

---

## 5. Architecture

```
                          EMS host (the Pi)
  ┌──────────────────────────────────────────────────────────────────┐
  │  collector loop, once per cycle                                  │
  │    1. read devices (Modbus)            ─┐                        │
  │    2. aggregates + external signals     ├─ snapshot              │
  │    3. run step(ems) in a worker thread ─┘   (no I/O in the script)│
  │    4. arbiter: manual ⨝ script ⨝ pilot  →  desired setpoints     │
  │    5. apply / hold / restore  (unchanged path)                   │
  │    6. publish telemetry (own cadence) + setpoint mirror          │
  └──────────────────────────────────────────────────────────────────┘
        ▲ script_put / script_get / script_reload / pilot      │ mirror
        │ (MQTT command, existing session)                     ▼ (+ _strategy)
  ┌──────────────────────────────────────────────────────────────────┐
  │ server: ems_commands queue → bridge → MQTT ; ems_setpoint mirror │
  └──────────────────────────────────────────────────────────────────┘
        ▲ POST script-api.php / api.php?action=pilot           │ GET
  ┌──────────────────────────────────────────────────────────────────┐
  │ browser: /controlb49/ (pilot switch) · …/script.html (editor)    │
  └──────────────────────────────────────────────────────────────────┘
```

### 5.1 Transport — nothing new was added

Both new paths ride infrastructure that already existed, which is why this
feature needs **no new MQTT topic and no bridge change**:

- **Commands** go through the existing `ems_commands` queue. The script verbs
  use the reserved pseudo-device **`_ems`** (site-level, not a dkey);
  `pilot` is an ordinary command on a real device. The bridge forwards
  `params` verbatim and already did.
- **Status** rides the existing `smartcampus/<site>/setpoint` mirror, under the
  reserved key **`_strategy`** of the `setpoints` object — which the bridge
  stores verbatim in the `ems_setpoint` JSON column. Consumers skip keys
  starting with `_`. The EMS republishes the mirror on any change and at least
  every 30 s, so the web console refreshes on its own with one cheap `SELECT`
  and no command round-trip.

| Verb (`device: _ems`) | Effect |
|---|---|
| `script_put` (`params.body`, `params.sha256`) | compile, then install and load; refuses a broken script with file/line/column |
| `script_get` | returns the live script text in `result` |
| `script_reload` | re-read the file, clear a suspension |
| `script_status` | returns the full status JSON in `result` |

| Command on a real device | Effect |
|---|---|
| `pilot` (`params.control`, `params.pilot`) | write `data/pilot.yaml` + release that control |

### 5.2 Safety ladder

Nothing a script does may take the EMS down.

1. **Compile before install.** A new script is `compile()`d first; a syntax
   error is reported and the previous script keeps running.
2. **Isolated namespace**, and `ems` performs no I/O.
3. **Time budget.** `step()` runs in a worker thread with a deadline
   (`strategy.timeout_s`, 5 s). Past it the cycle is abandoned — its requests
   discarded, the previous ones held — and no second thread is started while
   the first is still stuck.
4. **Error ladder.** A failing cycle **holds** the last good request set. After
   `strategy.max_errors` consecutive failures (3) the strategy is
   **suspended**: every `auto` control is released, an alert is raised
   (`ems_alerts` → monitoring banner) and the editor says so. Saving the script
   again, or *Relancer*, resumes it.
5. **Master switch**, §0 rule 4.

### 5.3 Files

| File | Side | Role |
|---|---|---|
| `EMS/src/smartcampus_ems/strategy/model.py` | EMS | `ControlInfo`, `Request`, pilot/source constants |
| `…/strategy/pilot.py` | EMS | the pilot map (`data/pilot.yaml`) |
| `…/strategy/api.py` | EMS | the `ems` object handed to `step()` |
| `…/strategy/arbiter.py` | EMS | manual ⨝ script merge — **manual wins** |
| `…/strategy/runtime.py` | EMS | load / compile / run, timeout, error ladder, log ring |
| `…/strategy/registry.py` | EMS | control index = device YAML ⨝ driver `controls()` |
| `…/signals/dayahead.py` | EMS | day-ahead price service (fetch, cache, snapshot) |
| `…/override.py` | EMS | reconciliation now merges both layers; mirror carries `source` + `mode` |
| `…/collector.py` | EMS | runs the strategy, dynamic cadence |
| `…/command_handler.py` | EMS | `_ems` verbs, `pilot` |
| `EMS/config/strategy.b49.sample.py` · `.b52.` | EMS | commented model scripts (installed into `data/` once) |
| `EMS/config/strategy.b49.dayahead.py` | EMS | worked example: day-ahead arbitrage on both B49 batteries |
| `EMS/config/strategy.b49.arbitrage.py` | EMS | v1 (2026-08-27→31), kept as a rollback — price-only, nominal-power peaks, retail-valued (wrong) |
| `EMS/config/strategy.b49.arbitrage2.py` | EMS | **live since 2026-09-03 (v3b)** — pure retail-price arbitrage: retail-valued gain, SMA export at profitable peaks, ESS released |
| `docs/B49_strategy_review_2026-08.md` | docs | the log/evidence review that produced v2 |
| `EMS/config/config.sample.yaml` | EMS | `strategy:` and `signals:` blocks |
| `includes/ems_devices.php` | server | shared YAML parser, device list, `ems_enqueue()`, strategy status |
| `control/api.php` | server | `?action=pilot`, pilot state in `?action=devices` |
| `control/script-api.php` | server | editor backend (state, save, pull, reload, versions) |
| `control/script.html` · `assets/js/ems-script.js` · `assets/css/ems-script.css` | website | the editor (served at `/controlb49/script.html`, `/controlb52/…`) |
| `assets/js/ems-control.js` · `assets/css/ems-control.css` | website | the pilot switch |
| `EMS/config/web.<site>.yaml` | website | *B49 — Signaux externes (prix)* page |
| `sql/migrations/020_ems_scripts.sql` | server | script version history |
| `sql/migrations/021_signals.sql` | server | virtual `signals_*` devices/channels |
| `EMS/tests/test_strategy.py` · `test_strategy_collector.py` | both | unit + collector integration tests |

---

## 6. Milestones and how each was verified

Everything below is implemented. The test commands are the ones to re-run
after any change.

```bash
python3 -m unittest discover -s EMS/tests -v        # 92 tests, workstation or Pi
```

| # | Milestone | Verified by |
|---|---|---|
| **M1** | Runtime: load/compile/run a script under a time budget and an error ladder; control index built from the real registry | `RuntimeTest`, `ControlIndexTest`, `SampleScriptTest` |
| **M2** | Arbitration: manual wins, declarative release, pilot file | `ArbiterTest`, `PilotFileTest`, `OverrideIntegrationTest` |
| **M3** | Script-facing API: clamping, bounds, prices, `set_interval` | `ContextApiTest`, `PricesViewTest` |
| **M4** | External variables: fetch, parse, cache, degrade | `DayAheadParsingTest` + a live fetch (§7.2) |
| **M5** | Cadence: dynamic interval, decoupled publication, alert-driven publish | `CollectorStrategyTest.test_fast_cycle_*`, `…_interval_reverts_*`, `…_alert_change_*` |
| **M6** | End-to-end on the collector: `pilot` command, `script_put/get/status`, suspension releases the hardware | `CollectorStrategyTest` (whole class) |
| **M7** | Web: pilot switch, editor, palette, console | §7 field checks |

### 6.1 Field test plan (on the real installation)

Run in this order; each step is safe to stop at.

1. **Feature off.** Deploy with `strategy.enabled: false`. the control page shows no
   pilot switch; setpoints, schedule and history behave as before.
   `journalctl -u smartcampus-ems` shows no `strategy` line.
2. **Feature on, nothing handed over.** Set `strategy.enabled: true`, restart.
   The sample script is installed into `data/strategy.b49.py` and logs one line
   per cycle. `/controlb49/script.html` shows *en marche*; every control is
   *Manuel*; no setpoint moves.
3. **Conflict warning.** Edit the script to request something on a manual
   control. The console and the monitoring banner report the ignored consigne;
   the hardware does not move.
4. **Hand one control over.** On `/controlb49/`, switch **SMA · Batterie** to
   *Automatique*. Check: the manual sliders grey out, the override entry is
   cleared, and within one cycle *Override actif* shows the script's setpoint
   with *piloté par la stratégie du site*. Confirm on the hardware
   (`sc.py status`, live readings card) — **`done` ≠ obeyed**.
5. **Take it back.** Switch to *Manuel*: the control is released, the strategy's
   requests become conflicts, and manual sliders work again.
6. **Broken script.** Save a script with a syntax error → refused, line
   reported, the previous one still runs. Then save one that raises → after 3
   cycles the strategy suspends and every auto control is released.
7. **Prices.** Enable `signals.dayahead`, restart, and check the *B49 — Signaux
   externes (prix)* monitoring page and the console's price line.
8. **Cadence.** Have the script call `ems.set_interval(5)`; the journal logs the
   change and the poll rate follows. Check that `ems_readings` does **not**
   grow 12× (telemetry stays on its own cadence).

---

## 7. Install, deploy, rollback

### 7.1 Deploy

```bash
EMS/deploy/deploy.sh --push
```

That pushes the website, applies migrations `020` + `021` (and now lints every
PHP file before touching the database), and rsyncs + restarts the EMS. **No
bridge change and no root step are required** — the command and status paths
reuse the existing queue and mirror.

Then, on the EMS host, enable the feature in `EMS/config/config.yaml` (that
file is not deployed — it holds credentials):

```yaml
strategy:
  enabled: true
  poll_interval_s: 15
signals:
  dayahead:
    enabled: true
```

```bash
sudo systemctl restart smartcampus-ems
journalctl -u smartcampus-ems -n 30
```

The first start creates `data/strategy.b49.py` from the shipped sample and
`data/pilot.yaml` with every control on `manual`.

### 7.2 Quick checks

```bash
# the price source is reachable from the EMS host
curl -s 'https://api.energy-charts.info/price?bzn=BE' | head -c 120

# the strategy is alive and what it decided
journalctl -u smartcampus-ems -f | grep -i strateg

# the whole test suite
python3 -m unittest discover -s EMS/tests
```

### 7.3 Rollback

Three levels, from softest to hardest:

1. **One control** — switch it back to *Manuel* on the control page.
2. **The whole strategy** — `strategy.enabled: false` in
   `EMS/config/config.yaml` + `systemctl restart smartcampus-ems`. Every auto
   control is released on shutdown of the feature and the EMS returns to the
   manual-only behaviour. Nothing else changes: the override file, the queue,
   the mirror and the web pages are the same as before.
3. **The code** — `git revert <commit> && EMS/deploy/deploy.sh --push`. The
   `ems_scripts` table and the `signals_*` device rows can stay (they are inert
   without the feature); `data/strategy.*.py` and `data/pilot.yaml` are ignored
   by an EMS that does not know about them.

---

## 8. Troubleshooting

| Symptom | Meaning / check |
|---|---|
| No pilot switch on the control page | the EMS publishes no `_strategy` block — `strategy.enabled` is false, or the EMS has not restarted, or the mirror is stale (check `?action=setpoint`) |
| Editor says *stratégie désactivée sur l'EMS* | same cause; the editor refuses to save rather than queue a command nobody will honour |
| Save stays *pending* | the bridge is down (`journalctl -u smartcampus-ems-bridge`) or the EMS is offline; commands are **not** replayed after downtime, by design |
| Save `failed` with a line number | the EMS compiled the script and refused it — click the console to jump to the line; the previous script is still running |
| Strategy *suspended* | 3 consecutive failures; every auto control was released. Fix the script and save, or press *Relancer* |
| A consigne is ignored | that control is in *Manuel* — rule 1. The banner and the console name it |
| The script runs but the hardware does not follow | the usual suspects, unchanged: Eniris still controls the device; Ambibox manual charge in sid-os; Sigen firmware < V2.9 for the EV limits. See [`ems_control.md`](ems_control.md) §6 |
| `ems.prices.available` is False | the EMS host cannot reach `api.energy-charts.info` (proxy/firewall) — check the console's price line, then switch to `source: file` |
| SoC stop never fires | that control's `soc.channel` has no live value; the request runs until the script stops asking |
| Poll cycle warning in the journal | a cycle took longer than the interval — raise `set_interval`, or reduce the number of polled channels |

---

## 9. Deliberate limitations & future work

Recorded here rather than half-built. See also
`docs/implementation_plan.md` (site repository).

- **No event-driven wake-up for the strategy.** It decides once per cycle;
  reacting in under a second would need a device-side event (a Modbus
  interrupt or an OCPP notification) feeding the wake event the command path
  already uses. §3 explains why the current ladder is honest but not instant.
- **`sc.py` does not manage the pilot map or the script.** Use `nano` on the
  host or the web editor. Adding `sc.py pilot` / `sc.py strategy` would be a
  small, self-contained addition.
- **One script per site, one site per host.** A multi-site EMS would need the
  runtime keyed by site — the code is already parameterised by
  `strategy.path`.
- **The editor is a textarea.** No syntax highlighting, no real
  autocompletion beyond the palette. Deliberate: any of those means a CDN
  dependency or a bundler, which this project does not have. If it ever
  becomes worth it, CodeMirror 6 dropped in behind the same save path would be
  contained.
- **Script status polling is a `SELECT`, not a push.** Good enough at 10 s. A
  `smartcampus/<site>/script/status` topic + a bridge subscription would make
  it live, at the cost of a bridge change.
- **B52 strategies are untested on hardware.** B52 *is* controllable since the
  per-site control pages landed (5 DC chargers, the Sigenstack ESS, the three
  SolarEdge PV limits — `EMS/config/devices.b52.yaml`), and the strategy layer
  exposes all of them. But no B52 strategy has been run: the shipped
  `strategy.b52.sample.py` only observes, and the SolarEdge PV limit is itself
  marked *non testé* in `docs/ems_control.md`. Hand a B52 control to a script
  only after the manual page has been shown to drive it.
- **No back-test harness.** A strategy can be unit-tested by hand
  (build a `StrategyContext`, call `step`, inspect `ctx.requests` — see
  `SampleScriptTest`), but there is no replay of historical telemetry. That
  would be the natural next tool, and `ems_readings` already holds everything
  it needs.
