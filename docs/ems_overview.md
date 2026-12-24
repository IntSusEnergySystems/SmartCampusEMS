# Overview pages — `/control<site>/overview.html`

> **B49 and B52** in the examples are two real installations, a domestic lab and a university
> building; their files are in [`tests/fixtures/sites/campus/`](../tests/fixtures/sites/campus/README.md).

Two live, self-explanatory pages for showing the installation to visitors
(designed to sit on two 1920×1080 screens, one above the other), each with the
few controls that matter on that site. Same Basic Auth as the control pages
(configured by the host site). This page describes those two; what a page shows is
configuration: [web_config.md](web_config.md).

| Page | Story | Controls |
|---|---|---|
| **B49 — Maison, autoconsommation** | A typical house: PV + battery behind the SMA hybrid inverter, a car on the Ambibox bidirectional charger, the grid. The household consumption is **simulated** (a measured household year, 2 750 kWh/yr, replayed minute by minute); everything else is measured. | SMA battery, Ambibox — each *Automatique / Manuel* + the control bar of `/controlb49/` |
| **B52 — Bâtiment, arbitrage de prix** | The building, its PV, the 193 kWh Sigenstack doing price arbitrage, 10 AC + 5 DC chargers (cars connected, power), the grid with the buy / sell price. | Sigenstack (*Automatique / Manuel* + bar). AC and DC chargers are shown **locked on automatic** (Eniris / OCPP server own their caps — a manual hand-over would conflict) |

## 1. What is on the page

- **Diagram** (SVG). Nodes around a hub (the switchboard / TGBT). Every link
  carries moving dots: direction = flow direction, line width and dot speed ∝
  √power, plus a chevron at mid-length so the direction also reads on a still
  image. Values are always **positive** with a word for the direction
  (*soutirage / injection*, *en charge / en décharge*). Batteries show SoC
  and kWh, the car its SoC, the grid the **buy** price
  `(1+λ)·1,21·(p_DAM + 91,07)` and the **sell** price `p_DAM − 5`
  (c€/kWh), the chargers one slot per charge
  point (dashed = no contact, outlined = free, tinted = car connected, solid
  pulsing = charging). Clicking a node opens its detail in a new tab: the
  control page on that device (`#dkey/control` deep link, added to
  `ems-control.js`) for the controllable ones, the Monitoring page otherwise
  — chargers link to Monitoring only, never to a control that could conflict.
- **Controls, beside their node, without a frame.** The drawing spans the
  full width; each control sits on the free margin right next to the element
  it drives (B49: the battery left of the house, the car under the car; B52:
  the battery on the left, each charger fleet right of its node):
  *Automatique / Manuel* (= `api.php?action=pilot`, the switch of the control
  page) and the « Maintenant » line of `/controlb49/` — SoC floor, slider with
  the measured marker, SoC ceiling, value, ✓ / ↺ — through the **same**
  `api.php?action=set|clear` with the same payload, plus one line saying the
  setpoint in force. In *Automatique* the bar is inert and shows what the
  device does. HTML in an SVG `<foreignObject>`, so it scales with the
  drawing. When the device *cannot* follow a consigne the state line turns
  red and says why instead — today only the Ambibox: a session the car opened
  as **direct charge** (it then ignores every setpoint; remedy: set the car's
  charging mode to bidirectional, then replug) or a borne in error (`replug_required`), see
  `docs/V2G_charging.md` (site repository) §8 (2026-11-26: a 7 kW discharge set
  here was silently ignored for 20 min). Nothing else on the screen: no rule text, no legend — key figures
  only.
- **Plot** — today, 00:00 → 24:00 on both pages so the screens line up.
  B49: stacked areas (production above 0: PV, battery discharge, V2G, grid
  import; consumption below: battery charge, car charge, export) and the house
  consumption as a black line, with **SCR** (PV − export) / PV and **SSR**
  (house + car − import) / (house + car) computed **over the window on
  screen** — since midnight, or the last 10 minutes in « Mode rapide » — and
  labelled as such. B52: the buy price (stepped) and the battery power (+ charge
  teal, − discharge brick), with the average price at which the battery bought
  and gave back its energy today. **In « Mode rapide »** the plot switches to
  the last 10 minutes with one marked point per EMS sample (5 s B49, 10 s
  B52), ticks on whole minutes: the stored ~60-s rows (`?action=recent`) as a
  start, then the live samples from a **history shared by every window**: the
  server appends each new live block once to a small temp file (≤ 15 min, the
  plotted channels, `flock`-protected — never MySQL) and each window asks only
  for the samples newer than its last one (`state&since=T`). Two windows, or a
  window back from the background, therefore draw exactly the same points
  (2026-11-26: two B49 windows showed different plots when each kept its own
  history in memory). It switches back to the day when the mode ends. A dashed line marks *now*.
