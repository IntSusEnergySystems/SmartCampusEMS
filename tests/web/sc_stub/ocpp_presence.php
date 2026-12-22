<?php
/** Stub of smartcampus includes/ocpp_presence.php for the CI parity test: SteVe's database is unreachable. */
require_once __DIR__ . '/db.php';

function sc_ocpp_steve_db(): ?PDO
{
    return null;
}

function sc_ocpp_presence_now(PDO $pdo, array $chargeBoxIds, int $at): array
{
    return [];
}
