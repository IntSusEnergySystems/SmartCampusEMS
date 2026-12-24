# Monitoring — data strategy & performance

This document explains how the EMS monitoring data is stored, aggregated and
served, why the page used to get slower as history grew, the strategy that fixes
it, and the storage sizing / extrapolation that drives the retention policy.

Audience: maintainers of `/monitoring/`, `api/monitoring.php`, the `ems_*`
tables and the `EMS/server/` bridge + rollup jobs. § 8 covers devices the
website reads from a source of its own. The figures are those of the campus (sites b49 and b52).

---

## 1. The problem (measured 2026-07-26)

The Monitoring tab polls `/api/monitoring.php?action=latest` every 60 s. Its
inner query is `MAX(ts)` per `(device, channel)` filtered by `site`:

```sql
SELECT device, channel, MAX(ts) FROM ems_readings WHERE site=? GROUP BY device, channel
```

`ems_readings` only had `PRIMARY(ts,device,channel)` and
`idx_dev_chan_ts(device,channel,ts)` — neither leads with `site`, so MySQL did a
**full index scan on every poll**. Timings measured on production:

| Query | Time | Notes |
|---|---|---|
| `latest` subquery (b49) | **11.8 s** | polled every 60 s per open tab |
| `latest` subquery (b52) | **11.3 s** | same |
| `series` range=day | 6.8 ms | bounded 24 h window (idx) — fine |
| `series` range=all | 255 ms | scans full history — grows linearly |

So `latest` (polled constantly) was the dominant cost and degraded linearly with
row count — exactly the "page gets slower over time" symptom.

## 2. The strategy (three layers)

### 2.1 Performance fix — covering index (migration 007)

```sql
CREATE INDEX idx_site_dev_chan_ts ON ems_readings (site, device, channel, ts);
```

A covering, site-leading index let the optimizer use `Using index` (no table
lookups): the `latest` subquery dropped from **11.8 s → ~1 s** (b49). But a
`MAX(ts) … GROUP BY device, channel` still scans every row of the site, so this
alone is not constant-time — `latest` is fully fixed by the §2.3 snapshot table.
The index remains useful for ad-hoc per-site scans. Idempotent (guarded via
`information_schema`).

### 2.2 Aggregate rollups (migration 008)

Raw 1-minute `ems_readings` stays the source of truth and is **kept forever**.
Three pre-aggregated tiers are maintained alongside it:

| Tier | Bucket | Filled from | Used for |
|---|---|---|---|
| `ems_readings_15m` | 15 min (900 s) | raw | `range=week` |
| `ems_readings_1h`  | 1 hour         | raw | `range=month` |
| `ems_readings_1d`  | 1 day          | raw | `range=all` / multi-month |

Each row holds `avg_v / min_v / max_v / cnt` (`cnt` = raw samples aggregated).

`api/monitoring.php?action=series` picks the tier from the desired bucket size
(`bucket < 15 min` → raw; `15 min–1 h` → 15 m; `1 h–1 d` → 1 h; longer → 1 d),
then re-buckets server-side to the exact display width. Tier rows are combined
as a **count-weighted average** (`SUM(avg_v*cnt)/SUM(cnt)`) so re-bucketing is
numerically correct. **The JSON shape is unchanged** — `monitoring.js` is not
touched. If a tier is empty (e.g. mid-migration, before backfill) the API
transparently falls back to raw, so the page never breaks.

Result: long-range plots are **constant-time regardless of history size**.

### 2.3 Aggregate device — `eniris_b52` (migration 012)

Besides per-device readings (`eem_b52_*`, `sigen_b52_dc_*`, …), the EMS also
publishes **site-level aggregates** into a virtual device `eniris_b52`:
`grid` = Σ TGBT meters, `charger_dc` = Σ DC chargers, `building_demand` =
grid − pv − battery − chargers, etc. Both kinds land in the same `ems_readings`
table (distinguished only by the `device` column) and flow through the same
rollups. The weekly energy-balance plot reads these pre-summed channels instead
of summing multiple devices per render. The device is registered but currently
unpopulated — the EMS will start writing to it once the B52 PV / battery / AC
chargers are online.

