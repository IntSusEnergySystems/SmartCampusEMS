<?php
/**
 * Smart Campus V2G — site strategy script API (web editor backend).
 *
 * Lives inside the Basic-Auth protected control directory (see the root
 * .htaccess), so every request is already authenticated. Like api.php it
 * serves EVERY site from one codebase: the site comes from the URL alias
 * (/controlb49/script-api.php, /controlb52/script-api.php), so each site
 * edits its own script (EMS/data/strategy.<site>.py on its own EMS host).
 *
 * WHO OWNS WHAT
 *   The EMS host (the Pi) is the authority: what runs is the file
 *   EMS/data/strategy.<site>.py on that machine. This endpoint is the editing
 *   surface — it stores versions in `ems_scripts` (migration 020) and pushes
 *   them to the EMS through the EXISTING `ems_commands` queue with the
 *   reserved pseudo-device `_ems`. No new transport, no bridge change, no new
 *   MQTT topic: the bridge forwards params verbatim and the Pi answers in the
 *   command's `result` column (docs/ems_strategy.md § transport).
 *
 *   Verbs (all through ems_commands, device `_ems`):
 *     script_put     install a new script — the Pi COMPILES it first and
 *                    refuses it (with the file/line/column) if it is broken
 *     script_get     read back the script actually on the EMS (someone may
 *                    have edited it with nano)
 *     script_reload  re-read the file / clear a suspension
 *     script_status  ask for a fresh status + log lines
 *
 * GET  ?action=state       → editor state: strategy status (from the EMS
 *                             mirror), latest stored version, components
 * GET  ?action=components  → device / control / channel palette
 * GET  ?action=versions    → last stored versions (id, sha, note, date)
 * GET  ?action=version&id= → body of one stored version
 * GET  ?action=command&id= → status + result of one queued command
 * POST ?action=save        → body {body, note?} → store + push to the EMS
 * POST ?action=pull        → ask the EMS for its live script
 * POST ?action=reload      → reload / resume the strategy on the EMS
 * POST ?action=refresh     → ask the EMS for a fresh status
 * POST ?action=import      → body {command_id} → store the script returned by
 *                             a `script_get` as a new version
 *
 * POST requires the X-Requested-With header (same CSRF check as api.php).
 */

const EMS_CONTROL_TZ = 'Europe/Brussels';

// Site resolution (from the /controlb49/ · /controlb52/ URL alias), the device
// registry, ems_enqueue() and the strategy-status readers.
require_once __DIR__ . '/../includes/ems_devices.php';

header('Cache-Control: no-store');

// Mirrors StrategyRuntime.MAX_SCRIPT_BYTES on the EMS side; a strategy is
// meant to be a short, reviewable file.
const EMS_SCRIPT_MAX_BYTES = 200000;

function ems_scripts_available(PDO $pdo): bool
{
    static $ok = null;
    if ($ok === null) {
        $ok = (bool)$pdo->query(
            "SELECT 1 FROM information_schema.tables
              WHERE table_schema = DATABASE() AND table_name = 'ems_scripts'"
        )->fetch();
    }
    return $ok;
}

/**
 * Newest stored version. `$withBody` is false for the periodic status poll:
 * the editor already has the text, and shipping up to 200 kB of script every
 * 10 s to redraw a status chip would be absurd.
 */
function ems_latest_version(PDO $pdo, bool $withBody): ?array
{
    if (!ems_scripts_available($pdo)) {
        return null;
    }
    $columns = $withBody ? 'id, body, sha256, note, command_id, origin, created_at'
                         : 'id, sha256, note, command_id, origin, created_at';
    $stmt = $pdo->prepare(
        "SELECT {$columns} FROM ems_scripts WHERE site = ? ORDER BY id DESC LIMIT 1"
    );
    $stmt->execute([ems_control_site()]);
    $row = $stmt->fetch();
    if (!$row) {
        return null;
    }
    $out = [
        'id' => (int)$row['id'],
        'sha256' => (string)$row['sha256'],
        'note' => $row['note'],
        'command_id' => $row['command_id'] === null ? null : (int)$row['command_id'],
        'origin' => (string)$row['origin'],
        'created_at' => ems_utc_iso($row['created_at']),
    ];
    if ($withBody) {
        $out['body'] = (string)$row['body'];
    }
    return $out;
}

