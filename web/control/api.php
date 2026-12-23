<?php
/**
 * Smart Campus V2G — EMS control API (web interface backend).
 *
 * Lives inside the Basic-Auth protected /control/ directory (see .htaccess),
 * so every request is already authenticated. Writes commands into the
 * existing `ems_commands` queue; the MQTT bridge publishes them to
 * smartcampus/<site>/command and the Pi patches its override file
 * (docs/ems_control.md). Feedback flows back via ems_commands.status.
 *
 * ONE codebase serves every site: the URLs /control<site>/ are git-tracked
 * symlinks to this directory in the site repository, and the site is derived
 * from the request path (includes/ems_web.php). The control items (slider range, SoC stop target, action
 * buttons) are defined per device in the SAME YAML the matching Pi
 * collector reads — EMS/config/devices.<site>.yaml `control:` blocks —
 * parsed here by a small YAML-subset parser (no PHP extension needed on
 * the shared host). The Pi remains the authority: it re-validates every
 * command against mode_map().
 *
 * GET  ?action=devices   → site meta + control config built from the device
 *                           YAML ({site, site_label, title, warning,
 *                           devices: {dkey: {label, exclusive, controls:
 *                           [{id, label, power, measure, soc, actions,
 *                           kind?, choices?}],
 *                           actions}}})
 * GET  ?action=history   → last 25 commands (this site), newest first
 * GET  ?action=setpoint  → active override mirror (ems_setpoint), shaped
 *                           {dkey: {control_id: {command, params, ...}}}
 * GET  ?action=schedule  → pending scheduled commands (execute_at ahead)
 * POST ?action=set       → body {device, mode, control?, value?, target_soc?,
 *                              duration_s?, note?, execute_at?}
 *                           `control` selects the subsystem on multi-control
 *                           devices (SMA battery|pv, Sigen ess|ev) and rides
 *                           the queue inside params (no schema change).
 *                           execute_at = Brussels local "Y-m-d\TH:i(:s)" →
 *                           stored UTC in ems_commands.execute_at; the bridge
 *                           holds the row until then (scheduler).
 * POST ?action=clear     → body {device, control?}  (mode "none" → restore)
 * POST ?action=cancel    → body {id}      (cancel a scheduled command)
 * POST ?action=pilot     → body {device, control?, pilot: manual|auto}
 *                           hands one control to the site strategy, or takes
 *                           it back (docs/ems_strategy.md)
 *
 * POST requires the X-Requested-With header (set by ems-control.js) as a
 * CSRF check: cross-origin requests cannot set custom headers without a
 * CORS preflight, which this endpoint never grants.
 */

const EMS_CONTROL_TZ = 'Europe/Brussels';

// Site resolution, ems_fail(), ems_utc_iso(), the YAML-subset parser,
// ems_control_devices(), ems_enqueue() and the strategy-status readers live
// in includes/ (shared with script-api.php, and never web-reachable).
require_once __DIR__ . '/../includes/ems_devices.php';

header('Cache-Control: no-store');

function action_devices(): void
{
    // The pilot mode (manual | auto) rides along so the page can grey out the
    // manual handles of a control the site strategy currently drives. It is
    // read from the EMS mirror, never from a local guess: the Pi is the
    // authority (docs/ems_strategy.md).
    $devices = ems_control_devices();
    $strategy = ems_strategy_status();
    foreach ($devices as $dkey => &$spec) {
        foreach ($spec['controls'] as &$c) {
            $c['pilot'] = ems_pilot_mode((string)$dkey, (string)$c['id']);
        }
        unset($c);
    }
    unset($spec);
    sc_json(['ok' => true] + ems_site_meta() + [
        'devices' => $devices,
        'strategy' => [
            'available' => $strategy['block'] !== null,
            'reason' => $strategy['reason'],
            'state' => $strategy['block']['state'] ?? null,
            'auto_count' => $strategy['block']['auto_count'] ?? 0,
            'interval_s' => $strategy['block']['interval_s'] ?? null,
            'conflicts' => $strategy['block']['conflicts'] ?? [],
        ],
    ]);
}

/**
 * POST ?action=pilot — hand one control to the site strategy, or take it back.
 *
 * Body: {device, control?, pilot: "manual"|"auto"}. Queued exactly like a
 * setpoint (same audit trail, same feedback); the Pi writes its pilot file and
 * clears that control's manual override so the switch never resurrects a
 * stale setpoint. See docs/ems_strategy.md.
 */
