# Hosting the EMS Web Pages

The PHP and JavaScript files under `web/` are generic. A host site supplies
database credentials, the path to its site device registries, optional hooks,
and its outer page chrome.

## Host adapter (`ems_host.php`)

`web/includes/host.php` loads the host adapter from:

1. `$_SERVER['EMS_HOST_CONFIG']` or environment variable `EMS_HOST_CONFIG`, if set;
2. otherwise `<site>/EMS/ems_host.php` (`dirname(__DIR__, 3) . '/ems_host.php'`
   relative to `web/includes/host.php`).

The file must return an associative array:

```php
return [
    'site_config_dir' => '/path/to/site/config',   // holds devices.<site>.yaml and web.<site>.yaml (docs/web_config.md)
    'db' => [
        'host'    => '127.0.0.1',
        'name'    => 'smartcampus',
        'user'    => '...',
        'pass'    => '...',
        'charset' => 'utf8mb4',
    ],
    'realtime' => false,
    'hooks' => [
        // Optional callables; absent hooks return null.
        // 'price_cost_config'    => fn(): array => ...,
        // 'price_buy_ct'         => fn(float $eurMwh, array $cost): float => ...,
        // 'price_dayahead_slots' => fn(array $cost, int $now): ?array => ...,
        // 'overview_extra'       => fn(string $site, PDO $pdo, int $now): array => ...,
        // 'monitoring_action'    => function (string $action, PDO $pdo, string $site) { ... },
    ],
];
```

`web/includes/db.php` calls `ems_host()` **before** declaring `sc_config()`,
`sc_realtime()`, `sc_db()`, and `sc_json()` inside `function_exists()` guards.
A host that already defines unguarded `sc_*` helpers (such as Smart Campus)
must load them inside its adapter file; a standalone host uses the guarded
implementations from `web/includes/db.php`.

See `examples/host/ems_host.minimal.php` and
`examples/host/ems_host.smartcampus.php`.

## Host page contract

A host site that serves the EMS web pages must:

1. Serve `/assets/css/style.css` and `/assets/js/site.js` (its look, header,
   and footer; empty files are allowed), and its mark, `/assets/img/site_mark.svg`
   (tab icon and link home of the overview). The pages name no project: `site.js` may
   complete their titles and texts, it runs before their own scripts.
2. Expose the EMS files at the URLs below (for example
   via symlinks into the `SmartCampusEMS` submodule):
   - `/control/` (and per-site aliases such as `/controlb49/`, `/controlb52/`)
   - `/monitoring/`
   - `/api/monitoring.php`
   - `/assets/js/{ems-control,ems-overview,ems-script,monitoring,chart-theme}.js`
   - `/assets/css/{ems-control,ems-overview,ems-script}.css`
3. Protect `/control*` with its authentication layer (for example HTTP Basic
   Auth in the host's root `.htaccess` — never inside the submodule).
4. Keep `EMS/core/` and `includes/` unreachable over HTTP.
