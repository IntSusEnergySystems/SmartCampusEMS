<?php
/** The host adapter: everything the EMS pages need from the site that serves them. */
function ems_host(): array
{
    static $host = null;
    if ($host !== null) return $host;
    $file = $_SERVER['EMS_HOST_CONFIG'] ?? getenv('EMS_HOST_CONFIG') ?: '';
    if ($file === '') $file = dirname(__DIR__, 3) . '/ems_host.php';   // <site>/EMS/ems_host.php
    if (!is_file($file)) {
        error_log("EMS: host adapter not found: {$file}");
        http_response_code(500);
        exit('EMS host adapter not configured');
    }
    $host = require $file;
    if (!is_array($host)) { http_response_code(500); exit('EMS host adapter invalid'); }
    return $host;
}

/** Call an optional host hook; null when the host does not provide it. */
function ems_hook(string $name, ...$args)
{
    $fn = ems_host()['hooks'][$name] ?? null;
    return is_callable($fn) ? $fn(...$args) : null;
}