### 2.4 `latest` snapshot — `ems_latest` (migration 009)

The 60 s `latest` poll needs the most recent value per channel, which rollups
cannot provide (they are aggregates). Migration 009 adds a tiny
`ems_latest (site, device, channel)` → `(ts, value)` snapshot table, kept up to
date by **`AFTER INSERT` / `AFTER UPDATE` triggers** on `ems_readings`:

```sql
INSERT INTO ems_latest (site, device, channel, ts, value)
VALUES (NEW.site, NEW.device, NEW.channel, NEW.ts, NEW.value)
ON DUPLICATE KEY UPDATE
  ts    = IF(VALUES(ts) >= ts, VALUES(ts), ts),
  value = IF(VALUES(ts) >= ts, VALUES(value), value);
```

`latest` now reads **~one row per channel (~64 rows) → ~1 ms, constant-time
forever**. The trigger's `ON DUPLICATE KEY UPDATE` keeps the newest `ts`, so
out-of-order MQTT replays never regress the snapshot. No `bridge.py` change and
no service restart (triggers fire on the existing insert path). The API falls
back to the original raw `MAX(ts)` subquery if `ems_latest` is empty (e.g.
before 009 is applied), so it stays backward-compatible.

## 3. Filling the rollups — `EMS/server/rollup.py`

Mirrors `bridge.py`: reads `config.yaml`, runs as `<BRIDGE_USER>` from the
**manual copy** at `<BRIDGE_DIR>/` (see
`EMS/server/README.md` § *Where the bridge runs* — the git checkout under
`<WEBROOT>/EMS/server/` has no venv/`config.yaml`).

```
rollup.py --backfill       # one-time, all existing raw history, chunked by day
rollup.py --incremental    # cron: re-aggregate the last ~2 h (idempotent UPSERT)
```

`--incremental` re-aggregates a trailing window so the currently-open bucket of
each tier is rewritten as new raw rows arrive. Inserts use
`ON DUPLICATE KEY UPDATE`, so overlapping runs are safe.

### Cron (user `<BRIDGE_USER>` — no root needed)

```cron
*/15 * * * * cd <BRIDGE_DIR> && .venv/bin/python rollup.py --incremental >> <BRIDGE_DIR>/rollup.log 2>&1
```

### Deploy rule (important)

`rollup.py` is EMS server code, so it follows the **same manual-copy rule** as
`bridge.py` — do **not** rely on `git pull` into `public_html` for the running
copy:

```bash
EMS/core/deploy/push_server.sh <BRIDGE_USER>@<SERVER> <BRIDGE_DIR>
```

No `systemctl restart` is needed (it is a cron job, not a service). The repo
copy at `EMS/server/rollup.py` remains the source of truth.

---

## 4. Storage sizing & extrapolation

### Current state (2026-07-26)

| Table | Rows | Data | Index | Total |
|---|---:|---:|---:|---:|
| `ems_readings` (raw, 34 days) | 2,836,186 | 207.9 MB | 88.8 MB | **296.7 MB** |
| all other tables combined | < 300 | — | — | < 0.3 MB |
| **Total DB** | | | | **296.9 MB** |

- Per-row footprint (data + index): **≈ 104 B/row**.
- Ingestion rate: **92,160 rows/day** (64 active channels × 1/min; B49 full +
  B52 EEM meters) = **≈ 9.6 MB/day**.
- Span: 2026-06-22 → 2026-07-26 (34 days).

### Extrapolation — raw `ems_readings` at current rate

| Horizon | Rows | Raw size |
|---|---:|---:|
| +1 year | ~33.7 M | **~3.5 GB** |
| +2 years | ~67.4 M | ~7.1 GB |
| +5 years | ~168 M | **~17.8 GB** |
| +10 years | ~337 M | **~35.5 GB** |

When B52 is fully deployed (Sigen inverter + ESS + DC/AC chargers) the active
channel count roughly doubles (≈120–130) → **~7 GB/yr**, ~70 GB/decade. Adding
more sites scales further linearly.

### Rollup overhead

Rollup rows are wider (avg/min/max/cnt vs. one DOUBLE) but far fewer:

