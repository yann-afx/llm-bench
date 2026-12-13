<?php
// Jeu de données commun aux tests. L'heure est figée au 1er juin 2026 12:00 UTC.
function seed_database(): void
{
    global $DB;
    $GLOBALS['NOW'] = 1780315200;
    $day = 86400;
    $now = $GLOBALS['NOW'];

    $DB->script(file_get_contents(__DIR__ . '/../schema.sql'));

    foreach ([['Dupont', 'dupont@example.org'], ['Durand', 'durand@example.org'],
              ["O'Brien", 'obrien@example.org'], ['Martin', 'martin@example.org']] as [$name, $email]) {
        (new Customer(['name' => $name, 'email' => $email]))->save();
    }

    $orders = [
        // client, statut, remise, créée il y a (jours), payée il y a (jours)
        [1, 'draft', 0, 40, null],
        [1, 'paid', 10, 20, 3],
        [2, 'shipped', 0, 30, 25],
        [3, 'paid', 0, 60, 30],
    ];
    foreach ($orders as [$customer, $status, $discount, $created, $paid]) {
        (new Order([
            'customer_id' => $customer,
            'status' => $status,
            'discount_percent' => $discount,
            'created_at' => $now - $created * $day,
            'paid_at' => $paid === null ? null : $now - $paid * $day,
        ]))->save();
    }

    Order::find(1)->addLine('Clavier', 1, 4990);
    Order::find(2)->addLine('Écran', 2, 15000);
    Order::find(2)->addLine('Câble', 3, 999);
    Order::find(3)->addLine('Souris', 1, 2500);
    Order::find(4)->addLine('Casque', 1, 7900);
}
