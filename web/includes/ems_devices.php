<?php
/**
 * Smart Campus V2G — shared helpers for the EMS control pages.
 *
 * Lives in includes/ (404'd by the root .htaccess) so every page under
 * /control<site>/ can use it without including another page's request
 * dispatcher: api.php (setpoints, schedule, history, pilot) and
 * script-api.php (site strategy editor).
 *
 * Contents:
 *   - EMS_SITES / ems_control_site() / ems_site_meta()
 *        which site this request serves, derived from the URL alias
 *   - ems_fail() / ems_utc_iso()          response + timestamp helpers
 *   - a minimal YAML-subset parser (no PHP extension needed on the shared
 *     host) for the EMS device registry
 *   - ems_control_devices()               the controllable devices of the
 *        site, built from the SAME YAML the matching Pi collector reads, so
 *        the web UI can never offer a control the hardware does not have
 *   - ems_enqueue()                       the single write path to the EMS
 *   - ems_strategy_status() / ems_pilot_mode()
 *        the site strategy's state, read from the EMS setpoint mirror
 *
 * The including page must define EMS_CONTROL_TZ.
 */

require_once __DIR__ . '/db.php';

/** Per-site chrome served to the UI (?action=devices). */
const EMS_SITES = [
    'b49' => [
        'label' => 'B49',
        'title' => 'Contrôle EMS — B49',
        'warning' => 'désactivez le contrôle Eniris de l’appareil visé (et la charge manuelle sid-os pour l’Ambibox) avant d’appliquer une consigne, sinon elle est écrasée en quelques secondes.',
    ],
    'b52' => [
        'label' => 'B52',
        'title' => 'Contrôle EMS — B52',
        'warning' => 'Eniris (SmartgridOne) pilote la batterie Sigenstack et les onduleurs PV — désactivez son contrôle sur l’appareil visé avant d’appliquer une consigne. Les bornes DC Sigen ne sont pas pilotées par Eniris.',
    ],
];

/** EMS site served by this request, derived from the URL alias
 *  (/controlb49/ or /controlb52/ — symlinks to this directory; the legacy
 *  /control/ path is 308-redirected to /controlb49/ before PHP runs). */
function ems_control_site(): string
{
    static $site = null;
    if ($site !== null) {
        return $site;
    }
    $path = parse_url($_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH) ?: '';
    foreach (array_keys(EMS_SITES) as $s) {
        if (strpos($path, "/control{$s}") === 0) {
            return $site = $s;
        }
    }
    return $site = 'b49'; // direct /control/… access (pre-redirect edge case)
}

function ems_site_meta(): array
{
    $site = ems_control_site();
    $meta = EMS_SITES[$site];
    $meta['site'] = $site;
    return $meta;
}

function ems_fail(string $msg, int $status = 400): void
{
    sc_json(['ok' => false, 'error' => $msg], $status);
}

/** UTC DATETIME from MySQL → ISO-8601 with Z (ems_* tables store naive UTC). */
function ems_utc_iso(?string $ts): ?string
{
    if ($ts === null || $ts === '') {
        return null;
    }
    return (new DateTime($ts, new DateTimeZone('UTC')))->format('Y-m-d\TH:i:s\Z');
}

/* ---------------------------------------------------------------
   Minimal YAML-subset parser (mappings, flat lists, scalars) —
   enough for the devices.*.yaml `control:` blocks. The file format
   is ours (see the header comment of devices.b49.yaml); anything
   unexpected is skipped rather than fatal.
   --------------------------------------------------------------- */

function ems_yaml_scalar(string $v)
{
    $v = trim($v);
    // Trailing inline comment ("value  # note") — but never inside a quoted
    // string, so only strip when the value does not start with a quote.
    if ($v !== '' && $v[0] !== '"' && $v[0] !== "'"
        && preg_match('/^(.*?)\s+#/', $v, $m)) {
        $v = trim($m[1]);
    }
    if ($v !== '' && $v[0] === '[' && substr($v, -1) === ']') {
        // Flow list: [a, b, c] → list of scalars (no nesting needed here).
        $inner = trim(substr($v, 1, -1));
        return $inner === ''
            ? []
            : array_map('ems_yaml_scalar', array_map('trim', explode(',', $inner)));
    }
    if ($v !== '' && $v[0] === '{' && substr($v, -1) === '}') {
        // Flow map: { key: value, key2: value2 } → flat scalar mapping.
        $out = [];
        $inner = trim(substr($v, 1, -1));
        if ($inner !== '') {
            foreach (explode(',', $inner) as $pair) {
                if (preg_match('/^([A-Za-z0-9_.-]+)\s*:\s*(.*)$/', trim($pair), $pm)) {
                    $out[$pm[1]] = ems_yaml_scalar($pm[2]);
                }
            }
        }
        return $out;
    }
    if ($v !== '' && ($v[0] === '"' || $v[0] === "'") && substr($v, -1) === $v[0]) {
        return substr($v, 1, -1);
    }
    if (preg_match('/^-?\d+$/', $v)) {
        return (int)$v;
    }
    if (preg_match('/^-?\d+\.\d+$/', $v)) {
        return (float)$v;
    }
    $lower = strtolower($v);
    if ($lower === 'true') return true;
    if ($lower === 'false') return false;
    if ($lower === 'null' || $v === '') return null;
    return $v;
}

