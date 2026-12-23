<?php
/**
 * Smart Campus V2G — daily operation statistics of a stationary battery.
 *
 * Which batteries: the `stats:` list of each site's web configuration
 * (web.<site>.yaml). The figures below were established on the B52 Sigenstack,
 * driven by its price-arbitrage strategy since 2026-10-06.
 * One row per local day in `ems_daily_stats` (migration 032), computed once
 * from the raw 60-s telemetry, then summed over any window by
 * ems_stats_summary() for the `battery_stats` widget of the Monitoring page.
 * Reference: docs/ems_battery_stats.md.
 *
 * WHY THE AC SIDE. The plant reports two powers: the battery's DC power
 * (ess_power) and the inverter's AC power (ac_power, + = towards the
 * building, − = from the grid). Money is made and spent at the TGBT, so
 * every energy and money figure here is AC.
 *
 * THE BATTERY'S OWN CONSUMPTION. Whenever it is idle the AC side reads 0 W
 * but the DC side reads a steady draw: ~40 W early October, ~240 W mid
 * October, ~750 W since the 24th — most likely the cabinet's own auxiliaries
 * (heating as it gets colder), fed from the battery. It is real: over a
 * window, AC in − AC out − Δstored ≈ that draw + ~2 % of the energy moved
 * (checked day by day, 2026-10-07 → 11-25). Do NOT measure it from the SoC
 * over short stretches: the SoC moves in steps (flat for hours at the top of
 * the band, then 4 points in an hour with no flow) — over a day it closes the
 * balance, over two hours it says anything.
 *
 * Definitions (a sample's weight is the time to the next sample, ≤ 300 s):
 *   charging   ac < −100 W     discharging   ac > +100 W     idle   otherwise
 *   e_in       Σ −ac while charging            (kWh bought from the grid)
 *   e_out      Σ  ac while discharging         (kWh delivered to the building)
 *   dc_in/out  Σ ess_power over the same samples (battery side)
 *   cost_in    Σ e_in  × p_buy(t)   value_out   Σ e_out × p_buy(t)   (€)
 *              p_buy = ULiège's cost of a kWh drawn at B52 — the formula of
 *              /recharge/ and of the strategy: (1+λ)·1,21·(p_DAM + 91,07)
 *              €/MWh (docs/B52_marginal_price.md). B52 never exports: a
 *              discharged kWh displaces a bought one, worth p_buy, not p_sell.
 *   idle_dc    Σ −ess_power while idle (kWh): the battery's own consumption.
 */

declare(strict_types=1);

require_once __DIR__ . '/ems_web.php';

const EMS_STATS_TZ = 'Europe/Brussels';
const EMS_STATS_VERSION = 1;
const EMS_STATS_ACTIVE_W = 100;           // |AC| above: charging / discharging
const EMS_STATS_MAX_GAP_S = 300;          // a longer gap is missing data
const EMS_STATS_SLOTS = 96;               // 15-min profile slots per local day

/** The batteries followed: device => {site, price: [device, channel], since}. */
function ems_stats_batteries(): array
{
    $out = [];
    foreach (ems_sites() as $site) {
        foreach (ems_web($site)['stats'] ?? [] as $b) {
            $out[$b['device']] = ['site' => $site, 'price' => ems_channel_ref($b['price']), 'since' => $b['since']];
        }
    }
    return $out;
}

function ems_stats_ready(PDO $pdo): bool
{
    try {
        return (bool)$pdo->query(
            "SELECT 1 FROM information_schema.tables
              WHERE table_schema = DATABASE() AND table_name = 'ems_daily_stats'"
        )->fetch();
    } catch (Throwable $e) {
        return false;
    }
}

/** [t0, t1) of a local calendar day, as Unix times (23 or 25 h on DST days). */
function ems_stats_day_bounds(string $day): array
{
    $tz = new DateTimeZone(EMS_STATS_TZ);
    $d = new DateTimeImmutable($day . ' 00:00:00', $tz);
    return [$d->getTimestamp(), $d->modify('+1 day')->getTimestamp()];
}

