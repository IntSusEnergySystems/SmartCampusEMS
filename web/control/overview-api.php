<?php
/**
 * Smart Campus V2G — read model of the live overview pages
 * (/controlb49/overview.html, /controlb52/overview.html — docs/ems_overview.md).
 *
 * Lives in control/ like api.php, so it is behind the same Basic Auth and
 * derives the site from the URL alias (/controlb49/ → b49, /controlb52/ →
 * b52). It only READS — except `burst`, which queues one `_ems` command
 * exactly like the strategy editor does. Setpoints and the pilot switch go
 * through control/api.php (action=set|clear|pilot): one write path, one
 * validation, one audit trail for the control page and the overview page.
 *
 * GET  ?action=state[&since=T]
 *                     → everything one refresh of the page needs, in one
 *                       request: latest values (ems_latest) overlaid with the
 *                       EMS's `_live` block when a live burst runs, pilot +
 *                       applied setpoint of the page's controls, strategy
 *                       state, current day-ahead price (buy / sell), and on
 *                       B52 the chargers seen by OCPP (cached 10 s). In
 *                       « Mode rapide », `fast`: the live samples newer than
 *                       T from the SHARED history (below), so every window
 *                       draws exactly the same points.
 * GET  ?action=day    → today's (local midnight → now) series of the plot,
 *                       2-min buckets, plus today's day-ahead prices.
 * GET  ?action=recent → the last 10 minutes of the plotted channels as
 *                       stored (one row per telemetry publish, ~60 s): the
 *                       starting points of the « Mode rapide » plot, which the
 *                       page then extends with the 5-s live samples it
 *                       receives (those are never stored).
 * POST ?action=burst  → body {on: bool} — start / renew or stop the live
 *                       burst (`_ems`/`burst` with params.full; real-time
 *                       mode only on the EMS — docs/realtime.md).
 *
 * Cost: `state` = 2–3 indexed SELECTs (ems_setpoint row, ems_latest of the
 * site) + on B52 a 10 s file-cached OCPP summary; `day` = one bucketed range
 * scan per plotted channel, asked for once at load and every 10 minutes.
 * Nothing is written by a read; live values are never stored.
 */

const EMS_CONTROL_TZ = 'Europe/Brussels';

require_once __DIR__ . '/../includes/ems_devices.php';
// billing.php (prices, ULiège's cost of a kWh) + ocpp_monitoring.php (Autel
// ids, SteVe access) + SC_SIGEN_B52 (Sigen DC ids) — all through one file.
require_once __DIR__ . '/../includes/charge_live.php';

header('Cache-Control: no-store');

/** The controls each overview page shows (device, control id). */
const OV_CONTROLS = [
    'b49' => [['sma_b49', 'battery'], ['ambibox_b49', '']],
    'b52' => [['sigen_b52_stack', 'ess']],
];

/** Channels plotted since midnight, per site. */
const OV_DAY_SERIES = [
    'b49' => [
        ['sma_b49', 'ac_power'],
        ['sma_b49', 'battery_power'],
        ['ambibox_b49', 'ac_power'],
        ['signals_b49', 'house_demand_w'],
    ],
    'b52' => [
        ['sigen_b52_stack', 'ess_power'],
    ],
];

/** Raw channels of the « Mode rapide » plot, per site: device => channels. */
const OV_FAST_CHANNELS = [
    'b49' => [
        'sma_b49' => ['ac_power', 'battery_power'],
        'ambibox_b49' => ['ac_power', 'ev_connected'],
        'signals_b49' => ['house_demand_w'],
    ],
    'b52' => [
        'sigen_b52_stack' => ['ess_power'],
    ],
];
const OV_FAST_WINDOW_S = 600;
const OV_FAST_KEEP_S = 900;

/**
 * The « Mode rapide » plot history, shared by every window of the site.
 *
 * Each live block (one per EMS cycle, 5–10 s) is appended once, by whichever
 * state request sees it first, to a small file in the temporary directory
 * (≤ 15 min, the plotted channels only) — never to MySQL. Before this, each
 * window kept its own history in memory: two windows (or one that had been in
 * the background) drew different points. flock() serialises concurrent
 * requests. Returns the samples newer than $since: [{t, values}, …].
 */
