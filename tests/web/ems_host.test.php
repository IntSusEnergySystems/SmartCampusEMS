<?php
/**
 * Test host adapter for the PHP API contract tests (T-WEB-1, T-WEB-2).
 */
$cost = [
    'vat'     => 0.21,
    'tau_vol' => 91.07,
    'lambda'  => 0.05,
];

return [
    'site_config_dir' => dirname(__DIR__) . '/fixtures/sites/campus/config',
    'db' => [
        'host'    => getenv('EMS_DB_HOST') ?: '127.0.0.1',
        'name'    => getenv('EMS_DB_NAME') ?: 'smartcampus',
        'user'    => getenv('EMS_DB_USER') ?: 'root',
        'pass'    => getenv('EMS_DB_PASS') ?: '',
        'charset' => 'utf8mb4',
    ],
    'realtime' => false,
    'hooks' => [
        'price_cost_config' => fn() => $cost,
        'price_buy_ct'      => fn(float $eurMwh, array $c) =>
            (1.0 + $c['lambda']) * (1.0 + $c['vat']) * ($eurMwh + $c['tau_vol']) / 10.0,
        'price_dayahead_slots' => function (array $c, int $now): array {
            $t0 = (int)(floor($now / 86400) * 86400);
            $slots = [];
            for ($i = 0; $i < 96; $i++) {
                $slots[] = [$t0 + $i * 900, 100.0];
            }
            return $slots;
        },
        'overview_extra' => fn(string $site, PDO $pdo, int $now) =>
            $site === 'b52' ? ['ocpp' => null] : [],
    ],
];