/** Buy price in ct/kWh TVAC for a day-ahead price in €/MWh, or null without price hooks. */
function ems_stats_buy_ct(float $eurMwh): ?float
{
    static $cost = null;
    static $loaded = false;
    if (!$loaded) {
        $cost = ems_hook('price_cost_config');
        $loaded = true;
    }
    if (!is_array($cost)) return null;
    $ct = ems_hook('price_buy_ct', $eurMwh, $cost);
    return is_numeric($ct) ? (float)$ct : null;
}

/**
 * The figures of one battery for one local day, or null without telemetry.
 * Pure function of the stored rows — recomputing gives the same answer.
 */
function ems_stats_compute_day(PDO $pdo, string $dkey, string $day): ?array
{
    $cfg = ems_stats_batteries()[$dkey] ?? null;
    if (!$cfg) throw new InvalidArgumentException("pas de statistiques pour {$dkey}");
    [$t0, $t1] = ems_stats_day_bounds($day);
    $pdo->exec("SET time_zone = '+00:00'");     // ems_readings.ts is naive UTC

    $q = $pdo->prepare(
        "SELECT UNIX_TIMESTAMP(ts) AS t, channel, value FROM ems_readings
          WHERE device = ? AND channel IN ('ac_power', 'ess_power', 'ess_soc', 'ess_capacity_kwh')
            AND ts >= FROM_UNIXTIME(?) AND ts < FROM_UNIXTIME(?)"
    );
    $q->execute([$dkey, $t0, $t1]);
    $rows = [];
    foreach ($q->fetchAll() as $r) {
        if ($r['value'] !== null) $rows[(int)$r['t']][$r['channel']] = (float)$r['value'];
    }
    if (!$rows) return null;
    ksort($rows);

    [$pDev, $pCh] = $cfg['price'];
    $q = $pdo->prepare(
        'SELECT UNIX_TIMESTAMP(ts) AS t, value FROM ems_readings
          WHERE device = ? AND channel = ? AND ts >= FROM_UNIXTIME(?) AND ts < FROM_UNIXTIME(?)
            AND value IS NOT NULL ORDER BY ts'
    );
    $q->execute([$pDev, $pCh, $t0 - 3600, $t1]);
    $prices = array_map(static fn($r) => [(int)$r['t'], (float)$r['value']], $q->fetchAll());

    $tz = new DateTimeZone(EMS_STATS_TZ);
    $s = [
        'v' => EMS_STATS_VERSION, 'samples' => 0, 'covered_s' => 0,
        'e_in_kwh' => 0.0, 'e_out_kwh' => 0.0, 'dc_in_kwh' => 0.0, 'dc_out_kwh' => 0.0,
        'cost_in_eur' => 0.0, 'value_out_eur' => 0.0, 'e_in_priced_kwh' => 0.0, 'e_out_priced_kwh' => 0.0,
        'charge_h' => 0.0, 'discharge_h' => 0.0, 'idle_h' => 0.0, 'idle_dc_kwh' => 0.0,
        'soc_start' => null, 'soc_end' => null, 'soc_min' => null, 'soc_max' => null, 'capacity_kwh' => null,
    ];
    $slot = array_fill(0, EMS_STATS_SLOTS, ['pt' => 0.0, 'pdt' => 0, 'ch' => 0.0, 'dis' => 0.0, 'dt' => 0]);

    $ts = array_keys($rows);
    $n = count($ts);
    $pi = 0;
    $price = null;
    for ($i = 0; $i < $n; $i++) {
        $t = $ts[$i];
        $v = $rows[$t];
        $dt = $i + 1 < $n ? $ts[$i + 1] - $t : min(60, $t1 - $t);
        if ($dt <= 0) continue;
        if ($dt > EMS_STATS_MAX_GAP_S) $dt = 60;  // the rest of the gap is missing data
        $h = $dt / 3600;
        if (isset($v['ess_capacity_kwh']) && $v['ess_capacity_kwh'] > 0) $s['capacity_kwh'] = $v['ess_capacity_kwh'];
        $soc = $v['ess_soc'] ?? null;
        if ($soc !== null) {
            $s['soc_start'] ??= $soc;
            $s['soc_end'] = $soc;
            $s['soc_min'] = $s['soc_min'] === null ? $soc : min($s['soc_min'], $soc);
            $s['soc_max'] = $s['soc_max'] === null ? $soc : max($s['soc_max'], $soc);
        }
        while ($pi < count($prices) && $prices[$pi][0] <= $t) {
            $price = $prices[$pi];
            $pi++;
        }
        $buy = ($price !== null && $t - $price[0] <= 3600) ? ems_stats_buy_ct($price[1]) : null;   // ct/kWh

        $ac = $v['ac_power'] ?? null;
        if ($ac === null) continue;           // nothing to account without the AC side
        $ess = $v['ess_power'] ?? null;
        $s['samples']++;
        $s['covered_s'] += $dt;

        $state = $ac < -EMS_STATS_ACTIVE_W ? 'in' : ($ac > EMS_STATS_ACTIVE_W ? 'out' : 'idle');
        if ($state === 'in') {
            $kwh = -$ac * $h / 1000;
            $s['e_in_kwh'] += $kwh;
            $s['charge_h'] += $h;
            if ($ess !== null && $ess > 0) $s['dc_in_kwh'] += $ess * $h / 1000;
            if ($buy !== null) { $s['cost_in_eur'] += $kwh * $buy / 100; $s['e_in_priced_kwh'] += $kwh; }
        } elseif ($state === 'out') {
            $kwh = $ac * $h / 1000;
            $s['e_out_kwh'] += $kwh;
            $s['discharge_h'] += $h;
            if ($ess !== null && $ess < 0) $s['dc_out_kwh'] += -$ess * $h / 1000;
            if ($buy !== null) { $s['value_out_eur'] += $kwh * $buy / 100; $s['e_out_priced_kwh'] += $kwh; }
        } else {
            $s['idle_h'] += $h;
            if ($ess !== null) $s['idle_dc_kwh'] += -$ess * $h / 1000;
        }

        // 15-min profile of the local day
        $local = $t + $tz->getOffset(new DateTimeImmutable('@' . $t));
        $k = intdiv(($local % 86400 + 86400) % 86400, 900);
        $slot[$k]['dt'] += $dt;
        $slot[$k]['ch'] += max(0.0, -$ac) * $dt;
        $slot[$k]['dis'] += max(0.0, $ac) * $dt;
        if ($buy !== null) { $slot[$k]['pt'] += $buy * $dt; $slot[$k]['pdt'] += $dt; }
    }
    if (!$s['samples']) return null;

    $round = static fn($x, $d = 3) => $x === null ? null : round((float)$x, $d);
    $out = [];
    foreach ($s as $key => $val) $out[$key] = is_float($val) ? $round($val) : $val;
    $out['coverage'] = round($s['covered_s'] / max(1, $t1 - $t0), 4);
    $out['profile'] = [
        'price_ct'     => array_map(static fn($x) => $x['pdt'] ? round($x['pt'] / $x['pdt'], 2) : null, $slot),
        'charge_kw'    => array_map(static fn($x) => $x['dt'] ? round($x['ch'] / $x['dt'] / 1000, 3) : null, $slot),
        'discharge_kw' => array_map(static fn($x) => $x['dt'] ? round($x['dis'] / $x['dt'] / 1000, 3) : null, $slot),
    ];
    return $out;
}

