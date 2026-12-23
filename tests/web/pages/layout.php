<?php
/** The page layouts of every site of a folder, as the web server serves them (JSON).
 *    php layout.php <site_config_dir>    no database: explicit `power:` formulas only */
$host = tempnam(sys_get_temp_dir(), 'ems_host');
file_put_contents($host, '<?php return ' . var_export(['site_config_dir' => $argv[1], 'db' => []], true) . ';');
putenv("EMS_HOST_CONFIG={$host}");
require dirname(__DIR__, 3) . '/web/includes/ems_web.php';
unlink($host);
$overview = [];
foreach (ems_sites() as $site) $overview[$site] = ems_overview_layout($site);
echo json_encode(['overview' => $overview, 'monitoring' => array_map('ems_monitoring_layout', ems_sites())],
                 JSON_UNESCAPED_UNICODE | JSON_THROW_ON_ERROR);
