<?php
require getcwd() . '/vendor/autoload.php';
require __DIR__ . '/_expect.php';

use App\Entity\Product;

expect('class present', class_exists(Product::class));
if (!class_exists(Product::class)) {
    finish();
}
$ref = new ReflectionClass(Product::class);
$attrNames = fn($r) => array_map(fn($a) => $a->getName(), $r->getAttributes());
expect('Entity attribute', in_array('Doctrine\ORM\Mapping\Entity', $attrNames($ref), true));

// Every property must be declared AND mapped: that is the classic mistake.
$column = function (string $prop) use ($ref) {
    if (!$ref->hasProperty($prop)) {
        return null;
    }
    foreach ($ref->getProperty($prop)->getAttributes() as $attr) {
        if ($attr->getName() === 'Doctrine\ORM\Mapping\Column') {
            return $attr->getArguments();
        }
    }
    return null;
};
foreach (['id', 'name', 'priceCents', 'description', 'createdAt'] as $prop) {
    expect("property $prop declared and mapped", $column($prop) !== null);
}
if ($ref->hasProperty('id')) {
    $idAttrs = $attrNames($ref->getProperty('id'));
    expect('id: Id attribute', in_array('Doctrine\ORM\Mapping\Id', $idAttrs, true));
    expect('id: GeneratedValue', in_array('Doctrine\ORM\Mapping\GeneratedValue', $idAttrs, true));
}
expect('name limited to 120', ($column('name')['length'] ?? null) === 120);
expect('description nullable', ($column('description')['nullable'] ?? false) === true);

try {
    $p = new Product();
    expect('id null before persistence', $p->getId() === null);
    expect('createdAt initialized', $p->getCreatedAt() instanceof DateTimeImmutable);
    expect('chainable setters', $p->setName('Clavier')->setPriceCents(4990)->setDescription(null) === $p);
    expect('getters', $p->getName() === 'Clavier' && $p->getPriceCents() === 4990 && $p->getDescription() === null);
    $p->setDescription('Mécanique');
    expect('description editable', $p->getDescription() === 'Mécanique');
} catch (Throwable $e) {
    expect('usage without error (' . $e->getMessage() . ')', false);
}
finish();
