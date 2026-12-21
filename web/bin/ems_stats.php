<?php
/**
 * Smart Campus EMS — daily battery statistics (ems_daily_stats, migration 032).
 *
 * Normally run by bin/programme_cron.php once a day (14:30); by hand for a
 * backfill or a check:
 *
 *   php bin/ems_stats.php                 compute the missing days (+ the last two)
 *   php bin/ems_stats.php --all           recompute every day since the strategy started
 *   php bin/ems_stats.php --day=2026-11-20 --print   one day, printed, nothing written
 *   php bin/ems_stats.php --summary[=30]  the figures the Monitoring page shows
 *
 * Reference: docs/ems_battery_stats.md. CLI only (bin/ is denied to the web).
 */

declare(strict_types=1);

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit("Not found\n");
}

require_once dirname(__DIR__) . '/includes/ems_stats.php';

$opts = getopt('', ['all', 'day:', 'print', 'summary::', 'device:', 'help']);
if (isset($opts['help'])) {
    echo "Usage : php bin/ems_stats.php [--all] [--day=AAAA-MM-JJ --print] [--summary[=30]] [--device=sigen_b52_stack]\n";
    exit(0);
}
$pdo = sc_db();
$dkey = (string)($opts['device'] ?? array_key_first(EMS_STATS_BATTERIES));

if (isset($opts['day'])) {
    $stats = ems_stats_compute_day($pdo, $dkey, (string)$opts['day']);
    unset($stats['profile']);
    echo json_encode($stats, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE), "\n";
    exit(0);
}
if (isset($opts['summary'])) {
    $s = ems_stats_summary($pdo, $dkey, (int)($opts['summary'] ?: 30));
    unset($s['profile'], $s['daily']);
    echo json_encode($s, JSON_PRETTY_PRINT | JSON_UNESCAPED_UNICODE), "\n";
    exit(0);
}
foreach (ems_stats_update($pdo, 400, isset($opts['all'])) as $line) echo $line, "\n";
