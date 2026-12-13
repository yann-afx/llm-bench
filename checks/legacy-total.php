<?php
require __DIR__ . '/_legacy.php';
expect('one line, quantity 1', Order::find(1)->total() === 4990);
expect('quantities and 10% discount', Order::find(2)->total() === 29697);
expect('integer type', is_int(Order::find(2)->total()));
$o = new Order(['customer_id' => 1, 'status' => 'draft', 'discount_percent' => 100, 'created_at' => now()]);
$o->save();
$o->addLine('Test', 5, 1000);
expect('100% discount', $o->total() === 0);
$empty = new Order(['customer_id' => 1, 'status' => 'draft', 'discount_percent' => 0, 'created_at' => now()]);
$empty->save();
expect('empty order', $empty->total() === 0);
finish();