function ems_store_version(PDO $pdo, string $body, ?string $note, ?int $commandId, string $origin): int
{
    $stmt = $pdo->prepare(
        'INSERT INTO ems_scripts (site, body, sha256, note, command_id, origin, created_at)
         VALUES (?, ?, ?, ?, ?, ?, UTC_TIMESTAMP())'
    );
    $stmt->execute([
        ems_control_site(),
        $body,
        hash('sha256', $body),
        $note !== null && $note !== '' ? mb_substr($note, 0, 160) : null,
        $commandId,
        $origin,
    ]);
    return (int)$pdo->lastInsertId();
}

/**
 * Components palette for the editor: every device/control the strategy may
 * drive (from the SAME YAML the EMS reads) plus the telemetry channels each
 * device actually publishes (from `ems_latest`, labelled by `ems_channels`).
 *
 * This is what makes the editor usable without memorising names: each entry
 * carries the exact snippet to insert (`ems.read("sma_b49", "battery_soc")`).
 */
function ems_script_components(): array
{
    $devices = ems_control_devices();
    $out = [];
    $channels = [];
    $labels = [];
    try {
        $pdo = sc_db();
        $stmt = $pdo->prepare(
            'SELECT device, channel FROM ems_latest WHERE site = ? ORDER BY device, channel'
        );
        $stmt->execute([ems_control_site()]);
        foreach ($stmt->fetchAll() as $r) {
            $channels[(string)$r['device']][] = (string)$r['channel'];
        }
        foreach ($pdo->query('SELECT * FROM ems_channels')->fetchAll() as $r) {
            // `sign` exists from migration ems-0100 on.
            $unit = implode(' ; ', array_filter([$r['unit'], $r['sign'] ?? null]));
            $labels[$r['device_dkey'] . '.' . $r['ckey']] = trim(
                (string)($r['label'] ?? '') . ($unit !== '' ? " ($unit)" : '')
            );
        }
    } catch (Throwable $e) {
        // A missing snapshot table only costs the channel list, not the page.
        $channels = [];
    }

    foreach ($channels as $dkey => $list) {
        $spec = $devices[$dkey] ?? null;
        $entry = [
            'device' => $dkey,
            'label' => $spec['label'] ?? $dkey,
            'controls' => [],
            'channels' => [],
        ];
        foreach (($spec['controls'] ?? []) as $c) {
            $cid = (string)$c['id'];
            $entry['controls'][] = [
                'id' => $cid,
                'label' => $c['label'] ?? ($cid !== '' ? $cid : $dkey),
                'pilot' => ems_pilot_mode((string)$dkey, $cid),
                'unit' => $c['power']['unit'] ?? null,
                'min' => $c['power']['min'] ?? null,
                'max' => $c['power']['max'] ?? null,
                'measure' => $c['measure']['channel'] ?? null,
                'soc' => $c['soc']['channel'] ?? null,
                'snippet' => $cid !== ''
                    ? "ems.control(\"{$dkey}\", \"{$cid}\")"
                    : "ems.control(\"{$dkey}\")",
            ];
        }
        foreach ($list as $ch) {
            $entry['channels'][] = [
                'channel' => $ch,
                'label' => $labels["{$dkey}.{$ch}"] ?? '',
                'snippet' => "ems.read(\"{$dkey}\", \"{$ch}\")",
            ];
        }
        $out[] = $entry;
    }

    // Devices that are controllable but have not published yet still belong in
    // the palette — otherwise a freshly added device looks unavailable.
    foreach ($devices as $dkey => $spec) {
        if (isset($channels[$dkey])) {
            continue;
        }
        $controls = [];
        foreach ($spec['controls'] as $c) {
            $cid = (string)$c['id'];
            $controls[] = [
                'id' => $cid,
                'label' => $c['label'] ?? ($cid !== '' ? $cid : $dkey),
                'pilot' => ems_pilot_mode((string)$dkey, $cid),
                'unit' => $c['power']['unit'] ?? null,
                'min' => $c['power']['min'] ?? null,
                'max' => $c['power']['max'] ?? null,
                'measure' => $c['measure']['channel'] ?? null,
                'soc' => $c['soc']['channel'] ?? null,
                'snippet' => $cid !== ''
                    ? "ems.control(\"{$dkey}\", \"{$cid}\")"
                    : "ems.control(\"{$dkey}\")",
            ];
        }
        $out[] = [
            'device' => $dkey,
            'label' => $spec['label'],
            'controls' => $controls,
            'channels' => [],
        ];
    }
    return $out;
}