function ov_fast_history(string $site, ?array $blk, ?int $at, int $since, int $now): array
{
    $who = function_exists('posix_geteuid') ? (string)posix_geteuid() : 'u';
    $path = sys_get_temp_dir() . "/sc_overview_fast_{$site}_{$who}.json";
    $fh = @fopen($path, 'c+');
    if (!$fh) return [];
    $samples = [];
    try {
        flock($fh, LOCK_EX);
        $raw = stream_get_contents($fh);
        $data = $raw ? json_decode($raw, true) : null;
        $samples = is_array($data['samples'] ?? null) ? $data['samples'] : [];
        $last = $samples ? (int)end($samples)['t'] : 0;
        $dirty = false;
        if ($blk !== null && $at !== null && $at > $last) {
            $v = [];
            foreach (OV_FAST_CHANNELS[$site] ?? [] as $dev => $channels) {
                foreach ($channels as $ch) {
                    $x = $blk['values'][$dev][$ch] ?? null;
                    if (is_numeric($x)) $v[$dev][$ch] = round((float)$x, 1);
                }
            }
            $samples[] = ['t' => $at, 'values' => $v ?: new stdClass()];
            $dirty = true;
        }
        $kept = array_values(array_filter($samples, static fn($x) => (int)$x['t'] >= $now - OV_FAST_KEEP_S));
        if ($dirty || count($kept) !== count($samples)) {
            ftruncate($fh, 0);
            rewind($fh);
            fwrite($fh, json_encode(['samples' => $kept]));
            fflush($fh);
        }
        $samples = $kept;
    } finally {
        flock($fh, LOCK_UN);
        fclose($fh);
    }
    return array_values(array_filter($samples, static fn($x) => (int)$x['t'] > $since));
}

/** Live-burst full-cycle period asked per site (s): B52 polls ~15 devices
 *  through one Modbus gateway, so it is given more room (docs/realtime.md §4). */
const OV_BURST_INTERVAL = ['b49' => 5, 'b52' => 10];
const OV_BURST_SECONDS = 300;
const OV_DAY_STEP_S = 120;
const OV_INJECTION_COST = 5.0;          // €/MWh, c_inj — docs/B52_marginal_price.md
const OV_CONNECTED = ['Preparing', 'Charging', 'SuspendedEV', 'SuspendedEVSE', 'Finishing'];

/** The mirror row: [setpoints array, updated_at epoch] (empty when absent). */
function ov_mirror(PDO $pdo): array
{
    try {
        $stmt = $pdo->prepare('SELECT setpoints, UNIX_TIMESTAMP(updated_at) AS u FROM ems_setpoint WHERE site = ?');
        $stmt->execute([ems_control_site()]);
        $row = $stmt->fetch();
    } catch (Throwable $e) {
        return [[], null];
    }
    if (!$row) return [[], null];
    $sp = json_decode((string)$row['setpoints'], true);
    return [is_array($sp) ? $sp : [], (int)$row['u']];
}

/** Epoch of an ISO-8601 UTC stamp ("…Z"), or null. */
function ov_epoch(?string $iso): ?int
{
    if (!$iso) return null;
    $t = strtotime($iso);
    return $t === false ? null : $t;
}

function ov_applied(array $setpoints, string $dkey, string $cid): ?array
{
    $e = $setpoints[$dkey][$cid] ?? null;
    if (!is_array($e) || !isset($e['command'])) return null;
    $p = is_array($e['params'] ?? null) ? $e['params'] : [];
    $value = $p['power_w'] ?? $p['value'] ?? $p['percent'] ?? null;
    return [
        'mode'   => (string)($e['mode'] ?? $e['command']),
        'value'  => is_numeric($value) ? (float)$value : null,
        'source' => (string)($e['source'] ?? 'manual'),
        'note'   => (string)($e['note'] ?? ''),
    ];
}

/** Current day-ahead slot → {eur_mwh, buy_ct, sell_ct, from, to} or null. */
function ov_price_now(?array $slots, array $cost, int $now): ?array
{
    if (!$slots) return null;
    $n = count($slots);
    for ($i = 0; $i < $n; $i++) {
        $t = (int)$slots[$i][0];
        $next = $i + 1 < $n ? (int)$slots[$i + 1][0] : $t + 900;
        if ($t <= $now && $now < $next) {
            $p = (float)$slots[$i][1];
            return ov_price_row($p, $cost) + ['from' => $t, 'to' => $next];
        }
    }
    return null;
}

function ov_price_row(float $eurMwh, array $cost): array
{
    return [
        'eur_mwh' => round($eurMwh, 2),
        'buy_ct'  => round(sc_uliege_cost_ct($eurMwh, $cost), 2),
        'sell_ct' => round(($eurMwh - OV_INJECTION_COST) / 10, 2),
    ];
}

/**
 * B52 chargers as OCPP sees them: online / car connected / charging, and
 * the AC power (the Autel have no EMS driver). File-cached 10 s: two pages
 * polling every 2–3 s cost SteVe one round of queries per 10 s.
 */