function action_pilot(array $body): void
{
    $devices = ems_control_devices();
    $device = (string)($body['device'] ?? '');
    if (!isset($devices[$device])) {
        ems_fail("unknown device '{$device}'");
    }
    $controls = $devices[$device]['controls'];
    $control = strtolower(trim((string)($body['control'] ?? '')));
    if ($control === '' && count($controls) === 1) {
        $control = (string)$controls[0]['id'];
    }
    $known = array_column($controls, 'id');
    if (!in_array($control, $known, true)) {
        ems_fail("device {$device} has no control '{$control}' (known: "
            . implode(', ', $known) . ')');
    }
    $pilot = strtolower(trim((string)($body['pilot'] ?? '')));
    if (!in_array($pilot, ['manual', 'auto'], true)) {
        ems_fail("pilot must be 'manual' or 'auto'");
    }
    if (!ems_strategy_status()['block']) {
        ems_fail('la stratégie du site est désactivée sur l\'EMS', 409);
    }
    $params = ['pilot' => $pilot];
    if ($control !== '') {
        $params['control'] = $control;
    }
    sc_json(['ok' => true, 'id' => ems_enqueue($device, 'pilot', $params)]);
}

/** Brussels-local "Y-m-d\TH:i(:s)" → naive UTC "Y-m-d H:i:s"; rejects the past. */
function ems_execute_at_utc(string $local): string
{
    try {
        $dt = new DateTimeImmutable($local, new DateTimeZone(EMS_CONTROL_TZ));
    } catch (Exception $e) {
        ems_fail("invalid execute_at '{$local}' (expected YYYY-MM-DDTHH:MM)");
    }
    if ($dt->getTimestamp() < time() - 60) {
        ems_fail('execute_at is in the past');
    }
    return $dt->setTimezone(new DateTimeZone('UTC'))->format('Y-m-d H:i:s');
}