function action_state(): void
{
    // `?body=1` on the first load only — see ems_latest_version().
    $withBody = (string)($_GET['body'] ?? '') === '1';
    $strategy = ems_strategy_status();
    $version = null;
    $scriptsTable = true;
    try {
        $pdo = sc_db();
        $scriptsTable = ems_scripts_available($pdo);
        $version = ems_latest_version($pdo, $withBody);
    } catch (Throwable $e) {
        $scriptsTable = false;
    }
    sc_json(ems_site_meta() + [
        'ok' => true,
        'available' => $strategy['block'] !== null,
        'reason' => $strategy['reason'],
        'strategy' => $strategy['block'],
        'ts' => $strategy['ts'],
        'versions_available' => $scriptsTable,
        'version' => $version,
        'components' => ems_script_components(),
        'max_bytes' => EMS_SCRIPT_MAX_BYTES,
    ]);
}

function action_components(): void
{
    sc_json(['ok' => true, 'components' => ems_script_components()]);
}

function action_versions(): void
{
    $pdo = sc_db();
    if (!ems_scripts_available($pdo)) {
        sc_json(['ok' => true, 'available' => false,
                 'reason' => 'table ems_scripts absente (migration 020)', 'versions' => []]);
    }
    $stmt = $pdo->prepare(
        'SELECT s.id, s.sha256, s.note, s.origin, s.created_at, s.command_id,
                c.status AS cmd_status, c.result AS cmd_result
           FROM ems_scripts s
           LEFT JOIN ems_commands c ON c.id = s.command_id
          WHERE s.site = ? ORDER BY s.id DESC LIMIT 20'
    );
    $stmt->execute([ems_control_site()]);
    $out = [];
    foreach ($stmt->fetchAll() as $r) {
        $out[] = [
            'id' => (int)$r['id'],
            'sha256' => (string)$r['sha256'],
            'note' => $r['note'],
            'origin' => (string)$r['origin'],
            'created_at' => ems_utc_iso($r['created_at']),
            'status' => $r['cmd_status'],
            'result' => $r['cmd_result'],
        ];
    }
    sc_json(['ok' => true, 'available' => true, 'versions' => $out]);
}

function action_version(): void
{
    $pdo = sc_db();
    if (!ems_scripts_available($pdo)) {
        ems_fail('table ems_scripts absente (migration 020)', 503);
    }
    $id = (int)($_GET['id'] ?? 0);
    $stmt = $pdo->prepare('SELECT id, body, sha256, created_at FROM ems_scripts WHERE id = ? AND site = ?');
    $stmt->execute([$id, ems_control_site()]);
    $row = $stmt->fetch();
    if (!$row) {
        ems_fail('version inconnue', 404);
    }
    sc_json([
        'ok' => true,
        'id' => (int)$row['id'],
        'body' => (string)$row['body'],
        'sha256' => (string)$row['sha256'],
        'created_at' => ems_utc_iso($row['created_at']),
    ]);
}

/** Poll one queued command — how the editor gets the EMS's verdict. */
function action_command(): void
{
    $id = (int)($_GET['id'] ?? 0);
    if ($id <= 0) {
        ems_fail('id required');
    }
    $stmt = sc_db()->prepare(
        'SELECT id, device, command, status, result, created_at, sent_at, done_at
           FROM ems_commands WHERE id = ? AND site = ?'
    );
    $stmt->execute([$id, ems_control_site()]);
    $row = $stmt->fetch();
    if (!$row) {
        ems_fail('commande inconnue', 404);
    }
    sc_json([
        'ok' => true,
        'id' => (int)$row['id'],
        'command' => (string)$row['command'],
        'status' => (string)$row['status'],
        'result' => $row['result'],
        'created_at' => ems_utc_iso($row['created_at']),
        'sent_at' => ems_utc_iso($row['sent_at']),
        'done_at' => ems_utc_iso($row['done_at']),
    ]);
}

