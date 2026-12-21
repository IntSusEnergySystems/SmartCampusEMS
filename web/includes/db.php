<?php
require_once __DIR__ . '/host.php';
ems_host();   // load the host adapter BEFORE declaring anything below

if (!function_exists('sc_config')) {
    function sc_config(): array
    {
        return ems_host();
    }
}

if (!function_exists('sc_realtime')) {
    function sc_realtime(): bool
    {
        return !empty(ems_host()['realtime']);
    }
}

if (!function_exists('sc_db')) {
    function sc_db(): PDO
    {
        static $pdo = null;
        if ($pdo !== null) return $pdo;
        $c = ems_host()['db'];
        $dsn = sprintf('mysql:host=%s;dbname=%s;charset=%s', $c['host'], $c['name'], $c['charset'] ?? 'utf8mb4');
        $pdo = new PDO($dsn, $c['user'], $c['pass'], [
            PDO::ATTR_ERRMODE            => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
            PDO::ATTR_EMULATE_PREPARES   => false,
        ]);
        return $pdo;
    }
}

if (!function_exists('sc_json')) {
    /** Send JSON and exit. */
    function sc_json($data, int $status = 200): void
    {
        http_response_code($status);
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
        exit;
    }
}