/**
 * Compute the missing days (and, with $redo, the last two again: late
 * telemetry may still arrive from a Pi's spool). One line of report per battery.
 *
 * @param int $maxNew bound on the number of days computed per battery in one
 *                    call — the web fallback passes a small one.
 */
function ems_stats_update(PDO $pdo, int $maxNew = 400, bool $all = false, bool $redo = true): array
{
    if (!ems_stats_ready($pdo)) return ['ems_daily_stats absente — migration 032'];
    $tz = new DateTimeZone(EMS_STATS_TZ);
    $yesterday = (new DateTimeImmutable('yesterday', $tz))->format('Y-m-d');
    $report = [];
    foreach (ems_stats_batteries() as $dkey => $cfg) {
        $have = [];
        $q = $pdo->prepare('SELECT day FROM ems_daily_stats WHERE device = ?');
        $q->execute([$dkey]);
        foreach ($q->fetchAll() as $r) $have[$r['day']] = true;
        $again = $redo ? [$yesterday => true, (new DateTimeImmutable('-2 days', $tz))->format('Y-m-d') => true] : [];
        $done = 0;
        $empty = 0;
        for ($d = new DateTimeImmutable($cfg['since'], $tz); $d->format('Y-m-d') <= $yesterday; $d = $d->modify('+1 day')) {
            $day = $d->format('Y-m-d');
            if (!$all && isset($have[$day]) && !isset($again[$day])) continue;
            if ($done >= $maxNew) break;
            $stats = ems_stats_compute_day($pdo, $dkey, $day);
            if ($stats === null) { $empty++; continue; }
            $pdo->prepare(
                'INSERT INTO ems_daily_stats (device, day, site, stats, computed_at)
                 VALUES (?, ?, ?, ?, UTC_TIMESTAMP())
                 ON DUPLICATE KEY UPDATE stats = VALUES(stats), computed_at = VALUES(computed_at)'
            )->execute([$dkey, $day, $cfg['site'], json_encode($stats)]);
            $done++;
        }
        $report[] = "{$dkey} : {$done} jour(s) calculé(s)" . ($empty ? ", {$empty} sans données" : '');
    }
    return $report;
}