function action_save(array $body): void
{
    $text = (string)($body['body'] ?? '');
    if (trim($text) === '') {
        ems_fail('le script est vide');
    }
    if (strlen($text) > EMS_SCRIPT_MAX_BYTES) {
        ems_fail('script trop volumineux (> ' . EMS_SCRIPT_MAX_BYTES . ' octets)');
    }
    if (!ems_strategy_status()['block']) {
        ems_fail('la stratégie du site est désactivée sur l\'EMS (strategy.enabled)', 409);
    }
    // Push first, then record the version pointing at that command: the
    // editor polls the command to display the EMS's compile verdict.
    $commandId = ems_enqueue(EMS_PSEUDO_DEVICE, 'script_put', [
        'body' => $text,
        'sha256' => hash('sha256', $text),
    ]);
    $versionId = null;
    try {
        $pdo = sc_db();
        if (ems_scripts_available($pdo)) {
            $versionId = ems_store_version(
                $pdo, $text, (string)($body['note'] ?? ''), $commandId, 'web'
            );
        }
    } catch (Throwable $e) {
        // History is a convenience; never block a save on it.
        $versionId = null;
    }
    sc_json(['ok' => true, 'command_id' => $commandId, 'version_id' => $versionId]);
}

function action_verb(string $verb): void
{
    if (!ems_strategy_status()['block']) {
        ems_fail('la stratégie du site est désactivée sur l\'EMS (strategy.enabled)', 409);
    }
    sc_json(['ok' => true, 'command_id' => ems_enqueue(EMS_PSEUDO_DEVICE, $verb, [])]);
}

/** Store the script a `script_get` brought back as a new version. */
function action_import(array $body): void
{
    $id = (int)($body['command_id'] ?? 0);
    $pdo = sc_db();
    $stmt = $pdo->prepare(
        'SELECT status, result FROM ems_commands
          WHERE id = ? AND site = ? AND command = "script_get"'
    );
    $stmt->execute([$id, ems_control_site()]);
    $row = $stmt->fetch();
    if (!$row || $row['status'] !== 'done') {
        ems_fail('la lecture du script sur l\'EMS n\'a pas abouti', 409);
    }
    $payload = json_decode((string)$row['result'], true);
    if (!is_array($payload) || !isset($payload['body'])) {
        ems_fail('réponse inattendue de l\'EMS');
    }
    $versionId = ems_scripts_available($pdo)
        ? ems_store_version($pdo, (string)$payload['body'], 'importé depuis l\'EMS', null, 'ems')
        : null;
    sc_json(['ok' => true, 'version_id' => $versionId, 'body' => (string)$payload['body']]);
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$action = $_GET['action'] ?? '';

if ($method === 'GET') {
    if ($action === 'state') {
        action_state();
    } elseif ($action === 'components') {
        action_components();
    } elseif ($action === 'versions') {
        action_versions();
    } elseif ($action === 'version') {
        action_version();
    } elseif ($action === 'command') {
        action_command();
    } else {
        ems_fail('unknown action', 404);
    }
} elseif ($method === 'POST') {
    if (($_SERVER['HTTP_X_REQUESTED_WITH'] ?? '') !== 'XMLHttpRequest') {
        ems_fail('missing X-Requested-With header', 403);
    }
    $body = json_decode(file_get_contents('php://input') ?: '[]', true);
    if (!is_array($body)) {
        ems_fail('invalid JSON body');
    }
    if ($action === 'save') {
        action_save($body);
    } elseif ($action === 'pull') {
        action_verb('script_get');
    } elseif ($action === 'reload') {
        action_verb('script_reload');
    } elseif ($action === 'refresh') {
        action_verb('script_status');
    } elseif ($action === 'import') {
        action_import($body);
    } else {
        ems_fail('unknown action', 404);
    }
} else {
    ems_fail('method not allowed', 405);
}
