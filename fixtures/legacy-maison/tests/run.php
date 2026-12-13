<?php
// Lanceur de tests maison : pas de PHPUnit sur ce projet.
putenv('APP_DSN=sqlite::memory:');
require __DIR__ . '/../inc/bootstrap.php';
require __DIR__ . '/seed.php';

$failures = 0;
function check(string $label, bool $ok): void
{
    global $failures;
    if (!$ok) {
        $failures++;
        echo "ECHEC : $label\n";
    }
}

seed_database();

check('find renvoie un client', Customer::find(1)?->name === 'Dupont');
check('find renvoie null si absent', Customer::find(999) === null);
check('findAll sans filtre', count(Order::findAll()) === 4);
check('findAll filtré', count(Order::findAll(['status' => 'paid'])) === 2);
check('findAll trié', Order::findAll([], 'id DESC')[0]->id === 4);
check('libellé de statut', Order::find(3)->statusLabel() === 'Expédiée');
check('format_price', format_price(123456) === '1 234,56 €');
check('commandes du client', count(Customer::find(1)->orders()) === 2);

echo $failures === 0 ? "OK\n" : "$failures échec(s)\n";
exit($failures === 0 ? 0 : 1);
