<?php
/** Smart Campus host adapter for the EMS pages (SmartCampusEMS web/includes/host.php). */
$root = dirname(__DIR__);                                   // smartcampus checkout
require_once $root . '/includes/db.php';                    // sc_db(), sc_json(), sc_config(), sc_realtime()
require_once $root . '/includes/billing.php';               // sc_billing_config(), sc_uliege_cost_ct(), sc_dayahead_slots()
require_once $root . '/includes/charge_live.php';
require_once $root . '/includes/ocpp_monitoring.php';       // sc_ocpp_latest_payload(), sc_ocpp_series_payload()
require_once $root . '/includes/ocpp_presence.php';         // sc_ocpp_steve_db(), sc_ocpp_presence_now()
require_once __DIR__ . '/ems_host_ocpp.php';                // ov_ocpp_b52(), ov_ocpp_read(), moved from overview-api.php

return [
    'site_config_dir' => __DIR__ . '/config',
    'db'       => sc_config()['db'],
    'realtime' => sc_realtime(),
    'hooks' => [
        'price_cost_config'    => fn() => sc_billing_config()['cost'],
        'price_buy_ct'         => fn(float $eurMwh, array $cost) => sc_uliege_cost_ct($eurMwh, $cost),
        'price_dayahead_slots' => fn(array $cost, int $now) => sc_dayahead_slots($cost, $now),
        'overview_extra'       => fn(string $site, PDO $pdo, int $now) => $site === 'b52' ? ['ocpp' => ov_ocpp_b52($pdo, $now)] : [],
        'monitoring_action'    => function (string $action, PDO $pdo, string $site) {
            if ($action !== 'ocpp_latest' && $action !== 'ocpp_series') return null;

            // SteVe's database, through the badge module's account (`ocpp.db`).
            $steve = sc_ocpp_steve_db();
            if (!$steve) {
                ems_fail('ocpp_db_unavailable');
            }

            try {
                if ($action === 'ocpp_latest') {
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
                ems_fail('ocpp_db_unavailable');
            }
        },
    ],
];
