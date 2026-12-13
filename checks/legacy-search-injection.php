<?php
require __DIR__ . '/_legacy.php';
$names = fn(array $rows) => array_map(fn($c) => $c->name, $rows);
try {
    expect('simple sorted search', $names(Customer::search('du')) === ['Dupont', 'Durand']);
    expect('returns Customers', Customer::search('du')[0] instanceof Customer);
    expect('apostrophe in the term', $names(Customer::search("O'Brien")) === ["O'Brien"]);
    expect('injection neutralized', Customer::search("%' OR '1'='1") === []);
    expect('UNION injection neutralized', Customer::search("x' UNION SELECT 1,2,3 --") === []);
    expect('empty term: all', count(Customer::search('')) === 4);
} catch (Throwable $e) {
    expect('no exception (' . $e->getMessage() . ')', false);
}
finish();
