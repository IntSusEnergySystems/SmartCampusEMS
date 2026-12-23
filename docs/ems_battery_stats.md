# Battery operation statistics — B52 Sigenstack

How the price-arbitrage strategy of the Sigenstack (`EMS/config/strategy.b52.arbitrage.py`,
running since 2026-10-06) actually performs, on the Monitoring page
**« B52 — Sigenstack (stockage) »**, widget *Bilan d'exploitation — 30 derniers jours*.

## 1. What is shown

Over the last 30 complete days:

| Figure | Definition |
|---|---|
| **Résultat net** | value of the energy given back − cost of the energy bought + change of the stored energy valued at the average purchase price (€). Split into the **arbitrage** margin and the cost of the battery's **own consumption** |
| **Prix moyen à la charge** | Σ kWh bought × p_buy(t) / Σ kWh bought (c€/kWh) |
| **Prix moyen à la décharge** | Σ kWh given back × p_buy(t) / Σ kWh given back — the *buying* price avoided, not an export price (B52 never exports) |
| **Rendement aller-retour** | (out + Δstored) / in, everything included; and without the own consumption: (out + Δstored + own) / in |
| **Consommation propre** | what the battery draws while idle (kW, kWh) |
| **Utilisation** | equivalent full cycles (out / capacity), share of the time idle |

Plus two plots: the **average daily profile** (charge and discharge per
quarter-hour, average buy price) and the **result per day**.

`p_buy(t) = (1+λ)·1,21·(p_DAM + 91,07)` €/MWh — ULiège's cost of a kWh drawn at
B52, the same formula as `/recharge/` and the strategy (`docs/B52_marginal_price.md`).

## 2. Method — and two traps found on the way

- **AC side for every energy and money figure.** `ac_power` (− from the grid, +
  towards the building) is what crosses the TGBT; charging/discharging/idle is
  decided on it (±100 W). Each 60-s sample weighs the time to the next one
  (gaps > 5 min = missing data); the price is the stored
  `signals_b52/dayahead_eur_mwh` of the same minute.
- **The own consumption is real.** While idle the AC side reads 0 W but the
  battery side (`ess_power`) a steady draw: ~40 W early October, ~240 W mid
  October, **~0,7–0,8 kW since 24 October**, fed from the battery. *Corrected
  2026-12-11:* not heating as first assumed. It rose in one step on 23 Oct
  between 08:14 and 16:02 local, is flat day and night and did not follow the
  weather. The leading hypothesis is the Sigen DC charger setting changed that
  week; see `docs/tests/2026-12-03_extreme_prices.md` (site repository) §3.1. The daily energy
  balance confirms it: AC in − AC out − Δstored ≈ that draw + ~2 % of the
  energy moved (checked day by day, 2026-10-07 → 11-25; residual ~4–6 kWh/day).
- **Do not measure it from the SoC over short stretches.** The SoC moves in
  steps: flat for hours at the top of the band (61,70 % from 22:00 to 05:00 on
  25–26 Nov), then up to 4 points in an hour with no flow. Over a day it closes
  the balance; over two hours it says anything. The same caveat makes a single
  day's Δstored noisy (± 50 kWh), which is why the per-day bars show the cash
  result and the stock correction is only applied over the whole window.

First 30-day figures (2026-10-27 → 11-25): 1 480 kWh bought at 36,0 c€/kWh,
846 kWh given back at 46,3 c€/kWh, round trip 60 % (89 % without the own
consumption), own consumption 0,70 kW = 432 kWh ≈ 156 €, **net −126 €** —
the arbitrage itself +30 €. The battery pays for its winter standby out of
a thin spread: worth checking whether the cabinet heating can be tuned.

## 3. Where it is computed

| Piece | File |
|---|---|
| Daily rows (one per device and local day, JSON) | table `ems_daily_stats`, `sql/migrations/032_ems_daily_stats.sql` |
| Computation, update, summary | `includes/ems_stats.php` (`ems_stats_compute_day`, `ems_stats_update`, `ems_stats_summary`) |
| Daily run | `bin/programme_cron.php` (14:30, crontab of `smartcampus`) calls `ems_stats_update()` at its end, isolated — no crontab line of its own |
| By hand | `php bin/ems_stats.php` (missing days), `--all` (recompute everything), `--day=AAAA-MM-JJ` (one day, printed), `--summary[=30]` |
| API | `/api/monitoring.php?action=stats&device=sigen_b52_stack&days=30` — fills a missing recent day itself (≤ 3) |
| Widget | `assets/js/monitoring.js` → `battery_stats`, styles in `assets/css/style.css` (`.bstats*`) |

Another battery: add it to `stats:` in `web.<site>.yaml` (device, price channel, first
day) with a `battery_stats` widget on its page ([web_config.md](web_config.md)).