function ov_ocpp_b52(PDO $pdo, int $now): ?array
{
    $who = function_exists('posix_geteuid') ? (string)posix_geteuid() : 'u';
    $cache = sys_get_temp_dir() . "/sc_overview_ocpp_b52_{$who}.json";
    $hit = is_file($cache) ? json_decode((string)@file_get_contents($cache), true) : null;
    if (is_array($hit) && ($hit['at'] ?? 0) > $now - 10) return $hit['data'];

    $data = null;
    try {
        $steve = sc_ocpp_steve_db();
        if ($steve) $data = ov_ocpp_read($steve, $pdo, $now);
    } catch (Throwable $e) {
        $data = null;
    }
    if ($data === null && is_array($hit) && ($hit['at'] ?? 0) > $now - 300) {
        $data = $hit['data'];                     // a stale picture beats none
    }
    @file_put_contents($cache, json_encode(['at' => $now, 'data' => $data]), LOCK_EX);
    return $data;
}

function ov_ocpp_read(PDO $steve, PDO $pdo, int $now): array
{
    $fleets = ['ac' => [], 'dc' => []];
    foreach (SC_OCPP_AUTEL as $id => $n) $fleets['ac'][$id] = ['n' => $n, 'dkey' => null];
    foreach (SC_SIGEN_B52 as $id => $info) $fleets['dc'][$id] = ['n' => $info['n'], 'dkey' => $info['dkey']];
    $ids = array_merge(array_keys($fleets['ac']), array_keys($fleets['dc']));
    $ph = implode(',', array_fill(0, count($ids), '?'));

    // Connector 1 of every box, then its latest state — the same per-connector
    // `ORDER BY status_timestamp DESC LIMIT 1` the Monitoring tab runs.
    $stmt = $steve->prepare(
        "SELECT charge_box_id, evse_pk FROM evse WHERE evse_id = 1 AND charge_box_id IN ($ph)"
    );
    $stmt->execute($ids);
    $qState = $steve->prepare(
        'SELECT status FROM connector_status WHERE evse_pk = ? ORDER BY status_timestamp DESC LIMIT 1'
    );
    $state = [];
    foreach ($stmt->fetchAll() as $r) {
        $qState->execute([(int)$r['evse_pk']]);
        $st = $qState->fetchColumn();
        $state[$r['charge_box_id']] = ['status' => $st === false ? null : (string)$st,
                                       'evse_pk' => (int)$r['evse_pk']];
    }
    $presence = sc_ocpp_presence_now($pdo, $ids, $now);
    $qPower = $steve->prepare(
        "SELECT value FROM connector_meter_value
          WHERE evse_pk = ? AND measurand = 'Power.Active.Import' AND phase IS NULL
            AND value_timestamp >= FROM_UNIXTIME(?)
          ORDER BY value_timestamp DESC LIMIT 1"
    );

    $out = [];
    foreach ($fleets as $kind => $boxes) {
        $sum = ['total' => count($boxes), 'online' => 0, 'connected' => 0, 'charging' => 0,
                'power_w' => $kind === 'ac' ? 0.0 : null, 'boxes' => []];
        foreach ($boxes as $id => $meta) {
            $st = $state[$id]['status'] ?? null;
            $online = ($presence[$id] ?? true) && $st !== null && $st !== 'Unavailable' && $st !== 'Faulted';
            $connected = $online && in_array($st, OV_CONNECTED, true);
            $charging = $online && $st === 'Charging';
            $power = null;
            if ($kind === 'ac' && $charging && isset($state[$id]['evse_pk'])) {
                $qPower->execute([$state[$id]['evse_pk'], $now - 300]);
                $v = $qPower->fetchColumn();
                $power = is_numeric($v) ? max(0.0, (float)$v) : null;
                if ($power !== null) $sum['power_w'] += $power;
            }
            $sum['online'] += $online ? 1 : 0;
            $sum['connected'] += $connected ? 1 : 0;
            $sum['charging'] += $charging ? 1 : 0;
            $sum['boxes'][] = ['n' => $meta['n'], 'dkey' => $meta['dkey'], 'state' => $st,
                               'online' => $online, 'connected' => $connected,
                               'charging' => $charging, 'power_w' => $power];
        }
        usort($sum['boxes'], static fn($a, $b) => $a['n'] <=> $b['n']);
        $out[$kind] = $sum;
    }
    return $out;
}

