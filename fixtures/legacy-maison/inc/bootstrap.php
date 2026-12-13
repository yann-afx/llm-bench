<?php
// Point d'entrée commun : charge le "framework" et ouvre la connexion globale.
require_once __DIR__ . '/Db.php';
require_once __DIR__ . '/Model.php';
require_once __DIR__ . '/helpers.php';
require_once __DIR__ . '/../models/Customer.php';
require_once __DIR__ . '/../models/OrderLine.php';
require_once __DIR__ . '/../models/Order.php';

$dsn = getenv('APP_DSN') ?: 'sqlite:' . __DIR__ . '/../data/app.db';
$DB = new Db($dsn);
$GLOBALS['DB'] = $DB;