/**
 * The figures over the last $days complete days (yesterday backwards), for
 * the Monitoring page: totals, efficiencies, prices, benefit, daily series
 * and the average 15-min profile.
 */
function ems_stats_summary(PDO $pdo, string $dkey, int $days = 30): array
{
    $tz = new DateTimeZone(EMS_STATS_TZ);
    $last = (new DateTimeImmutable('yesterday', $tz))->format('Y-m-d');
    $first = (new DateTimeImmutable('yesterday', $tz))->modify('-' . max(0, $days - 1) . ' days')->format('Y-m-d');
    $q = $pdo->prepare('SELECT day, stats FROM ems_daily_stats WHERE device = ? AND day BETWEEN ? AND ? ORDER BY day');
    $q->execute([$dkey, $first, $last]);
    $rows = [];
    foreach ($q->fetchAll() as $r) {
        $st = json_decode((string)$r['stats'], true);
        if (is_array($st)) $rows[$r['day']] = $st;
    }
    if (!$rows) return ['available' => false, 'reason' => 'no_stats'];

    $hasPrice = is_array(ems_hook('price_cost_config'));
    $sum = static fn(string $k) => array_sum(array_map(static fn($r) => (float)($r[$k] ?? 0), $rows));
    $eIn = $sum('e_in_kwh');
    $eOut = $sum('e_out_kwh');
    $firstRow = reset($rows);
    $lastRow = end($rows);
    $cap = (float)($lastRow['capacity_kwh'] ?? 0) ?: null;
    $dStored = ($cap && $firstRow['soc_start'] !== null && $lastRow['soc_end'] !== null)
        ? ($lastRow['soc_end'] - $firstRow['soc_start']) / 100 * $cap : 0.0;
    $costIn = $hasPrice ? $sum('cost_in_eur') : null;
    $valueOut = $hasPrice ? $sum('value_out_eur') : null;
    $idleH = $sum('idle_h');
    $own = $sum('idle_dc_kwh');                            // the battery's own consumption
    $priceIn = ($hasPrice && $sum('e_in_priced_kwh') > 0) ? $costIn / $sum('e_in_priced_kwh') : null;   // €/kWh
    $gross = $hasPrice ? ($valueOut - $costIn) : null;
    // energy left in (or taken from) the battery, valued at what it cost
    $stock = $priceIn !== null ? $dStored * $priceIn : ($hasPrice ? 0.0 : null);

    $daily = [];
    foreach ($rows as $day => $r) {
        $daily[] = [
            'day' => $day,
            'benefit_eur' => $hasPrice ? round((float)$r['value_out_eur'] - (float)$r['cost_in_eur'], 2) : null,
            'e_in_kwh' => round((float)$r['e_in_kwh'], 1),
            'e_out_kwh' => round((float)$r['e_out_kwh'], 1),
            'coverage' => $r['coverage'] ?? null,
        ];
    }
    $profile = [];
    foreach (['price_ct', 'charge_kw', 'discharge_kw'] as $k) {
        $profile[$k] = [];
        for ($i = 0; $i < EMS_STATS_SLOTS; $i++) {
            $vals = [];
            foreach ($rows as $r) {
                $x = $r['profile'][$k][$i] ?? null;
                if ($x !== null) $vals[] = (float)$x;
            }
            $profile[$k][] = $vals ? round(array_sum($vals) / count($vals), 3) : null;
        }
    }
    $benefits = array_column($daily, 'benefit_eur');
    $nDays = count($rows);
    $ratio = static fn($a, $b, $d = 4) => $b > 0 ? round($a / $b, $d) : null;

    return [
        'available' => true,
        'device' => $dkey,
        'from' => array_key_first($rows),
        'to' => array_key_last($rows),
        'days' => $nDays,
        'coverage' => round(array_sum(array_map(static fn($r) => (float)($r['coverage'] ?? 0), $rows)) / $nDays, 3),
        'capacity_kwh' => $cap,
        'e_in_kwh' => round($eIn, 1),
        'e_out_kwh' => round($eOut, 1),
        'stored_change_kwh' => round($dStored, 1),
        'cycles' => $cap ? round($eOut / $cap, 1) : null,
        // round trip, everything included / without the battery's own consumption
        'rte' => $ratio($eOut + $dStored, $eIn),
        'rte_conversion' => $ratio($eOut + $dStored + $own, $eIn),
        'losses_kwh' => round($eIn - $eOut - $dStored, 1),
        'own_kwh' => round($own, 1),
        'own_w' => $idleH > 0 ? round($own / $idleH * 1000) : null,
        'own_cost_eur' => $priceIn !== null ? round($own * $priceIn, 2) : null,
        'idle_share' => $ratio($idleH, $idleH + $sum('charge_h') + $sum('discharge_h'), 3),
        'charge_h' => round($sum('charge_h'), 1),
        'discharge_h' => round($sum('discharge_h'), 1),
        'price_in_ct' => $priceIn !== null ? round($priceIn * 100, 2) : null,
        'price_out_ct' => $hasPrice ? $ratio($valueOut * 100, $sum('e_out_priced_kwh'), 2) : null,
        'cost_in_eur' => $costIn !== null ? round($costIn, 2) : null,
        'value_out_eur' => $valueOut !== null ? round($valueOut, 2) : null,
        'gross_eur' => $gross !== null ? round($gross, 2) : null,
        'stock_eur' => $stock !== null ? round($stock, 2) : null,
        'benefit_eur' => $hasPrice ? round($gross + $stock, 2) : null,
        'benefit_per_day_eur' => $hasPrice ? round(($gross + $stock) / $nDays, 2) : null,
        // what the strategy earns, apart from the battery's own consumption —
        // which it would draw idle too (heating, auxiliaries): a cost of owning
        // the battery, not of cycling it
        'arbitrage_eur' => $priceIn !== null ? round($gross + $stock + $own * $priceIn, 2) : null,
        'spread_ct' => ($priceIn !== null && $sum('e_out_priced_kwh') > 0)
            ? round($valueOut * 100 / $sum('e_out_priced_kwh') - $priceIn * 100, 2) : null,
        'best_day' => $hasPrice ? ($daily[array_search(max($benefits), $benefits, true)] ?? null) : null,
        'worst_day' => $hasPrice ? ($daily[array_search(min($benefits), $benefits, true)] ?? null) : null,
        'daily' => $daily,
        'profile' => $profile,
    ];
}