- **Mode rapide** (header switch). See §3.

## 2. Data path — nothing new is stored

```
Pi  ── telemetry (60 s) ──► ems_readings / ems_latest ─┐
    ── setpoint mirror ──► ems_setpoint (1 row/site) ──┤  `_live` block in burst
                                                       ▼
            control/overview-api.php?action=state   (15 s; 2–3 s in burst)
            control/overview-api.php?action=day     (load + every 10 min)
            control/api.php?action=devices|set|clear|pilot  (shared with /control*/)
```

- `state`: `ems_latest` of the site overlaid with the mirror's `_live` block
  when fresher, pilot + applied setpoint of the page's controls, strategy
  state, the current day-ahead slot (server cache of `includes/billing.php`,
  same as `/recharge/`), and on B52 an OCPP summary of the 15 chargers
  (`stevedb`, connector state + Autel `Power.Active.Import`, **file-cached
  10 s** so two screens polling cost SteVe one round per 10 s).
- `day`: one bucketed (2 min) range scan per plotted channel since local
  midnight + today's prices. The page refines the current bucket with the
  live samples it receives — in memory only.
- B49 balance (the same formulas in the strategy and in the page):
  `PV = sma.ac_power + sma.battery_power` (AC terms — the balance closes
  exactly), `car = −ambibox.ac_power`, `house = signals_b49.house_demand_w`,
  **`grid = house + car − sma.ac_power`** — the grid of the *simulated*
  house, not the real meter (`eem_b49`, still on Monitoring).
