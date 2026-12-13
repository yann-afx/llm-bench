<?php
session_start();
require __DIR__ . '/inc/bootstrap.php';

$page = $_GET['page'] ?? 'orders';
$file = __DIR__ . '/controllers/' . basename($page) . '.php';
if (!is_file($file)) {
    http_response_code(404);
    exit('Page introuvable');
}
require $file;