function action_state(): void
{
    $pdo = sc_db();
    // Every ems_* timestamp is naive UTC: UNIX_TIMESTAMP()/FROM_UNIXTIME() only
    // agree with PHP's epoch in a UTC session.
    $pdo->exec("SET time_zone = '+00:00'");
    $site = ems_control_site();
    $now = time();

    // ---- latest values (ems_latest snapshot, constant-time) ----------------
    $values = [];
    $stamp = [];
    $stmt = $pdo->prepare(
        'SELECT device, channel, value, UNIX_TIMESTAMP(ts) AS u FROM ems_latest WHERE site = ?'
    );
    $stmt->execute([$site]);
    foreach ($stmt->fetchAll() as $r) {
        if ($r['value'] === null) continue;
        $values[$r['device']][$r['channel']] = round((float)$r['value'], 2);
        $stamp[$r['device']] = max($stamp[$r['device']] ?? 0, (int)$r['u']);
    }

    // ---- the EMS mirror: live block, applied setpoints, pilot --------------
    [$setpoints, $mirrorAt] = ov_mirror($pdo);
    $live = null;
    $liveBlk = null;
    $liveAt = null;
    $blk = $setpoints['_live'] ?? null;
    if (is_array($blk) && is_array($blk['values'] ?? null)) {
        $at = ov_epoch($blk['ts'] ?? null);
        $until = ov_epoch($blk['until'] ?? null);
        $interval = (float)($blk['interval_s'] ?? 5);
        // A block is live while its window runs and it is not older than a
        // few of its own cycles (the EMS may have stopped publishing it).
        if ($at !== null && $until !== null && $until > $now && $now - $at < max(30, 4 * $interval)) {
            $live = ['active' => true, 'until' => $until, 'interval_s' => $interval, 'at' => $at];
            $liveBlk = $blk;
            $liveAt = $at;
            foreach ($blk['values'] as $dev => $chs) {
                if (!is_array($chs)) continue;
                if (($stamp[$dev] ?? 0) > $at) continue;   // the DB is fresher
                foreach ($chs as $ch => $v) {
                    if (is_numeric($v)) $values[$dev][$ch] = (float)$v;
                }
                $stamp[$dev] = $at;
            }
        }
    }
    $strategy = is_array($setpoints['_strategy'] ?? null) ? $setpoints['_strategy'] : null;
    $pilotMap = is_array($strategy['pilot'] ?? null) ? $strategy['pilot'] : [];
    $controls = [];
    foreach (OV_CONTROLS[$site] ?? [] as [$dkey, $cid]) {
        $key = $cid === '' ? $dkey : "{$dkey}/{$cid}";
        $mode = $pilotMap[$key] ?? ($pilotMap[$dkey] ?? 'manual');
        $controls[$key] = [
            'pilot'   => $mode === 'auto' ? 'auto' : 'manual',
            'applied' => ov_applied($setpoints, $dkey, $cid),
        ];
    }

    // ---- price of the current quarter-hour ---------------------------------
    $cost = sc_billing_config()['cost'];
    $price = ov_price_now(sc_dayahead_slots($cost, $now), $cost, $now);
    if ($price === null && isset($values["signals_{$site}"]['dayahead_eur_mwh'])) {
        $price = ov_price_row((float)$values["signals_{$site}"]['dayahead_eur_mwh'], $cost);
    }

    $ages = [];
    foreach ($stamp as $dev => $u) $ages[$dev] = max(0, $now - $u);

    $out = [
        'ok'       => true,
        'site'     => $site,
        'now'      => $now,
        'values'   => $values ?: new stdClass(),
        'ages'     => $ages ?: new stdClass(),
        'live'     => $live,
        'controls' => $controls ?: new stdClass(),
        'strategy' => [
            'available'  => $strategy !== null,
            'state'      => $strategy['state'] ?? null,
            'interval_s' => $strategy['interval_s'] ?? null,
            'mirror_age' => $mirrorAt ? max(0, $now - $mirrorAt) : null,
        ],
        'price'    => $price,
    ];
    if ($site === 'b52') {
        $out['ocpp'] = ov_ocpp_b52($pdo, $now);
    }
    if ($live !== null) {
        $since = isset($_GET['since']) && ctype_digit((string)$_GET['since']) ? (int)$_GET['since'] : 0;
        $out['fast'] = ov_fast_history($site, $liveBlk, $liveAt, $since, $now);
    }
    sc_json($out);
}

