<?php
require getcwd() . '/vendor/autoload.php';
require __DIR__ . '/_expect.php';

use App\Dto\CartLine;
use App\Service\CartTotalCalculator;

expect('class present', class_exists(CartTotalCalculator::class));
if (!class_exists(CartTotalCalculator::class)) {
    finish();
}
$calc = new CartTotalCalculator();
$lines = [
    new CartLine('Livre', 3, 1999, 5.5),    // HT 5997, TTC 6326,835 -> 6327
    new CartLine('Clavier', 1, 4990, 20.0), // HT 4990, TTC 5988
];
expect('total excluding tax', $calc->totalExcludingTax($lines) === 10987);
expect('total including tax rounded per line', $calc->totalIncludingTax($lines) === 12315);
expect('empty cart excluding tax', $calc->totalExcludingTax([]) === 0);
expect('empty cart including tax', $calc->totalIncludingTax([]) === 0);
$gen = (function () { yield new CartLine('Stylo', 10, 150, 20.0); })();
expect('accepts an iterable', $calc->totalIncludingTax($gen) === 1800);
foreach ([0, -2] as $qty) {
    try {
        $calc->totalExcludingTax([new CartLine('Bug', $qty, 100, 20.0)]);
        expect("quantity $qty refused", false);
    } catch (InvalidArgumentException) {
    } catch (Throwable $e) {
        expect("quantity $qty: InvalidArgumentException expected", false);
    }
}
expect('final class', (new ReflectionClass(CartTotalCalculator::class))->isFinal());
finish();
