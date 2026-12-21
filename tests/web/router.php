<?php
/**
 * Router for PHP's built-in server in B5 contract tests.
 * Maps /controlb49/... and /controlb52/... to web/control/... without modifying
 * $_SERVER['REQUEST_URI'], so ems_control_site() detects the site from the URL.
 */
$path = parse_url($_SERVER['REQUEST_URI'] ?? '/', PHP_URL_PATH) ?: '/';
$webRoot = dirname(__DIR__, 2) . '/web';

if (preg_match('#^/control(?:b49|b52)(/.*)?$#', $path, $m)) {
    $sub = $m[1] ?? '/';
    if ($sub === '' || $sub === '/') {
        $sub = '/index.html';
    }
    $target = $webRoot . '/control' . $sub;
    if (is_file($target)) {
        if (str_ends_with($target, '.php')) {
            require $target;
            return true;
        }
        $mime = match (pathinfo($target, PATHINFO_EXTENSION)) {
            'html' => 'text/html; charset=utf-8',
            'css'  => 'text/css; charset=utf-8',
            'js'   => 'application/javascript; charset=utf-8',
            default => 'application/octet-stream',
        };
        header("Content-Type: {$mime}");
        readfile($target);
        return true;
    }
    http_response_code(404);
    echo 'Not found';
    return true;
}

return false;