/**
 * @return array<string,mixed> nested mapping
 */
function ems_yaml_parse(string $text): array
{
    // Tokenise: one entry per significant line. List items ("- key: value")
    // get their content re-anchored 2 columns right ("- " width) so item
    // content and continuation keys share one effective indent; the `item`
    // flag marks the first line of a list entry.
    $toks = [];
    foreach (preg_split('/\r\n|\r|\n/', $text) as $line) {
        if (trim($line) === '' || preg_match('/^\s*#/', $line)) {
            continue;
        }
        $indent = strlen($line) - strlen(ltrim($line, ' '));
        $body = ltrim($line);
        if (preg_match('/^-\s+(.*)$/', $body, $m)) {
            $toks[] = ['i' => $indent + 2, 'body' => $m[1], 'item' => true];
        } else {
            $toks[] = ['i' => $indent, 'body' => $body, 'item' => false];
        }
    }

    $pos = 0;
    $n = count($toks);

    // Split "key: rest" — returns [key, rest] or null when not a key line.
    $keyLine = function (string $body): ?array {
        return preg_match('/^([A-Za-z0-9_.-]+):(.*)$/', $body, $m)
            ? [$m[1], trim($m[2])]
            : null;
    };

    $parseMap = function (int $indent) use (&$parseMap, &$parseSeq, $keyLine, &$toks, &$pos, $n): array {
        $map = [];
        while ($pos < $n) {
            $t = $toks[$pos];
            if ($t['i'] < $indent || $t['item']) {
                break; // dedent or list boundary → caller decides
            }
            $kl = $keyLine($t['body']);
            if ($kl === null) {
                $pos++;
                continue; // stray line — skip
            }
            [$key, $rest] = $kl;
            $pos++;
            if ($rest !== '') {
                $map[$key] = ems_yaml_scalar($rest);
                continue;
            }
            if ($pos < $n && $toks[$pos]['i'] > $indent) {
                $next = $toks[$pos];
                $map[$key] = $next['item']
                    ? $parseSeq($next['i'])
                    : $parseMap($next['i']);
            } else {
                $map[$key] = null;
            }
        }
        return $map;
    };

    $parseSeq = function (int $indent) use (&$parseMap, &$parseSeq, $keyLine, &$toks, &$pos, $n): array {
        $seq = [];
        while ($pos < $n) {
            $t = $toks[$pos];
            if ($t['i'] < $indent || !$t['item']) {
                break;
            }
            if ($t['i'] > $indent) {
                $pos++;
                continue; // stray deeper line — skip
            }
            $kl = $keyLine($t['body']);
            $pos++;
            if ($kl === null) {
                $seq[] = ems_yaml_scalar($t['body']); // plain scalar item
                continue;
            }
            [$key, $rest] = $kl;
            $item = [];
            if ($rest !== '') {
                $item[$key] = ems_yaml_scalar($rest);
            } elseif ($pos < $n && $toks[$pos]['i'] > $indent) {
                $next = $toks[$pos];
                $item[$key] = $next['item']
                    ? $parseSeq($next['i'])
                    : $parseMap($next['i']);
            } else {
                $item[$key] = null;
            }
            // Continuation keys of the same list entry sit at its effective
            // indent and are plain map lines.
            $item = array_merge($item, $parseMap($indent));
            $seq[] = $item;
        }
        return $seq;
    };

    return $n ? $parseMap($toks[0]['i']) : [];
}

/**
 * One control item (v2 `items[]` entry or the v1 flat block) → normalised
 * spec: {id, label, power, measure, soc, actions}. `id` is "" for the v1
 * single-control form. Mirrored by ems-control.js.
 */
