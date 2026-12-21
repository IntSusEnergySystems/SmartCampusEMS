<?php
/**
 * Smart Campus V2G — EMS monitoring API.
 *
 * Reads the homemade Smart Campus EMS tables (`ems_devices`, `ems_channels`,
 * `ems_readings`) populated by the Pi collector → MQTT → bridge pipeline.
 * The Monitoring tab (`/monitoring/`, assets/js/monitoring.js) polls this endpoint.
 *
 * While tables or data are missing, each action returns
 * {"available": false, "reason": "..."} and the UI shows a graceful offline state.
 *
 * GET ?action=devices&site=b49
 *   {
 *     "available": true,
 *     "devices": [
 *       {"site":"b49","dkey":"sma_b49","name":"…","type":"…","ip":"…","description":null}
 *     ]
 *   }
 *
 * GET ?action=latest&site=b49
 *   {
 *     "available": true,
 *     "ts": "2026-06-22T14:30:00Z",
 *     "data": { "sma_b49": { "ac_power": {"value": 1234.5, "unit": "W", "ts": "…Z"} } },
 *     "alerts": [ {"id":"devices","severity":"warning","message":"…"} ]
 *   }
 *
 * GET ?action=stats&device=sigen_b52_stack[&days=30]
 *   A stationary battery's operation over the last N complete days, from the
 *   daily rows of ems_daily_stats (migration 032, includes/ems_stats.php):
 *   energy, round-trip efficiency, own consumption, average prices, benefit,
 *   one row per day and the average 15-min profile. A missing recent day is
 *   computed on the spot (the daily cron normally did it).
 *
 * GET ?action=series&device=sma_b49&channels=ac_power,dc_power&range=day[&maxpoints=500]
 *   range: day (24 h) | week (168 h) | month (720 h) | all (full history).
 *   Legacy: &hours=24 when range is omitted (response echoes "range":"hours:24").
 *   maxpoints: target point count, clamped 50..2000 (default 500).
 *   Server-side SQL time-bucketing (AVG per bucket); bucketSec ≥ 60 s.
 *   Source tier is chosen from the desired bucket size: raw ems_readings for
 *   bucket < 15 min, else the ems_readings_15m / _1h / _1d rollups (migration
 *   008) so long-range plots stay constant-time. Falls back to raw if a rollup
 *   is empty. See docs/monitoring_data_strategy.md.
 *   {
 *     "available": true,
 *     "labels": ["2026-06-21T14:30:00Z", …],
 *     "series": { "ac_power": […], "dc_power": […] },
 *     "units": { "ac_power": "W", "dc_power": "W" },
 *     "bucketSec": 300,
 *     "range": "day"
 *   }
 *
 * GET ?action=ocpp_latest&site=b52
 *   The ten B52 Autel AC chargers, read live from SteVe (`stevedb`) rather
 *   than from ems_readings, through the badge module's account (config
 *   `ocpp.db`). Same shape as `latest` above. With that account missing or
 *   SteVe's database unreachable it degrades to
 *   {"available":false,"reason":"ocpp_db_unavailable"} rather than a 500.
 *   See includes/ocpp_monitoring.php.
 *
 * GET ?action=ocpp_series&device=autel_b52_01&channels=power_active&range=day[&maxpoints=500]
 *   range: day | week | month | all ('all' capped to a month — see
 *   sc_ocpp_series_payload()). Same shape as `series` above, plus
 *   "requestedRange" (what the caller asked for, vs. "range" which is the
 *   effective window actually served).
 */

require_once __DIR__ . '/../includes/db.php';

/** Allow alnum + underscore identifiers (device dkey, channel ckey). */
function ems_valid_id(string $s): bool
{
    return (bool)preg_match('/^[a-zA-Z0-9_]+$/', $s);
}

function ems_fail(string $reason): void
{
    sc_json(['available' => false, 'reason' => $reason]);
}

/** True if a table exists in the current database (safe before a migration is applied). */
function ems_table_exists(PDO $pdo, string $table): bool
{
    return (bool)$pdo->query(
        'SELECT 1 FROM information_schema.tables
          WHERE table_schema = DATABASE() AND table_name = '
        . $pdo->quote($table)
    )->fetch();
}

/** EMS `ems_readings.ts` is naive UTC in MySQL — emit ISO-8601 with Z suffix. */
function ems_ts_iso_utc(?string $ts): ?string
{
    if ($ts === null || $ts === '') {
        return null;
    }
    $dt = new DateTime($ts, new DateTimeZone('UTC'));

    return $dt->format('Y-m-d\TH:i:s\Z');
}

