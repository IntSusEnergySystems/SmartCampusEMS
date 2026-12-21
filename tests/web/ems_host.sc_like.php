<?php
/**
 * Smart Campus-like host adapter for B5 (T-WEB-4).
 * Loads unguarded sc_* functions before returning the adapter array.
 */
require_once __DIR__ . '/sc_like_db.php';
return require __DIR__ . '/ems_host.test.php';
