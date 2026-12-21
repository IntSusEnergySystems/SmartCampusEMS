<?php
/**
 * Mimics smartcampus/includes/db.php: declares sc_* helpers WITHOUT function_exists guards.
 * Used by ems_host.sc_like.php (T-WEB-4) to prove web/includes/db.php loads the adapter first.
 */
function sc_config(): array
{
    return [
        'db' => [
            'host'    => getenv('EMS_DB_HOST') ?: '127.0.0.1',
            'name'    => getenv('EMS_DB_NAME') ?: 'smartcampus',
            'user'    => getenv('EMS_DB_USER') ?: 'root',
            'pass'    => getenv('EMS_DB_PASS') ?: '',
            'charset' => 'utf8mb4',
        ],
        'realtime' => false,
    ];
}

function sc_realtime(): bool
{
    return !empty(sc_config()['realtime']);
}

function sc_db(): PDO
{
    static $pdo = null;
    if ($pdo !== null) return $pdo;
    $c = sc_config()['db'];
    $dsn = sprintf('mysql:host=%s;dbname=%s;charset=%s', $c['host'], $c['name'], $c['charset']);
    $pdo = new PDO($dsn, $c['user'], $c['pass'], [
        PDO::ATTR_ERRMODE            => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        PDO::ATTR_EMULATE_PREPARES   => false,
    ]);
    return $pdo;
}

function sc_json($data, int $status = 200): void
{
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
    exit;
}