function ems_parse_control_item(array $item, string $id): array
{
    $spec = [
        'id' => $id,
        'label' => isset($item['label']) ? (string)$item['label'] : null,
        'power' => null,
        'measure' => null,
        'soc' => null,
        'actions' => [],
    ];
    $power = $item['power'] ?? null;
    if (is_array($power) && isset($power['min'], $power['max'], $power['charge_mode'])) {
        $spec['power'] = [
            'min' => (int)$power['min'],
            'max' => (int)$power['max'],
            'step' => max(1, (int)($power['step'] ?? 100)),
            'unit' => (string)($power['unit'] ?? 'W'),
            'charge_mode' => (string)$power['charge_mode'],
            'discharge_mode' => isset($power['discharge_mode'])
                ? (string)$power['discharge_mode'] : null,
            // What 0 means on a bidirectional slider: 'release' (mode none,
            // the default) or 'hold' (a real 0 W setpoint — Sigen DC chargers).
            'zero' => strtolower((string)($power['zero'] ?? '')) === 'hold' ? 'hold' : 'release',
        ];
    }
    $measure = $item['measure'] ?? null;
    if (is_array($measure) && !empty($measure['channel'])) {
        $scale = isset($measure['scale']) && is_numeric($measure['scale'])
            ? (float)$measure['scale'] : 1.0;
        $spec['measure'] = [
            'channel' => (string)$measure['channel'],
            'unit' => isset($measure['unit']) ? (string)$measure['unit'] : null,
            'scale' => $scale !== 0.0 ? $scale : 1.0,
        ];
    }
    $soc = $item['soc'] ?? null;
    if (is_array($soc) && isset($soc['channel'], $soc['min'], $soc['max'])) {
        $spec['soc'] = [
            'channel' => (string)$soc['channel'],
            'min' => (int)$soc['min'],
            'max' => (int)$soc['max'],
            'step' => max(1, (int)($soc['step'] ?? 5)),
        ];
    }
    foreach ((array)($item['actions'] ?? []) as $a) {
        if (is_array($a) && !empty($a['mode'])) {
            $spec['actions'][] = [
                'mode' => (string)$a['mode'],
                'label' => (string)($a['label'] ?? $a['mode']),
            ];
        }
    }
    return $spec;
}

/**
 * Controllable devices from EMS/config/devices.<site>.yaml — the same file
 * the Pi collector reads. Shape (mirrored by ems-control.js):
 *   dkey => {label, exclusive: bool,
 *            controls: [{id, label, power: {min,max,step,unit,charge_mode,
 *                        discharge_mode,zero}|null, measure: {channel,unit,scale}|null,
 *                        soc: {channel,min,max,step}|null, actions: [{mode,label}]}],
 *            actions: [{mode,label}]}
 * A device bundling several controllable subsystems (SMA battery + PV limit,
 * Sigen ESS + DC charger) lists one `controls[]` entry per subsystem — the UI
 * shows a second selector row under the device tab. v1 devices (single
 * control, keys directly under `control:`) are normalised to one anonymous
 * control (id "").
 * `measure` is the telemetry channel shown as the *measured* power (where the
 * "Maintenant" slider parks when no override is active); `scale` flips drivers
 * whose native sign is opposite to the slider convention (+ = charge).
 * `soc` min/max bound the SoC window fields flanking every slider.
 * `exclusive` (devices whose controls share one hardware register — SMA)
 * means only one control may be active at a time; the EMS releases siblings
 * automatically and the UI shows them as released.
 */
function ems_control_devices(): array
{
    static $cache = null;
    if ($cache !== null) {
        return $cache;
    }
    $path = ems_host()['site_config_dir'] . '/devices.' . ems_control_site() . '.yaml';
    if (!is_file($path) || !is_readable($path)) {
        ems_fail("device registry not readable: {$path}", 500);
    }
    $data = ems_yaml_parse((string)file_get_contents($path));
    $out = [];
    foreach (($data['devices'] ?? []) as $d) {
        if (!is_array($d) || empty($d['dkey'])) {
            continue;
        }
        $ctrl = $d['control'] ?? null;
        if (!is_array($ctrl) || !$ctrl) {
            continue; // read-only device (e.g. the EEM meter)
        }
        $grp = $d['group'] ?? null;
        $spec = [
            'label' => (string)($d['label'] ?? $d['dkey']),
            'exclusive' => !empty($ctrl['exclusive']),
            // Optional UI grouping: devices sharing a group id collapse into
            // ONE level-1 tab; the members appear as level-2 pills.
            'group' => (is_array($grp) && !empty($grp['id']))
                ? ['id' => (string)$grp['id'], 'label' => (string)($grp['label'] ?? $grp['id'])]
                : null,
            'controls' => [],
            'actions' => [],
        ];
        $items = $ctrl['items'] ?? null;
        if (is_array($items) && $items) {
            // v2: one entry per controllable subsystem
            foreach ($items as $item) {
                if (is_array($item)) {
                    $spec['controls'][] = ems_parse_control_item($item, (string)($item['id'] ?? ''));
                }
            }
        } else {
            // v1: single anonymous control
            $spec['controls'][] = ems_parse_control_item($ctrl, '');
        }
        // Device-level (v1-position) actions — shown in the side card
        foreach ((array)($ctrl['actions'] ?? []) as $a) {
            if (is_array($a) && !empty($a['mode'])) {
                $spec['actions'][] = [
                    'mode' => (string)$a['mode'],
                    'label' => (string)($a['label'] ?? $a['mode']),
                ];
            }
        }
        if (!$spec['controls'] && !$spec['actions']) {
            continue;
        }
        $out[(string)$d['dkey']] = $spec;
    }
    if (!$out) {
        ems_fail('no controllable devices found in ' . basename($path), 500);
    }
    return $cache = $out;
}

