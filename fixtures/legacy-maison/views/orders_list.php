<table class="table table-striped">
    <thead>
    <tr><th>N°</th><th>Client</th><th>Statut</th><th class="text-end">Total</th></tr>
    </thead>
    <tbody>
    <?php foreach ($orders as $order): ?>
        <tr>
            <td><?= (int) $order->id ?></td>
            <td><?= e($order->customer()?->name) ?></td>
            <td><?= e($order->statusLabel()) ?></td>
            <td class="text-end"><?= format_price($order->total()) ?></td>
        </tr>
    <?php endforeach; ?>
    </tbody>
</table>
