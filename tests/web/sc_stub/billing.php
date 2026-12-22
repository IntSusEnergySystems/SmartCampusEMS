<?php
/**
 * Stub of smartcampus includes/billing.php for the CI parity test (run.sh):
 * the same price model as ems_host.test.php, so the three adapters agree.
 */
require_once __DIR__ . '/db.php';

function sc_billing_config(?PDO $pdo = null, bool $fresh = false): array
{
    return ['cost' => ['vat' => 0.21, 'tau_vol' => 91.07, 'lambda' => 0.05]];
}

function sc_uliege_cost_ct(float $eurPerMwh, array $cost): float
{
    return (1.0 + $cost['lambda']) * (1.0 + $cost['vat']) * ($eurPerMwh + $cost['tau_vol']) / 10.0;
}

function sc_dayahead_slots(array $cost, ?int $now = null): ?array
{
    $now = $now ?? time();
    $t0 = (int)(floor($now / 86400) * 86400);
    $slots = [];
    for ($i = 0; $i < 96; $i++) {
        $slots[] = [$t0 + $i * 900, 100.0];
    }
    return $slots;
}
