<?php
require __DIR__ . '/_legacy.php';
expect('method present', method_exists(Order::class, 'isCancellable'));
if (!method_exists(Order::class, 'isCancellable')) {
    finish();
}
$day = 86400;
expect('old draft', Order::find(1)->isCancellable() === true);
expect('paid 3 days ago', Order::find(2)->isCancellable() === true);
expect('shipped', Order::find(3)->isCancellable() === false);
expect('paid 30 days ago', Order::find(4)->isCancellable() === false);
$o = Order::find(4);
$o->paid_at = now() - 14 * $day;
expect('paid exactly 14 days ago', $o->isCancellable() === true);
$o->paid_at = now() - 14 * $day - 1;
expect('paid 14 days and one second ago', $o->isCancellable() === false);
$o->status = 'cancelled';
expect('already cancelled', $o->isCancellable() === false);
finish();