function action_set(array $body): void
{
    $devices = ems_control_devices();
    $device = (string)($body['device'] ?? '');
    $mode = strtolower(trim((string)($body['mode'] ?? '')));
    $control = strtolower(trim((string)($body['control'] ?? '')));

    if (!isset($devices[$device])) {
        ems_fail("unknown device '{$device}'");
    }
    $spec = $devices[$device];
    $params = [];

    /* --- resolve the control (subsystem) this command targets --- */
    $controls = $spec['controls'];
    $cspec = null;
    if ($control !== '') {
        foreach ($controls as $c) {
            if ($c['id'] === $control) {
                $cspec = $c;
                break;
            }
        }
        if ($cspec === null) {
            ems_fail("device {$device} has no control '{$control}'"
                . ' (known: ' . implode(', ', array_column($controls, 'id')) . ')');
        }
    } elseif (count($controls) === 1) {
        $cspec = $controls[0];
    } elseif ($mode !== 'none') {
        // Resolve by mode word across the device's controls; every mode of a
        // multi-control device must be disambiguated (charge means something
        // different on the Sigen ESS vs its DC charger).
        $owners = [];
        foreach ($controls as $c) {
            $modes = [];
            if ($c['power']) {
                $modes[] = $c['power']['charge_mode'];
                if ($c['power']['discharge_mode']) {
                    $modes[] = $c['power']['discharge_mode'];
                }
            }
            foreach (array_merge($c['choices'] ?? [], $c['actions']) as $a) {
                $modes[] = $a['mode'];
            }
            if (in_array($mode, $modes, true)) {
                $owners[] = $c['id'];
            }
        }
        if (count($owners) === 1) {
            $control = $owners[0];
            foreach ($controls as $c) {
                if ($c['id'] === $control) {
                    $cspec = $c;
                    break;
                }
            }
        } elseif ($owners) {
            ems_fail("mode '{$mode}' is ambiguous on {$device} (controls: "
                . implode(', ', $owners) . ") — pass 'control'");
        }
    }
    if ($mode === 'none' && $cspec === null && count($controls) > 1) {
        ems_fail("device {$device} has several controls — pass one of ["
            . implode(', ', array_column($controls, 'id')) . '] to clear');
    }

    if ($mode === 'none') {
        // clear path — allowed for any known control; keep the note for audit
        if ($cspec && $cspec['id'] !== '') {
            $params['control'] = $cspec['id'];
        }
    } else {
        $kind = null; // 'power' (the slider) | 'choice' (switch, mode) | 'action'
        if ($cspec && $cspec['power'] && $mode === $cspec['power']['charge_mode']) {
            $kind = 'power';
        } elseif ($cspec && $cspec['power'] && $mode === $cspec['power']['discharge_mode']) {
            $kind = 'power';
        } elseif ($cspec && in_array($mode, array_column($cspec['choices'] ?? [], 'mode'), true)) {
            $kind = 'choice';
        } else {
            foreach ($cspec ? $cspec['actions'] : [] as $a) {
                if ($a['mode'] === $mode) {
                    $kind = 'action';
                    break;
                }
            }
            if ($kind === null) {
                foreach ($spec['actions'] as $a) {
                    if ($a['mode'] === $mode) {
                        $kind = 'action'; // device-level button (side card)
                        break;
                    }
                }
            }
        }
        if ($kind === null) {
            ems_fail("mode '{$mode}' not allowed on {$device}"
                . ($cspec && $cspec['id'] !== '' ? " control '{$cspec['id']}'" : ''));
        }
        if ($cspec && $cspec['id'] !== '') {
            $params['control'] = $cspec['id'];
        }

        if ($kind === 'power') {
            $p = $cspec['power'];
            if (!isset($body['value']) || !is_numeric($body['value'])) {
                ems_fail("mode '{$mode}' requires a numeric value ({$p['unit']})");
            }
            $decimal = ($cspec['kind'] ?? 'power') === 'temperature';
            $value = $decimal ? round((float)$body['value'], 2) : (int)$body['value'];
            $low = $decimal ? $p['min'] : 0;
            $limit = ($p['discharge_mode'] && $mode === $p['discharge_mode'])
                ? abs($p['min']) : $p['max'];
            if ($value < $low || $value > $limit) {
                ems_fail("value must be {$low}..{$limit} {$p['unit']}");
            }
            $params['value'] = $value;

            if (isset($body['target_soc']) && $body['target_soc'] !== '' && $body['target_soc'] !== null) {
                if (!$cspec['soc']) {
                    ems_fail("control '{$cspec['id']}' of {$device} has no SoC window");
                }
                if (!is_numeric($body['target_soc'])) {
                    ems_fail('target_soc must be an integer (%)');
                }
                $soc = (int)$body['target_soc'];
                if ($soc < $cspec['soc']['min'] || $soc > $cspec['soc']['max']) {
                    $s = $cspec['soc'];
                    ems_fail("target_soc must be {$s['min']}..{$s['max']} %");
                }
                $params['target_soc'] = $soc;
            }
        }
        if ($kind !== 'action') {
            if (isset($body['duration_s'])) {
                if (!is_numeric($body['duration_s']) || (int)$body['duration_s'] <= 0) {
                    ems_fail('duration_s must be a positive integer (seconds)');
                }
                $params['duration_s'] = (int)$body['duration_s'];
            }
        }
        // 'action' modes are value-less buttons (wake, charger_on, …)
    }

    $note = trim((string)($body['note'] ?? ''));
    if ($note !== '') {
        $params['note'] = mb_substr($note, 0, 80);
    }

    $execute_at = null;
    if (isset($body['execute_at']) && (string)$body['execute_at'] !== '') {
        $execute_at = ems_execute_at_utc((string)$body['execute_at']);
    }

    sc_json([
        'ok' => true,
        'id' => ems_enqueue($device, $mode, $params, $execute_at),
        'execute_at' => ems_utc_iso($execute_at),
    ]);
}

function ems_cancel_supported(PDO $pdo): bool
{
    $row = $pdo->query(
        "SELECT COLUMN_TYPE FROM information_schema.COLUMNS
          WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'ems_commands'
            AND COLUMN_NAME = 'status'"
    )->fetch();
    return $row && strpos((string)$row['COLUMN_TYPE'], 'cancelled') !== false;
}

function action_cancel(array $body): void
{
    $pdo = sc_db();
    if (!ems_cancel_supported($pdo)) {
        ems_fail('ems_commands.status lacks the cancelled value — apply sql/migrations/017', 503);
    }
    $id = (int)($body['id'] ?? 0);
    if ($id <= 0) {
        ems_fail('id required');
    }
    $stmt = $pdo->prepare(
        'UPDATE ems_commands
            SET status = "cancelled", result = "Annulée depuis l\'interface web",
                done_at = UTC_TIMESTAMP()
          WHERE id = ? AND site = ? AND status = "pending"
            AND execute_at IS NOT NULL AND execute_at > UTC_TIMESTAMP()'
    );
    $stmt->execute([$id, ems_control_site()]);
    if (!$stmt->rowCount()) {
        ems_fail('command not cancellable (unknown, already dispatched or already gone)', 409);
    }
    sc_json(['ok' => true, 'id' => $id]);
}

