<?php
/**
 * No-hooks test host adapter for B5 (T-WEB-3).
 */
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
];