try {
    $pdo = sc_db();
    $action = $_GET['action'] ?? '';

    if ($action === 'devices') {
        $site = $_GET['site'] ?? '';
        if (!ems_valid_id($site)) {
            ems_fail('invalid_site');
        }

        $stmt = $pdo->prepare(
            'SELECT site, dkey, name, type, ip, description
               FROM ems_devices
              WHERE site = ? AND active = 1
              ORDER BY dkey'
        );
        $stmt->execute([$site]);
        $devices = $stmt->fetchAll();

        if (!$devices) {
            ems_fail('no_devices');
        }

        sc_json(['available' => true, 'devices' => $devices]);
    }

    if ($action === 'latest') {
        $site = $_GET['site'] ?? '';
        if (!ems_valid_id($site)) {
            ems_fail('invalid_site');
        }

        // Prefer the tiny ems_latest snapshot (migration 009) — constant-time,
        // one row per channel. Fall back to the MAX(ts)-per-channel subquery
        // on raw (used until 009 is applied, or if the snapshot is empty).
        if (ems_table_exists($pdo, 'ems_latest')) {
            $stmt = $pdo->prepare(
                'SELECT l.ts, l.device, l.channel, l.value, c.unit
                   FROM ems_latest l
                   LEFT JOIN ems_channels c
                     ON c.device_dkey = l.device AND c.ckey = l.channel
                  WHERE l.site = ?
                  ORDER BY l.device, l.channel'
            );
            $stmt->execute([$site]);
            $rows = $stmt->fetchAll();
        }

        if (empty($rows)) {
            // Latest timestamp per (device, channel) for this site.
            $stmt = $pdo->prepare(
                'SELECT r.ts, r.device, r.channel, r.value, c.unit
                   FROM ems_readings r
                   INNER JOIN (
                       SELECT device, channel, MAX(ts) AS max_ts
                         FROM ems_readings
                        WHERE site = ?
                        GROUP BY device, channel
                   ) latest
                     ON r.device = latest.device
                    AND r.channel = latest.channel
                    AND r.ts = latest.max_ts
                   LEFT JOIN ems_channels c
                     ON c.device_dkey = r.device AND c.ckey = r.channel
                  WHERE r.site = ?
                  ORDER BY r.device, r.channel'
            );
            $stmt->execute([$site, $site]);
            $rows = $stmt->fetchAll();
        }

        if (!$rows) {
            ems_fail('no_data');
        }

        $data = [];
        $maxTs = null;
        foreach ($rows as $row) {
            $dev = $row['device'];
            $chan = $row['channel'];
            if (!isset($data[$dev])) {
                $data[$dev] = [];
            }
            $data[$dev][$chan] = [
                'value' => $row['value'] !== null ? (float)$row['value'] : null,
                'unit'  => $row['unit'],
                'ts'    => ems_ts_iso_utc($row['ts']),
            ];
            if ($maxTs === null || $row['ts'] > $maxTs) {
                $maxTs = $row['ts'];
            }
        }

        $alerts = [];
        if (ems_table_exists($pdo, 'ems_alerts')) {
            $al = $pdo->prepare(
                "SELECT alert_key, severity, message, detail, opened_at, updated_at
                   FROM ems_alerts
                  WHERE site = ? AND status = 'active'
                  ORDER BY FIELD(severity, 'error', 'warning', 'info') ASC, opened_at ASC"
            );
            $al->execute([$site]);
            foreach ($al->fetchAll() as $row) {
                $detail = $row['detail'];
                if (is_string($detail) && $detail !== '') {
                    $decoded = json_decode($detail, true);
                    $detail = is_array($decoded) ? $decoded : $detail;
                }
                $alerts[] = [
                    'id'         => $row['alert_key'],
                    'severity'   => $row['severity'],
                    'message'    => $row['message'],
                    'detail'     => $detail,
                    'opened_at'  => ems_ts_iso_utc($row['opened_at']),
                    'updated_at' => ems_ts_iso_utc($row['updated_at']),
                ];
            }
        }

        $out = [
            'available' => true,
            'ts'        => ems_ts_iso_utc($maxTs),
            'data'      => $data,
            'alerts'    => $alerts,
        ];
        // Real-time switch (docs/realtime.md): tells monitoring.js to refresh
        // faster. Absent with the switch off — the payload is as before.
        if (sc_realtime()) $out['realtime'] = true;
        sc_json($out);
    }

    if ($action === 'series') {
        $device = $_GET['device'] ?? '';
        if (!ems_valid_id($device)) {
            ems_fail('invalid_device');
        }

        $channelsRaw = $_GET['channels'] ?? '';
        $channels = array_values(array_filter(
            array_map('trim', explode(',', $channelsRaw)),
            'ems_valid_id'
        ));
        if (!$channels) {
            ems_fail('invalid_channels');
        }

        $rangeParam = $_GET['range'] ?? '';
        $useAll = false;
        $effectiveRange = 'day';
        $hours = 24;
        $minTs = null;

        if ($rangeParam !== '') {
            switch ($rangeParam) {
                case 'day':
                    $hours = 24;
                    $effectiveRange = 'day';
                    break;
                case 'week':
                    $hours = 168;
                    $effectiveRange = 'week';
                    break;
                case 'month':
                    $hours = 720;
                    $effectiveRange = 'month';
                    break;
                case 'all':
                    $useAll = true;
                    $effectiveRange = 'all';
                    break;
                default:
                    ems_fail('invalid_range');
            }
        } elseif (isset($_GET['hours'])) {
            $hours = (int)$_GET['hours'];
            if ($hours < 1) {
                $hours = 1;
            }
            if ($hours > 720) {
                $hours = 720;
            }
            $effectiveRange = 'hours:' . $hours;
        }

        $maxpoints = isset($_GET['maxpoints']) ? (int)$_GET['maxpoints'] : 500;
        if ($maxpoints < 50) {
            $maxpoints = 50;
        }
        if ($maxpoints > 2000) {
            $maxpoints = 2000;
        }

        $placeholders = implode(',', array_fill(0, count($channels), '?'));

        if ($useAll) {
            $spanStmt = $pdo->prepare(
                "SELECT MIN(ts) AS mn, MAX(ts) AS mx
                   FROM ems_readings
                  WHERE device = ?
                    AND channel IN ($placeholders)"
            );
            $spanStmt->execute(array_merge([$device], $channels));
            $span = $spanStmt->fetch();
            if (!$span || $span['mn'] === null) {
                ems_fail('no_data');
            }
            $minTs = $span['mn'];
            $windowSeconds = max(60, strtotime($span['mx']) - strtotime($span['mn']));
        } else {
            $windowSeconds = $hours * 3600;
        }

        // ---- Pick the source tier based on the desired bucket size ----------
        // Raw ems_readings (1-min) is used for short windows (bucket < 15 min,
        // bounded and fast via idx_dev_chan_ts). Coarser windows read a
        // pre-aggregated rollup tier (migration 008) so long-range charts stay
        // constant-time as history grows. If the chosen rollup is empty (e.g.
        // before the initial backfill), we transparently fall back to raw.
        // See docs/monitoring_data_strategy.md.
        $bucketSec = max(60, (int)ceil($windowSeconds / $maxpoints));

        $tiers = [
            ['ems_readings_15m', 900],
            ['ems_readings_1h',  3600],
            ['ems_readings_1d',  86400],
        ];
        $sourceTable = 'ems_readings';
        $sourceCol   = 'ts';
        if ($bucketSec >= 900) {
            foreach ($tiers as $tier) {
                if ($bucketSec >= $tier[1]) {
                    $sourceTable = $tier[0];
                    $sourceCol   = 'ts_bucket';
                }
            }
        }

        // Validated integers; inline in SQL (native prepares cannot bind inside
        // INTERVAL ? HOUR or FLOOR(.../?) — see includes/db.php). $sourceTable
        // and $sourceCol come from the hard-coded $tiers list, not user input.
        $bucketExpr = "FROM_UNIXTIME(FLOOR(UNIX_TIMESTAMP($sourceCol)/$bucketSec)*$bucketSec)";
        // Weight tier rows by their raw-sample count when re-bucketing; plain
        // AVG over raw values for the raw source.
        $valueExpr = ($sourceTable === 'ems_readings')
            ? 'AVG(value)'
            : 'SUM(avg_value * cnt) / NULLIF(SUM(cnt), 0)';

        if ($useAll) {
            $timeCond = "$sourceCol >= ?";
            $params = array_merge([$device], $channels, [$minTs]);
        } else {
            $timeCond = "$sourceCol >= UTC_TIMESTAMP() - INTERVAL $hours HOUR";
            $params = array_merge([$device], $channels);
        }

        $stmt = $pdo->prepare(
            "SELECT $bucketExpr AS bucket_ts,
                    channel,
                    $valueExpr AS value
               FROM $sourceTable
              WHERE device = ?
                AND channel IN ($placeholders)
                AND $timeCond
              GROUP BY bucket_ts, channel
              ORDER BY bucket_ts ASC"
        );
        $stmt->execute($params);
        $rows = $stmt->fetchAll();

        // Fallback to raw if the rollup tier is not populated yet.
        if (!$rows && $sourceTable !== 'ems_readings') {
            $rawBucketExpr = "FROM_UNIXTIME(FLOOR(UNIX_TIMESTAMP(ts)/$bucketSec)*$bucketSec)";
            $rawTimeCond = $useAll
                ? 'ts >= ?'
                : "ts >= UTC_TIMESTAMP() - INTERVAL $hours HOUR";
            $stmt = $pdo->prepare(
                "SELECT $rawBucketExpr AS bucket_ts,
                        channel,
                        AVG(value) AS value
                   FROM ems_readings
                  WHERE device = ?
                    AND channel IN ($placeholders)
                    AND $rawTimeCond
                  GROUP BY bucket_ts, channel
                  ORDER BY bucket_ts ASC"
            );
            $stmt->execute($params);
            $rows = $stmt->fetchAll();
        }

        if (!$rows) {
            ems_fail('no_data');
        }

        // Units from ems_channels.
        $unitStmt = $pdo->prepare(
            "SELECT ckey, unit FROM ems_channels WHERE device_dkey = ? AND ckey IN ($placeholders)"
        );
        $unitStmt->execute(array_merge([$device], $channels));
        $units = [];
        foreach ($unitStmt->fetchAll() as $u) {
            $units[$u['ckey']] = $u['unit'];
        }

        // Pivot: bucket_ts → channel → averaged value.
        $byTs = [];
        foreach ($rows as $row) {
            $ts = $row['bucket_ts'];
            if (!isset($byTs[$ts])) {
                $byTs[$ts] = [];
            }
            $byTs[$ts][$row['channel']] = $row['value'] !== null
                ? round((float)$row['value'], 3)
                : null;
        }

        $rawLabels = array_keys($byTs);
        $labels = array_map(
            static fn(string $ts): string => ems_ts_iso_utc($ts) ?? $ts,
            $rawLabels
        );

        $series = [];
        foreach ($channels as $ch) {
            $series[$ch] = [];
            foreach ($rawLabels as $ts) {
                $series[$ch][] = $byTs[$ts][$ch] ?? null;
            }
        }

        sc_json([
            'available' => true,
            'labels'    => $labels,
            'series'    => $series,
            'units'     => $units,
            'bucketSec' => $bucketSec,
            'range'     => $effectiveRange,
        ]);
    }

    if ($action === 'stats') {
        require_once __DIR__ . '/../includes/ems_stats.php';
        $device = $_GET['device'] ?? '';
        if (!isset(EMS_STATS_BATTERIES[$device])) {
            ems_fail('invalid_device');
        }
        if (!ems_stats_ready($pdo)) {
            ems_fail('no_stats_table');
        }
        $days = max(1, min(90, (int)($_GET['days'] ?? 30)));
        ems_stats_update($pdo, 3, false, false);   // missing days only, ≤ 3; the cron does the rest
        header('Cache-Control: public, max-age=600');
        sc_json(ems_stats_summary($pdo, $device, $days));
    }

    if ($action === 'ocpp_latest' || $action === 'ocpp_series') {
        require_once __DIR__ . '/../includes/ocpp_monitoring.php';

        // SteVe's database, through the badge module's account (`ocpp.db`).
        $steve = sc_ocpp_steve_db();
        if (!$steve) {
            ems_fail('ocpp_db_unavailable');
        }

        try {
            if ($action === 'ocpp_latest') {
                $site = $_GET['site'] ?? '';
                if (!ems_valid_id($site)) {
                    ems_fail('invalid_site');
                }
                sc_json(sc_ocpp_latest_payload($steve, $pdo));
            }

            $device = $_GET['device'] ?? '';
            if (!ems_valid_id($device)) {
                ems_fail('invalid_device');
            }
            $channels = array_values(array_filter(
                array_map('trim', explode(',', $_GET['channels'] ?? '')),
                'ems_valid_id'
            ));
            if (!$channels) {
                ems_fail('invalid_channels');
            }
            $range = $_GET['range'] ?? 'day';
            if (!in_array($range, ['day', 'week', 'month', 'all'], true)) {
                ems_fail('invalid_range');
            }
            $maxpoints = isset($_GET['maxpoints']) ? (int)$_GET['maxpoints'] : 500;
            $maxpoints = max(50, min(2000, $maxpoints));

            sc_json(sc_ocpp_series_payload($steve, $pdo, $device, $channels, $range, $maxpoints));
        } catch (PDOException $e) {
            // A table the `ocpp.db` account cannot read, or SteVe's schema
            // moved. The page renders its offline state; it must never see a
            // 500.
            ems_fail('ocpp_db_unavailable');
        }
    }

    ems_fail('unknown_action');

} catch (Throwable $e) {
    sc_json(['available' => false, 'reason' => 'no_db']);
}