function action_day(): void
{
    $pdo = sc_db();
    $site = ems_control_site();
    $now = time();
    $tz = new DateTimeZone(EMS_CONTROL_TZ);
    $midnight = (new DateTimeImmutable('@' . $now))->setTimezone($tz)->setTime(0, 0);
    $t0 = $midnight->getTimestamp();
    $t1 = $midnight->modify('+1 day')->getTimestamp();      // 23 or 25 h on DST days
    $step = OV_DAY_STEP_S;
    $count = (int)ceil((min($now, $t1) - $t0) / $step);

    $series = [];
    $stmt = $pdo->prepare(
        "SELECT FLOOR((UNIX_TIMESTAMP(ts) - ?) / $step) AS b, AVG(value) AS v
           FROM ems_readings
          WHERE device = ? AND channel = ? AND ts >= FROM_UNIXTIME(?)
          GROUP BY b ORDER BY b"
    );
    // ems_readings.ts is naive UTC: FROM_UNIXTIME/UNIX_TIMESTAMP only mean
    // the same thing as PHP's epoch in a UTC session.
    $pdo->exec("SET time_zone = '+00:00'");
    foreach (OV_DAY_SERIES[$site] ?? [] as [$dev, $ch]) {
        $arr = array_fill(0, max(0, $count), null);
        $stmt->execute([$t0, $dev, $ch, $t0]);
        foreach ($stmt->fetchAll() as $r) {
            $i = (int)$r['b'];
            if ($i >= 0 && $i < $count && $r['v'] !== null) $arr[$i] = round((float)$r['v'], 1);
        }
        $series["{$dev}/{$ch}"] = $arr;
    }

    $cost = sc_billing_config()['cost'];
    $prices = [];
    foreach (sc_dayahead_slots($cost, $now) ?? [] as [$t, $p]) {
        if ($t >= $t0 && $t < $t1) $prices[] = [(int)$t, round((float)$p, 2)];
    }

    sc_json([
        'ok'     => true,
        'site'   => $site,
        'now'    => $now,
        't0'     => $t0,
        't1'     => $t1,
        'step'   => $step,
        'series' => $series ?: new stdClass(),
        'prices' => $prices,
        'tariff' => ['vat' => $cost['vat'], 'tau_vol' => $cost['tau_vol'],
                     'lambda' => $cost['lambda'], 'c_inj' => OV_INJECTION_COST],
    ]);
}

function action_recent(): void
{
    $pdo = sc_db();
    $pdo->exec("SET time_zone = '+00:00'");
    $site = ems_control_site();
    $since = time() - OV_FAST_WINDOW_S;
    $rows = [];
    $stmt = $pdo->prepare(
        'SELECT UNIX_TIMESTAMP(ts) AS t, channel, value FROM ems_readings
          WHERE device = ? AND channel = ? AND ts >= FROM_UNIXTIME(?) ORDER BY ts'
    );
    foreach (OV_FAST_CHANNELS[$site] ?? [] as $dev => $channels) {
        foreach ($channels as $ch) {
            $stmt->execute([$dev, $ch, $since]);
            foreach ($stmt->fetchAll() as $r) {
                if ($r['value'] === null) continue;
                $rows[(int)$r['t']][$dev][$ch] = round((float)$r['value'], 2);
            }
        }
    }
    ksort($rows);
    $out = [];
    foreach ($rows as $t => $v) $out[] = ['t' => $t, 'values' => $v];
    sc_json(['ok' => true, 'site' => $site, 'now' => time(), 'samples' => $out]);
}

function action_burst(array $body): void
{
    $site = ems_control_site();
    $on = !empty($body['on']);
    $params = ['full' => true, 'reason' => 'vue d’ensemble'];
    if ($on) {
        $params['seconds'] = OV_BURST_SECONDS;
        $params['interval_s'] = OV_BURST_INTERVAL[$site] ?? 10;
    } else {
        $params['stop'] = true;
    }
    sc_json(['ok' => true, 'id' => ems_enqueue(EMS_PSEUDO_DEVICE, 'burst', $params)]
        + ($on ? ['seconds' => $params['seconds'], 'interval_s' => $params['interval_s']] : []));
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$action = $_GET['action'] ?? '';
try {
    if ($method === 'GET' && $action === 'state') {
        action_state();
    } elseif ($method === 'GET' && $action === 'day') {
        action_day();
    } elseif ($method === 'GET' && $action === 'recent') {
        action_recent();
    } elseif ($method === 'POST' && $action === 'burst') {
        if (($_SERVER['HTTP_X_REQUESTED_WITH'] ?? '') !== 'XMLHttpRequest') {
            ems_fail('missing X-Requested-With header', 403);
        }
        $body = json_decode(file_get_contents('php://input') ?: '[]', true);
        action_burst(is_array($body) ? $body : []);
    } else {
        ems_fail('unknown action', 404);
    }
} catch (Throwable $e) {
    ems_fail('erreur serveur : ' . $e->getMessage(), 500);
}
