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
 *   - ems_fail() / ems_utc_iso()          response + timestamp helpers
 *   - ems_control_devices()               the controllable devices of the
 *        site, built from the SAME YAML the matching Pi collector reads, so
 *        the web UI can never offer a control the hardware does not have
 *   - ems_enqueue()                       the single write path to the EMS
 *   - ems_strategy_status() / ems_pilot_mode()
 *        the site strategy's state, read from the EMS setpoint mirror
 *
 * Which site a request serves and what its pages show: ems_web.php.
 * The including page must define EMS_CONTROL_TZ.
 */

require_once __DIR__ . '/db.php';
require_once __DIR__ . '/ems_web.php';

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

/** A mode word of the YAML, which reads a bare `on` or `off` as a boolean. */
function ems_mode_word($mode): string
{
    return is_bool($mode) ? ($mode ? 'on' : 'off') : strtolower(trim((string)$mode));
}

/**
 * One control item (v2 `items[]` entry or the v1 flat block) → normalised
 * spec: {id, label, power, measure, soc, actions}. `id` is "" for the v1
 * single-control form. Mirrored by ems-control.js.
 *
 * `power` is the slider. A control of another kind (`kind:`) also has:
 *   kind      "temperature": its slider is in °C, with decimals, mode "temperature"
 *             "switch" | "mode": no slider, but
 *   choices   [{mode, label}], off before on for a switch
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
    $kind = (string)($item['kind'] ?? 'power');
    if ($kind !== 'power') {
        $spec['kind'] = $kind;
    }
    $temperature = $item['temperature'] ?? null;
    if ($kind === 'temperature' && is_array($temperature) && isset($temperature['min'], $temperature['max'])) {
        $step = (float)($temperature['step'] ?? 0.5);
        $spec['power'] = [
            'min' => (float)$temperature['min'],
            'max' => (float)$temperature['max'],
            'step' => $step > 0 ? $step : 0.5,
            'unit' => '°C',
            'charge_mode' => 'temperature',
            'discharge_mode' => null,
            'zero' => 'release',
        ];
    } elseif ($kind === 'switch') {
        $spec['choices'] = [['mode' => 'off', 'label' => 'Arrêt'], ['mode' => 'on', 'label' => 'Marche']];
    } elseif ($kind === 'mode') {
        $spec['choices'] = [];
        foreach ((array)($item['modes'] ?? []) as $m) {
            if (is_array($m) && isset($m['mode'])) {
                $word = ems_mode_word($m['mode']);
                $spec['choices'][] = ['mode' => $word, 'label' => (string)($m['label'] ?? $word)];
            }
        }
    }
    $power = $kind === 'power' ? ($item['power'] ?? null) : null;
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
