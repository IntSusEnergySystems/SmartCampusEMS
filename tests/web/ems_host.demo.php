<?php
/** Host adapter of the demo site (T-DEMO): tests/fixtures/sites/demo/. */
return ['site_config_dir' => dirname(__DIR__) . '/fixtures/sites/demo/config']
    + require __DIR__ . '/ems_host.nohooks.php';