- B52: `grid`, `pv`, `charger_dc` from `eniris_b52`, battery from
  `sigen_b52_stack.ess_power`, AC chargers from OCPP, and
  `building = grid + pv − battery − DC − AC` recomputed with the OCPP AC
  power (Eniris' `charger_ac` has been frozen since 2026-10-15).

## 3. Mode rapide (live burst)

The switch queues `_ems`/`burst` with `params.full` (`overview-api.php
?action=burst`, renewed by the page every few minutes while it is shown and
on, stopped by the switch). On the EMS (`command_handler.py`, `scheduler.py`, **real-time mode
only**, `realtime: true` in the Pi's `config.yaml`):

- the **full cycle** — every device, aggregates, the strategy — runs every
  `interval_s` (B49 5 s, B52 10 s; bounds 3–30 s) for ≤ 15 min;
- each fast cycle's readings ride the **setpoint mirror** under the reserved
  key `_live` — one UPSERTed row per site, **no `ems_readings` rows**;
  telemetry keeps its own cadence (`telemetry_interval_s`);
- `stop` ends the window at once.

So burst makes both the plots and the control faster (the B49 strategy
decides every 5 s) without growing the database. Side change that makes this
true: a setpoint *value* retune no longer forces a telemetry publish — only a
control engaging, releasing or changing mode does (`_engagement_key`); the
value rides the mirror immediately anyway.

Load during a burst: B49 ≈ 15 Modbus requests / 5 s on the house LAN; B52 a
full cycle every 10 s (≈ 12 requests on the stack gateway — the budget of
`docs/realtime.md` §4) and one ~10 kB mirror upsert per cycle.

## 4. The simulated house

**The household** — `EMS/src/smartcampus_ems/signals/household.py`, config
`signals.household` (see `config.sample.yaml`). Profile
`EMS/config/profiles/household_fr2007_2750kwh.csv.gz`: the UCI *Individual
household electric power consumption* house (Sceaux, France), year 2007,
1-min `global_active_power`, from `TimeSeries_fr_1min.pickle` of the JRC
self-consumption study (`~/JRC/self-consumption/Historical data/`), scaled
×0,282 from 9 738 to **2 750 kWh/yr** (none of the French profiles is near
2,5–3 MWh; the shape is kept). A date maps to the profile day with the same
weekday within ±3 days of the same day-of-year, local wall-clock minute.
Published as `signals_b49/house_demand_w` (migration 031 = its label; also on
the Monitoring page *B49 — Signaux externes*). Tests:
`EMS/tests/test_overview_live.py`.

## 5. Files

| File | Role |
|---|---|
| `control/overview.html` | page shell (kiosk header with the funding logos, the drawing — controls included — and the plot) |
| `web.<site>.yaml` (site repository) | nodes, formulas, controls, plot, texts, logos ([web_config.md](web_config.md)) |
| `control/overview-api.php` | read model (`layout`, `state`, `day`, `recent`) + `burst` |
| `assets/js/ems-overview.js` | everything else: the scenes, the kinds of node, the formulas, the drawing |
| `assets/css/ems-overview.css` | layout (namespaced `.ov-*`, `.dn`, `.dl`, `.dc`, `.dk`); the control bar reuses `ems-control.css` |
| `assets/js/ems-control.js` | `#dkey/control` deep link (initial selection only) |
| `EMS/src/smartcampus_ems/scheduler.py`, `command_handler.py` | live burst |
| `EMS/src/smartcampus_ems/publisher.py` | `_live` mirror block, `_engagement_key` |
| `EMS/src/smartcampus_ems/collector.py` | household signal |
| `EMS/src/smartcampus_ems/signals/household.py` | the simulated household |
| `sql/migrations/031_household_profile.sql` | channel label |

## 6. Deploy / rollback

The pages come with the web part; « Mode rapide » needs `realtime: true` in the `config.yaml` of
the edge computer, a simulated house the `signals.household` block. The pages themselves write
nothing but queue rows. Softest rollback first: switch a control to *Manuel*; `realtime: false`
(burst refused, the page then says so); the previous release.

## 7. Resource use (the screens may be driven by a Raspberry Pi)

The page runs all day, so its cost was measured (2026-11-26, headless
Chromium with software rendering — the closest local proxy for a Pi —
whole process tree, % of ONE desktop core, B49 in burst mode):

| Version | CPU |
|---|---|
| first cut: SVG dots moved 60×/s, card drop-shadows, 0.8 s band transitions | 36 % (B52 42 %) |
| dots on a canvas, 24 fps, no filters | 22 % |
| + DOM written only on change, canvas = links' bounding box | 15 % |
| + no band transition (it repainted the drawing ~0.8 s every refresh) | 7 % |
| **final**: slow dots at **6 fps**, timer → one `requestAnimationFrame` per frame | **6 %** burst / **4 %** normal (B52: 4 % / 4 %) |

What was learnt, for anyone touching the page:

- **Three layers**: static background SVG, a small `<canvas>` with the dots
  only, static foreground SVG (nodes, controls). Nothing but the canvas
  changes between data refreshes.
- **Never** a `requestAnimationFrame` loop that skips frames: it keeps the
  browser producing 60 frames/s (6,4 % vs 3,7 % at 6 fps). Never an SVG
  `filter`, an endless CSS animation or a CSS transition on something that
  changes at every refresh.
- `?fps=N` sets the dot rate (default 6, `?fps=2` on a very weak Pi,
  `?fps=0` = still dots, the chevrons still show the direction). Dot speed
  is capped at a third of the dot spacing per frame, so a low rate never
  strobes.
- Memory: ~150–200 MB of Chromium on top of an empty page (JS heap ≈ 6 MB,
  ~600 DOM nodes) — no growth over time (the plot keeps one day of 2-min
  buckets, live samples only for the last few buckets).
- On the Pi: run Chromium with GPU rasterisation enabled (default on
  Raspberry Pi OS) and one tab per screen; a hidden tab stops animating and
  polling by itself.

## 8. Limits

- The SMA setpoint is the battery power (PV comes on top); a manual
  « charge N W » on the bar now charges N W (the old ~5,3 kW whatever the
  value was an encoding bug, §4).
- Charger caps are display-only (locked automatic). Driving them from here
  would need the Autel/OCPP control that `/recharge/` also waits for.
- Burst needs real-time mode on that Pi; otherwise the switch reports
  « refusée par l'EMS ».
- The B49 house is simulated; the real meter is not on this page.