| Tier | Rows/day | Yearly size |
|---|---:|---:|
| 15 m | 23,040 | ~1.0 GB |
| 1 h  | 1,536  | ~17 MB |
| 1 d  | 64     | < 1 MB |
| **Total rollups** | | **~1.0 GB/yr** |

**Combined projection (raw kept forever + rollups):**

| Horizon | Raw | + Rollups | Total |
|---|---:|---:|---:|
| +1 year | 3.5 GB | 1.0 GB | **~4.5 GB** |
| +5 years | 17.8 GB | 5 GB | **~23 GB** |
| +10 years | 35.5 GB | 10 GB | **~46 GB** |

### Verdict

Storage is **not** a near-term concern — single-digit GB per year, tens of GB
over a decade. The problem was purely **query performance**, fixed by the index
+ rollups above.

---

## 5. Retention policy

**Default: keep raw `ems_readings` forever.** Storage is small and predictable;
raw 1-minute resolution stays fully queryable for ad-hoc analysis and re-deriving
rollups. This is the currently configured policy.

### Optional escape hatch — purge raw once rollups cover long ranges

If storage ever needs capping (e.g. after many years or many new sites), raw
rows older than a threshold can be purged **without affecting the web page**,
because long-range charts read the rollups, not raw:

```sql
-- Keep raw for short-range detail; rollups hold all long-term history.
DELETE FROM ems_readings WHERE ts < UTC_TIMESTAMP() - INTERVAL 12 MONTH;
```

Run from a weekly cron (or a MySQL event with `event_scheduler=ON`). The UI keeps
full history for `week`/`month`/`all` (rollups); only the finest 1-minute detail
beyond the retention window is lost. `range=day` always reads raw, so keep raw
for at least the longest "raw" window used by the API (the `series` tier
selection falls back to raw when `bucketSec < 900 s`, i.e. ≤ 15 min, so a raw
retention of even a few weeks is safe for the default UI).

The commented daily-purge and hourly-rollup templates in
`sql/migrations/004_ems_retention.sql` are **superseded** by this automated
multi-tier rollup (migration 008 + `rollup.py`); 004 is left as a historical
reference.

---

## 6. Backward compatibility

- Raw `ems_readings` and all existing rows are **untouched** by 007/008/009.
- `latest` and `series` JSON shapes are **unchanged** — `monitoring.js` is not
  modified.
- Full history remains visible on the page (long ranges now served from
  rollups).
- The `series` action falls back to raw whenever a rollup tier is empty, and the
  `latest` action falls back to the raw `MAX(ts)` subquery if `ems_latest` is
  empty — so the page works at every step of the migration.

---

## 7. Verifying the fix

After applying 007 + 008 + 009 + backfill on the server:

```bash
ssh <BRIDGE_USER>@<SERVER> 'cd <BRIDGE_DIR> && .venv/bin/python - <<"PY"
import yaml, pymysql, time
d=yaml.safe_load(open("config.yaml"))["db"]
c=pymysql.connect(host=d["host"],user=d["user"],password=d["pass"],database=d["name"]); cur=c.cursor()
for q,par in [
  ("SELECT device,channel,ts,value FROM ems_latest WHERE site=%s ORDER BY device,channel",("b49",)),
  ("SELECT COUNT(*) FROM ems_readings_15m",()),
  ("SELECT COUNT(*) FROM ems_readings_1h",()),
  ("SELECT COUNT(*) FROM ems_readings_1d",()),
]:
    t=time.time(); cur.execute(q,par); r=cur.fetchall(); print(round((time.time()-t)*1000,1),"ms >",q[:50], len(r),"rows")
PY'
```

Expected: `latest` snapshot read **< 2 ms** for ~64 rows (was 11.8 s); the three
rollup tables populated by the backfill.

---

## 8. Devices the host already knows

A website may have its own source for some devices (car chargers in an OCPP server, for example).
Its `monitoring_action` hook ([hosting.md](hosting.md)) then answers `ocpp_latest` and
`ocpp_series` live, and nothing is copied into `ems_readings`: what such a page shows of an idle
charger is mostly *derived* (0 W because it is reachable and not charging), and once stored a
derived 0 W could no longer be told from a measured one.