/**
 * Insert one row into the `ems_commands` queue and return its id.
 *
 * The single write path to the EMS: the bridge polls this table, publishes on
 * MQTT, the Pi acts and writes back status/result. Every control surface — the
 * setpoint timeline, the pilot switch and the strategy-script editor — goes
 * through here, so they all share one audit trail and one feedback mechanism.
 *
 * `$device` is a dkey, or the reserved pseudo-device `_ems` for site-level
 * (non-device) commands such as the strategy script verbs.
 */
function ems_enqueue(string $device, string $command, array $params, ?string $executeAtUtc = null): int
{
    return ems_enqueue_site(ems_control_site(), $device, $command, $params, $executeAtUtc);
}

/** ems_enqueue() for a caller that has no URL to derive the site from (CLI). */
function ems_enqueue_site(string $site, string $device, string $command, array $params, ?string $executeAtUtc = null): int
{
    $pdo = sc_db();
    $stmt = $pdo->prepare(
        'INSERT INTO ems_commands (site, device, command, params, execute_at, status, created_at)
         VALUES (?, ?, ?, ?, ?, "pending", UTC_TIMESTAMP())'
    );
    // {} (object) even when empty — the bridge skips rows whose params is a
    // JSON array/string (EMS/server/bridge.py _dispatch_pending).
    $stmt->execute([
        $site,
        $device,
        $command,
        json_encode(empty($params) ? new stdClass() : $params),
        $executeAtUtc,
    ]);
    return (int)$pdo->lastInsertId();
}

/** Reserved `device` value for site-level commands (strategy script verbs). */
const EMS_PSEUDO_DEVICE = '_ems';

/**
 * Strategy block published by the EMS inside the setpoint mirror.
 *
 * The Pi nests its site-strategy status under the reserved `_strategy` key of
 * `smartcampus/<site>/setpoint`, which the bridge already mirrors verbatim
 * into `ems_setpoint.setpoints` (a JSON column). That is why the whole
 * strategy feature needs **no new MQTT topic, no bridge change and no
 * migration** for its status path — see docs/ems_strategy.md § transport.
 *
 * @return array{block: ?array, ts: ?string, reason: string}
 */
function ems_strategy_status(): array
{
    static $cache = null;
    if ($cache !== null) {
        return $cache;
    }
    $out = ['block' => null, 'ts' => null, 'reason' => ''];
    try {
        $pdo = sc_db();
        $exists = $pdo->query(
            "SELECT 1 FROM information_schema.tables
              WHERE table_schema = DATABASE() AND table_name = 'ems_setpoint'"
        )->fetch();
        if (!$exists) {
            $out['reason'] = 'ems_setpoint table missing (migration 016)';
            return $cache = $out;
        }
        $stmt = $pdo->prepare('SELECT setpoints, updated_at FROM ems_setpoint WHERE site = ?');
        $stmt->execute([ems_control_site()]);
        $row = $stmt->fetch();
        if (!$row) {
            $out['reason'] = 'aucun état publié par l\'EMS';
            return $cache = $out;
        }
        $setpoints = json_decode((string)$row['setpoints'], true);
        $out['ts'] = ems_utc_iso($row['updated_at']);
        if (is_array($setpoints) && isset($setpoints['_strategy']) && is_array($setpoints['_strategy'])) {
            $out['block'] = $setpoints['_strategy'];
        } else {
            $out['reason'] = 'stratégie désactivée sur l\'EMS (strategy.enabled)';
        }
    } catch (Throwable $e) {
        $out['reason'] = 'lecture impossible: ' . $e->getMessage();
    }
    return $cache = $out;
}

/** Pilot mode of one control from the mirror: "manual" | "auto". */
function ems_pilot_mode(string $device, string $control): string
{
    $block = ems_strategy_status()['block'];
    $map = is_array($block) && isset($block['pilot']) && is_array($block['pilot'])
        ? $block['pilot'] : [];
    $key = $control === '' ? $device : "{$device}/{$control}";
    $mode = $map[$key] ?? ($map[$device] ?? 'manual');
    return $mode === 'auto' ? 'auto' : 'manual';
}
