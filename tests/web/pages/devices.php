<?php
/** The controls of one site, as api.php?action=devices serves them without a database.
 *    php devices.php <site_config_dir> <site> */
const EMS_CONTROL_TZ = 'Europe/Brussels';
$host = tempnam(sys_get_temp_dir(), 'ems_host');
file_put_contents($host, '<?php return ' . var_export(['site_config_dir' => $argv[1], 'db' => []], true) . ';');
putenv("EMS_HOST_CONFIG={$host}");
$_SERVER['REQUEST_URI'] = "/control{$argv[2]}/api.php";
require dirname(__DIR__, 3) . '/web/includes/ems_devices.php';
unlink($host);
echo json_encode(['ok' => true] + ems_site_meta() + ['devices' => ems_control_devices()],
                 JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
