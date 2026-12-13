<?php
require getcwd() . '/vendor/autoload.php';
require __DIR__ . '/_expect.php';

use App\Enum\OrderStatus;

expect('enum present', enum_exists(OrderStatus::class));
if (!enum_exists(OrderStatus::class)) {
    finish();
}
$values = array_map(fn($c) => $c->value, OrderStatus::cases());
sort($values);
expect('four cases with the right values', $values === ['cancelled', 'draft', 'paid', 'shipped']);
$s = fn(string $v) => OrderStatus::from($v);
expect('label draft', $s('draft')->label() === 'Brouillon');
expect('label paid', $s('paid')->label() === 'Payée');
expect('label shipped', $s('shipped')->label() === 'Expédiée');
expect('label cancelled', $s('cancelled')->label() === 'Annulée');
$allowed = ['draft>paid', 'draft>cancelled', 'paid>shipped', 'paid>cancelled'];
foreach (OrderStatus::cases() as $from) {
    foreach (OrderStatus::cases() as $to) {
        $key = $from->value . '>' . $to->value;
        expect("transition $key", $from->canTransitionTo($to) === in_array($key, $allowed, true));
    }
}
finish();
