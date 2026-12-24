# Battery operation statistics

How a stationary battery actually performs: widget `battery_stats` of the Monitoring page
([web_config.md](web_config.md)), *Bilan d'exploitation — 30 derniers jours*.

## 1. What is shown

Over the last 30 complete days:

| Figure | Definition |
|---|---|
| **Résultat net** | value of the energy given back − cost of the energy bought + change of the stored energy valued at the average purchase price (€). Split into the **arbitrage** margin and the cost of the battery's **own consumption** |
| **Prix moyen à la charge** | Σ kWh bought × p_buy(t) / Σ kWh bought (c€/kWh) |
| **Prix moyen à la décharge** | Σ kWh given back × p_buy(t) / Σ kWh given back — the *buying* price avoided, not an export price |
| **Rendement aller-retour** | (out + Δstored) / in, everything included; and without the own consumption: (out + Δstored + own) / in |
| **Consommation propre** | what the battery draws while idle (kW, kWh) |
| **Utilisation** | equivalent full cycles (out / capacity), share of the time idle |

Plus two plots: the **average daily profile** (charge and discharge per
quarter-hour, average buy price) and the **result per day**.

`p_buy(t)` is the cost of a kWh drawn: the host's formula applied to the day-ahead price
(hook `price_buy_ct`, [hosting.md](hosting.md)).

## 2. Method — and two traps found on the way

- **AC side for every energy and money figure.** `ac_power` (− from the grid, +
  towards the building) is what crosses the main board; charging/discharging/idle is
  decided on it (±100 W). Each 60-s sample weighs the time to the next one
  (gaps > 5 min = missing data); the price is the stored
  `signals_<site>/dayahead_eur_mwh` of the same minute.
- **The own consumption is real.** While idle the AC side reads 0 W but the
  battery side a steady draw, fed from the battery: up to 0,7–0,8 kW on a 193 kWh
  Sigenstack. The daily energy balance confirms it: AC in − AC out − Δstored ≈
  that draw + ~2 % of the energy moved.
- **Do not measure it from the SoC over short stretches.** The SoC moves in
  steps: flat for hours at the top of the band (61,70 % from 22:00 to 05:00 on
  25–26 Nov), then up to 4 points in an hour with no flow. Over a day it closes
  the balance; over two hours it says anything. The same caveat makes a single
  day's Δstored noisy (± 50 kWh), which is why the per-day bars show the cash
  result and the stock correction is only applied over the whole window.

## 3. Where it is computed

| Piece | File |
|---|---|
| Daily rows (one per device and local day, JSON) | table `ems_daily_stats`, `sql/migrations/032_ems_daily_stats.sql` |
| Computation, update, summary | `includes/ems_stats.php` (`ems_stats_compute_day`, `ems_stats_update`, `ems_stats_summary`) |
| Daily run | the host calls `ems_stats_update()` once a day, or runs the command below from cron |
| By hand | `php bin/ems_stats.php` (missing days), `--all` (recompute everything), `--day=AAAA-MM-JJ` (one day, printed), `--summary[=30]` |
| API | `/api/monitoring.php?action=stats&device=<dkey>&days=30` — fills a missing recent day itself (≤ 3) |
| Widget | `assets/js/monitoring.js` → `battery_stats`, styles in `assets/css/style.css` (`.bstats*`) |

Another battery: add it to `stats:` in `web.<site>.yaml` (device, price channel, first
day) with a `battery_stats` widget on its page ([web_config.md](web_config.md)).
