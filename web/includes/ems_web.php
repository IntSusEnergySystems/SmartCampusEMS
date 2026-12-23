<?php
/**
 * What the web pages of a site show: the `web:` section of its configuration,
 * file web.<site>.yaml in the host's `site_config_dir` (docs/web_config.md).
 * No page or script of the core names a site or a device.
 *
 *   ems_sites()              the sites of this host, in menu order
 *   ems_control_site()       the one a /control<site>/ request is for
 *   ems_web($site)           its `web:` section
 *   ems_overview_layout()    what ems-overview.js draws
 *   ems_monitoring_layout()  the dashboards of monitoring.js
 */

require_once __DIR__ . '/db.php';
require_once __DIR__ . '/ems_yaml.php';

/** @return list<string> */
function ems_sites(): array
{
    static $sites = null;
    if ($sites !== null) return $sites;
    $dir = ems_host()['site_config_dir'];
    // A host without any web.<site>.yaml still gets its control pages.
    foreach (['web', 'devices'] as $kind) {
        $sites = [];
        foreach (glob("{$dir}/{$kind}.*.yaml") ?: [] as $file) {
            if (preg_match('/\.([a-z0-9_]+)\.yaml$/', substr(basename($file), strlen($kind)), $m)
                && basename($file) === "{$kind}.{$m[1]}.yaml") $sites[] = $m[1];
        }
        if ($sites) break;
    }
    $order = array_map(static fn($s) => (int)(ems_web($s)['order'] ?? 99), array_combine($sites, $sites));
    usort($sites, static fn($a, $b) => [$order[$a], $a] <=> [$order[$b], $b]);
    return $sites;
}

function ems_web(string $site): array
{
    static $cache = [];
    if (isset($cache[$site])) return $cache[$site];
    $file = ems_host()['site_config_dir'] . "/web.{$site}.yaml";
    $web = is_file($file) ? (ems_yaml_parse((string)file_get_contents($file))['web'] ?? []) : [];
    return $cache[$site] = is_array($web) ? $web : [];
}

/** The site of this request, from its URL (/control<site>/…, symlinks to the
 *  same directory). /control/ itself is the site marked `default: true`. */
function ems_control_site(): string
{
    static $site = null;
    if ($site !== null) return $site;
    $path = parse_url($_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH) ?: '';
    $sites = ems_sites();
    usort($sites, static fn($a, $b) => strlen($b) <=> strlen($a));     // the longest name that fits
    foreach ($sites as $s) {
        if (strpos($path, "/control{$s}") === 0) return $site = $s;
    }
    foreach (ems_sites() as $s) {
        if (!empty(ems_web($s)['default'])) return $site = $s;
    }
    return $site = ems_sites()[0] ?? '';
}

/** Name, page title and warning of the control pages. */
function ems_site_meta(): array
{
    $site = ems_control_site();
    $web = ems_web($site);
    $label = (string)($web['label'] ?? strtoupper($site));
    return [
        'label'   => $label,
        'title'   => (string)($web['title'] ?? "Contrôle EMS — {$label}"),
        'warning' => (string)($web['warning'] ?? ''),
        'site'    => $site,
    ];
}

/** "device/channel" → [device, channel]. */
function ems_channel_ref(string $ref): array
{
    return explode('/', $ref, 2) + [1 => ''];
}

/* ---------------- overview ---------------- */

/** What a node of the drawing is for the site (src/smartcampus_ems/roles.py). */
const EMS_NODE_ROLES = ['pv' => 'pv', 'grid' => 'grid', 'battery' => 'battery', 'house' => 'house',
                        'car' => 'ev', 'chargers' => 'ev'];

/** The devices of the site by role, as its collector published them (ROADMAP R3c). */
function ems_site_roles(PDO $pdo, string $site): array
{
    $stmt = $pdo->prepare('SELECT dkey, roles FROM ems_devices WHERE site = ? AND active = 1 AND roles IS NOT NULL ORDER BY dkey');
    $stmt->execute([$site]);
    $out = [];
    foreach ($stmt->fetchAll() as $r) {
        foreach (json_decode((string)$r['roles'], true) ?: [] as $held) {
            $out[$held['role']][] = ((int)$held['sign'] < 0 ? '-' : '') . "{$r['dkey']}/{$held['channel']}";
        }
    }
    return $out;
}

/**
 * The power of each node that has no `power:` of its own, from the roles. A
 * site without a device for its house gets what is left of the balance.
 * Chargers may be switched off one by one: their sum ignores those that are
 * silent. A missing grid, PV or battery reading must show as missing.
 */
function ems_powers_from_roles(array $nodes, array $roles): array
{
    foreach ($nodes as &$n) {
        if (isset($n['power'])) continue;
        $held = $roles[EMS_NODE_ROLES[$n['kind']] ?? ''] ?? [];
        if ($held) {
            $n['power'] = in_array($n['kind'], ['car', 'chargers'], true)
                ? 'sum(' . implode(', ', $held) . ')' : implode(' + ', $held);
        } elseif ($n['kind'] === 'house') {
            $terms = [];
            foreach ($nodes as $o) {
                if ($o['kind'] === 'house') continue;
                $terms[] = (in_array($o['kind'], ['pv', 'grid'], true) ? '+ ' : '- ')
                    . (in_array($o['kind'], ['car', 'chargers'], true) ? "({$o['id']} ?? 0)" : $o['id']);
            }
            $n['power'] = 'max(0, 0 ' . implode(' ', $terms) . ')';
        }
    }
    return $nodes;
}

/** @return ?array null when the site describes no overview page */
function ems_overview_layout(string $site): ?array
{
    $ov = ems_web($site)['overview'] ?? null;
    if (!is_array($ov)) return null;
    foreach ($ov['nodes'] as $n) {
        if (!isset($n['power'])) {
            $ov['nodes'] = ems_powers_from_roles($ov['nodes'], ems_site_roles(sc_db(), $site));
            break;
        }
    }
    return $ov;
}

/** The controls the page can set: [device, control id]. */
function ems_overview_controls(array $ov): array
{
    $out = [];
    foreach ($ov['controls'] ?? [] as $c) {
        if (!empty($c['device'])) $out[] = [(string)$c['device'], (string)($c['control'] ?? '')];
    }
    return $out;
}

/** The channels of the plot: since midnight, or in « Mode rapide ». */
function ems_overview_channels(array $ov, bool $fast): array
{
    $refs = $ov['plot']['channels'] ?? [];
    return array_map('ems_channel_ref', $fast ? ($ov['fast']['channels'] ?? $refs) : $refs);
}

/* ---------------- monitoring ---------------- */

/** `devices:` or `rows:` may name an entry of `lists:` instead of repeating it. */
function ems_monitoring_layout(string $site): array
{
    $m = ems_web($site)['monitoring'] ?? [];
    $pages = [];
    foreach ($m['pages'] ?? [] as $p) {
        foreach ($p['widgets'] ?? [] as $i => $w) {
            foreach (['devices', 'rows'] as $k) {
                if (is_string($w[$k] ?? null)) $p['widgets'][$i][$k] = $m['lists'][$w[$k]] ?? [];
            }
        }
        $pages[] = $p + ['site' => $site, 'enabled' => true];
    }
    return ['site' => $site, 'label' => (string)($m['label'] ?? ems_web($site)['label'] ?? strtoupper($site)),
            'pages' => $pages];
}
