# Real-time mode — a badge or a charging session on the pages in seconds

> **B49 and B52** in the examples are two real installations, a domestic lab and a university
> building; their files are in [`tests/fixtures/sites/campus/`](../tests/fixtures/sites/campus/README.md).

In production on the campus since 2026-10-20 (web server and B52), and on B49 since 2026-11-25.

Before this mode, a newly associated badge or a session that had just started
took up to a minute or more to appear on `/recharge/`. Every stage waited for its own clock,
and the waits added up. Real-time mode makes each stage react to the event
itself, without adding one OCPP message and without raising the steady-state
load on Modbus, MQTT or the database.

## 1. The switch — one per machine, off by default

| Machine | Switch | Takes effect |
|---|---|---|
| Web server (`<SERVER>`) | `includes/config.php` → `'realtime' => true` — flip it with `bash ~/public_html/bin/set_realtime.sh true\|false` (as smartcampus: edits the file in place, keeps Apache's access) | pages: next request · badge worker: next cron minute |
| Each edge computer | `EMS/config/config.yaml` → `realtime: true` | `sudo systemctl restart smartcampus-ems` |

**Off means off.** With `false` every machine runs exactly the code paths it ran
before the switch existed: the badge worker does one pass per cron minute in
the same order, the pages refresh as before, the Sigen driver issues the same
per-register reads, command feedback still waits for its PUBACK, a `burst`
request is answered `failed` and changes nothing. Tests pin this down
(`tests/run.php` — *config.sample.php ships the real-time switch OFF*;
`EMS/tests/test_realtime.py` — every `test_off_*`).

**Rollback** = set the switch back to `false` (restart the EMS on a Pi). No
migration, no crontab line, no new service to undo. The three switches are
independent: the server can run real-time with both Pis off — then OCPP
session starts on the B52 Sigen DC chargers queue `burst` commands the Pi
answers `failed` (hidden from the control-page history).

**Full burst (2026-11-25).** The overview pages' « Mode rapide »
(`docs/ems_overview.md` §3) sends `_ems`/`burst` with `params.full`: the
whole cycle — every device, aggregates, the strategy — runs every 3–30 s for
≤ 15 min, and its readings ride the setpoint mirror (`_live`) instead of
telemetry, so `ems_readings` does not grow. Same switch: refused with
`realtime: false`.

## 2. Where the minute went, and what changed

### Badge enrolment and « Ma recharge » (`/recharge/`)

| Stage | Before | Real-time |
|---|---|---|
| Tap / StartTransaction → seen by the site | next cron run: **0–60 s** | the worker watches `steve.log` every second: **≈1 s** (measured 0.7–1.4 s on a test bench) |
| Bound badge → whitelisted in SteVe (second tap accepted) | same pass, after a synchronous `mail()` | same event pass, mail sent *after* the push |
| Transaction written to SteVe's DB but not logged | next cron run | 5 s watermark on `transaction_start`/`transaction_stop` |
| Enrolment page notices the binding | 3 s poll + reload | unchanged (3 s) |
| « Ma recharge » notices a new session | 30 s poll | 5 s for 10 min after the page is opened or shown again, then 30 s; 15 s while a session runs |

### DC charger power (`/controlb52/`, `/monitoring/`, « Ma recharge » on a DC unit)

| Stage | Before | Real-time |
|---|---|---|
| Sigen DC reading after a session start | next 60 s EMS cycle | **burst**: the OCPP start queues `_ems`/`burst`, the bridge forwards it (≤ 3 s), the Pi reads the `burst: true` devices every 10 s for 120 s |
| Effect of a command on a charger (control page) | next 60 s cycle | same burst, opened by the command itself |
| Command « done » on the control page | ~10 s late — feedback published from paho's network thread waited for a PUBACK only that thread could read | immediate (QoS 1 still guarantees delivery) |
| `/monitoring/` EMS pages | 60 s, also in background tabs; DC power chart frozen until a reload | 20 s while visible, paused when hidden; the 1-day DC power chart gains each new reading. The OCPP AC page stays at 60 s (one `ocpp_latest` ≈ 60 stevedb queries) |

## 3. How each piece works

**Badge worker** (`ocpp/rfid_sync.php`). The crontab line is unchanged. With
the switch on, each run takes a `flock` (`/tmp/sc_rfid_sync.lock`), does the
usual full pass, then loops for the rest of its minute (`SC_RT_LOOP_S` = 58 s):

- every second, `sc_rt_log_changed()` stats the log and reads the new complete
  lines. Heartbeats and meter values are dismissed without touching a database;
  an `Authorize` / `StartTransaction` / `StopTransaction` line triggers an event
  pass — log → transactions → whitelist → mails → EMS burst — and two follow-up
  transaction reads (SteVe may commit the row just after logging the frame);
- every 5 s, `sc_steve_tx_watermark()` — one tiny query — catches a session the
  log did not show (log unreadable, `log_command` mode);
- the minute's housekeeping (window expiry, pseudonymisation net) stays in the
  full pass. Revoking a badge or admitting a participant therefore still
  reaches the chargers within the minute.

If the lock cannot be taken (another run still active after 15 s, or no usable
temp dir), the run falls back to the plain single pass — the worst case is the
behaviour without the switch. `php ocpp/rfid_sync.php --once` forces a single
pass by hand.

**OCPP → EMS burst.** A start/stop on a chargeBoxId of `SC_SIGEN_B52`
(`includes/charge_live.php` — the one table that joins the B52 Sigen DC
chargers' OCPP and Modbus identities) queues one `ems_commands` row
`site=b52, device=_ems, command=burst, params={device, charge_box_id, reason,
seconds: 120}`, at most one per site every 30 s (`rfid_sync_state` key
`ems_burst_b52`). The bridge is unchanged; the history of `/controlb52/` hides
`burst` rows. The Autel AC chargers are not polled by the EMS: no burst.

**EMS burst** (`scheduler.py`). A command on a `burst: true` device, or the
`_ems`/`burst` verb, opens a window (default 120 s, at most 600 s, extended by
a new request). Inside it, between full cycles, the collector reads **only**
the `burst: true` devices every 10 s and publishes them as they are — no
aggregates, no alerts (a payload without `alerts` leaves them untouched), no
strategy step, no MAC sweep. The full 60 s cycle is unchanged. Flagged today:
the five B52 Sigen DC chargers, `sigen_b49`, `ambibox_b49`
(`EMS/config/devices.<site>.yaml`).

**Sigen block reads** (`drivers/sigen_hybrid.py`). 31500–31508 (vehicle
voltage … session duration), 30578–30588 (running state … AC power) and
30599–30602 (ESS) are read in one request each, the rated power 31523–31526
once an hour. A B52 DC charger costs **2 requests per cycle instead of 10**.
A span the unit refuses (Modbus exception) falls back to per-register reads
for good; a transport error (unit not answering) skips the rest of that
device's reads for the cycle — one timeout instead of ten. The per-device
`timeout_s` of the registry is honoured.

## 4. Load budget

| Channel | Before | Real-time |
|---|---|---|
| OCPP (chargers ↔ SteVe) | heartbeat 60 s, MeterValues ~30 s | **unchanged** — only the log and the DB are read |
| Site MySQL + stevedb (badges) | 1 pass / min | 1 pass / min + 1 tiny query / 5 s + 1 pass per event |
| Modbus, stack gateway (B52), idle | 47 requests / 60 s (DC 2–5 × 10 + stack 7) | **12 requests / 60 s** (DC 2–5 × 2 + stack 4) |
| Modbus during a burst (≤ 2 min) | — | + 8 requests / 10 s on the gateway (DC 2–5), + 2 / 10 s direct to DC 1 |
| MQTT | ~8 kB / 60 s (B52) | same at idle; + a small payload / 10 s during a burst |
| `ems_readings` | ~95 rows / 60 s (B52) | same at idle; + ~600 rows per 2-min burst |
| `/api/rfid.php?action=charge_live` | 1 / 30 s per open page | 1 / 5 s for 10 min, then 1 / 30 s; paused when hidden |
| `/api/monitoring.php` | 1 / 60 s per open page, hidden or not | 1 / 20 s visible only; OCPP page 1 / 60 s |

## 5. Switching on — order and checks

1. Deploy as usual (switches off — nothing changes). Run `php tests/run.php`
   and `python3 -m unittest discover -s EMS/tests`.
2. **Server:** `'realtime' => true` in `includes/config.php`. Within a minute
   `pgrep -af rfid_sync` shows **one** process living ~58 s; open an enrolment
   window and tap a badge on an Autel: *Badge associé* in a few seconds, the
   second tap starts the session, « Ma recharge » shows it within ~5 s.
   `php ocpp/rfid_sync.php --verbose --once` still works by hand.
3. **Pi B52:** `realtime: true` in `config.yaml`, restart. In the journal: no
   `block read … refused` (else that span is read register by register — note
   it here); command → « done » on `/controlb52/` in ~1 s; a session start on a
   Sigen DC → `Burst ocpp StartTransaction …` in the journal and an
   `_ems`/`burst` row `done` in `ems_commands`; `dc_output_power` refreshed
   every 10 s on `/controlb52/`.
4. **Pi B49:** same, when wanted.

Bench-proven before the deploy (2026-10-19, throwaway MySQL + fake SteVe log):
tap → bound + whitelisted 0.7–0.8 s; StartTransaction → session imported
1.3 s, burst queued 1.4 s with the right device; StopTransaction without idTag
→ session closed 1.3 s; DB-only transaction 0.7 s; heartbeats ignored; burst
throttle held; a second worker waits then falls back to one pass; switch off →
one pass, exits after ~1 s.
