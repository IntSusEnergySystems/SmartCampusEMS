<?php
/**
 * Stub of smartcampus EMS/ems_host_ocpp.php for the CI parity test. With SteVe
 * unreachable (ocpp_presence.php stub) the real ov_ocpp_b52() returns null too.
 */
function ov_ocpp_b52(PDO $pdo, int $now): ?array
{
    return null;
}
