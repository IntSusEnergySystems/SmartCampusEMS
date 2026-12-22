<?php
/** Stub of smartcampus includes/ocpp_monitoring.php for the CI parity test: no Autel charger. */
require_once __DIR__ . '/ocpp_presence.php';

const SC_OCPP_AUTEL = [];

function sc_ocpp_latest_payload(PDO $steve, PDO $pdo): array
{
    return [];
}

function sc_ocpp_series_payload(PDO $steve, PDO $pdo, string $device, array $channels, string $range, int $maxpoints): array
{
    return [];
}
