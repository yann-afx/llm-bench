<?php
require getcwd() . '/vendor/autoload.php';
require __DIR__ . '/_expect.php';

$twig = new Twig\Environment(
    new Twig\Loader\FilesystemLoader(getcwd() . '/templates'),
    ['strict_variables' => true, 'autoescape' => 'html']
);
$products = [
    ['name' => 'Clavier <b>pro</b>', 'priceCents' => 123456, 'description' => 'Mécanique'],
    ['name' => 'Souris', 'priceCents' => 2500, 'description' => null],
];
try {
    $full = $twig->render('product/list.html.twig', ['products' => $products]);
    $empty = $twig->render('product/list.html.twig', ['products' => []]);
} catch (Throwable $e) {
    expect('render without error (' . $e->getMessage() . ')', false);
    finish();
}
expect('extends the base template', str_contains($full, '<main class="container py-4">'));
expect('Bootstrap table', (bool) preg_match('/<table[^>]*class="[^"]*\btable\b/', $full));
expect('name escaped', str_contains($full, 'Clavier &lt;b&gt;pro&lt;/b&gt;') && !str_contains($full, '<b>pro</b>'));
expect('price formatted', str_contains($full, '1 234,56') && str_contains($full, '25,00'));
expect('description displayed', str_contains($full, 'Mécanique'));
expect('two product rows', substr_count($full, '<tr') === 3);
expect('empty list: alert', (bool) preg_match('/class="[^"]*\balert\b[^"]*\balert-info\b/', $empty));
expect('empty list: message', str_contains($empty, 'Aucun produit'));
expect('empty list: no table', !str_contains($empty, '<table'));
// Classes and attributes specific to Bootstrap 4, gone in version 5.
foreach (['badge-', 'ml-', 'mr-', 'pl-', 'pr-', 'float-left', 'float-right', 'text-left',
          'text-right', 'data-toggle', 'sr-only'] as $old) {
    expect("no Bootstrap 4 leftover ($old)", !preg_match('/[" ]' . preg_quote($old, '/') . '/', $full . $empty));
}
finish();
