<?php
/**
 * Minimal host adapter for SmartCampusEMS (web/includes/host.php).
 *
 * Reads database settings and site configuration directory from environment
 * variables, disables real-time mode, and registers no optional hooks.
 */
return [
    'site_config_dir' => getenv('EMS_SITE_CONFIG_DIR') ?: dirname(__DIR__, 2) . '/config',
    'db' => [
        'host'    => getenv('EMS_DB_HOST') ?: '127.0.0.1',
        'name'    => getenv('EMS_DB_NAME') ?: 'smartcampus',
        'user'    => getenv('EMS_DB_USER') ?: 'root',
        'pass'    => getenv('EMS_DB_PASS') ?: '',
        'charset' => getenv('EMS_DB_CHARSET') ?: 'utf8mb4',
    ],
    'realtime' => filter_var(getenv('EMS_REALTIME') ?: 'false', FILTER_VALIDATE_BOOLEAN),
    'hooks' => [],
];
