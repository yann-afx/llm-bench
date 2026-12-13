<?php
// Page "liste des commandes" : script procédural inclus par index.php.
$status = $_GET['status'] ?? '';
$where = $status !== '' ? ['status' => $status] : [];
$orders = Order::findAll($where, 'created_at DESC');

$title = 'Commandes';
$view = __DIR__ . '/../views/orders_list.php';
require __DIR__ . '/../views/layout.php';