function action_schedule(): void
{
    $pdo = sc_db();
    $rows = $pdo->prepare(
        'SELECT id, device, command, params, execute_at, created_at
           FROM ems_commands
          WHERE site = ? AND status = "pending"
            AND execute_at IS NOT NULL AND execute_at > UTC_TIMESTAMP()
          ORDER BY execute_at ASC
          LIMIT 50'
    );
    $rows->execute([ems_control_site()]);
    $out = [];
    foreach ($rows->fetchAll() as $r) {
        $params = json_decode($r['params'] ?? 'null', true);
        $out[] = [
            'id' => (int)$r['id'],
            'device' => $r['device'],
            'mode' => $r['command'],
            'params' => is_array($params) ? $params : new stdClass(),
            'execute_at' => ems_utc_iso($r['execute_at']),
            'created_at' => ems_utc_iso($r['created_at']),
        ];
    }
    sc_json(['ok' => true, 'commands' => $out]);
}

function action_history(): void
{
    $pdo = sc_db();
    // `script_status` / `script_get` are the strategy editor's own polling
    // round-trips, and `burst` the real-time badge worker's fast-poll requests
    // (docs/realtime.md); they would drown the operator history without
    // telling anyone anything.
    $rows = $pdo->prepare(
        'SELECT id, device, command, params, status, result, execute_at,
                created_at, sent_at, done_at
           FROM ems_commands
          WHERE site = ? AND command NOT IN ("script_status", "script_get", "burst")
          ORDER BY id DESC
          LIMIT 25'
    );
    $rows->execute([ems_control_site()]);
    $out = [];
    foreach ($rows->fetchAll() as $r) {
        $params = json_decode($r['params'] ?? 'null', true);
        $out[] = [
            'id' => (int)$r['id'],
            'device' => $r['device'],
            'mode' => $r['command'],
            'params' => is_array($params) ? $params : new stdClass(),
            'status' => $r['status'],
            'result' => $r['result'],
            'execute_at' => ems_utc_iso($r['execute_at']),
            'created_at' => ems_utc_iso($r['created_at']),
            'sent_at' => ems_utc_iso($r['sent_at']),
            'done_at' => ems_utc_iso($r['done_at']),
        ];
    }
    sc_json(['ok' => true, 'commands' => $out]);
}

function action_setpoint(): void
{
    $pdo = sc_db();
    $exists = $pdo->query(
        "SELECT 1 FROM information_schema.tables
          WHERE table_schema = DATABASE() AND table_name = 'ems_setpoint'"
    )->fetch();
    if (!$exists) {
        sc_json(['ok' => true, 'available' => false, 'reason' => 'ems_setpoint table missing (migration 016)']);
    }
    $stmt = $pdo->prepare('SELECT setpoints, updated_at FROM ems_setpoint WHERE site = ?');
    $stmt->execute([ems_control_site()]);
    $row = $stmt->fetch();
    if (!$row) {
        sc_json(['ok' => true, 'available' => false, 'reason' => 'no setpoint published yet']);
    }
    $setpoints = json_decode($row['setpoints'], true);
    sc_json([
        'ok' => true,
        'available' => true,
        'setpoints' => is_array($setpoints) ? $setpoints : new stdClass(),
        'ts' => ems_utc_iso($row['updated_at']),
    ]);
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$action = $_GET['action'] ?? '';

if ($method === 'GET') {
    if ($action === 'devices') {
        action_devices();
    } elseif ($action === 'history') {
        action_history();
    } elseif ($action === 'setpoint') {
        action_setpoint();
    } elseif ($action === 'schedule') {
        action_schedule();
    } else {
        ems_fail('unknown action', 404);
    }
} elseif ($method === 'POST') {
    if (!in_array($action, ['set', 'clear', 'cancel', 'pilot'], true)) {
        ems_fail('unknown action', 404);
    }
    if (($_SERVER['HTTP_X_REQUESTED_WITH'] ?? '') !== 'XMLHttpRequest') {
        ems_fail('missing X-Requested-With header', 403);
    }
    $body = json_decode(file_get_contents('php://input') ?: '[]', true);
    if (!is_array($body)) {
        ems_fail('invalid JSON body');
    }
    if ($action === 'clear') {
        $body['mode'] = 'none';
        unset($body['execute_at']);
        action_set($body);
    } elseif ($action === 'cancel') {
        action_cancel($body);
    } elseif ($action === 'pilot') {
        action_pilot($body);
    } else {
        action_set($body);
    }
} else {
    ems_fail('method not allowed', 405);
}
