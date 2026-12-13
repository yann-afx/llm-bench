<?php
require __DIR__ . '/_legacy.php';
$two = Order::findAll([], 'id DESC', 2);
expect('limit respected', count($two) === 2);
expect('order kept', $two[0]->id === 4 && $two[1]->id === 3);
expect('limit with filter', count(Order::findAll(['status' => 'paid'], 'id', 1)) === 1);
expect('limit without sort', count(Order::findAll([], '', 3)) === 3);
expect('no limit: everything', count(Order::findAll()) === 4);
expect('null limit: everything', count(Order::findAll([], 'id', null)) === 4);
expect('legacy two-argument call', count(Order::findAll(['status' => 'paid'], 'id')) === 2);
$ref = new ReflectionMethod(Model::class, 'findAll');
$params = $ref->getParameters();
expect('third parameter named limit', isset($params[2]) && $params[2]->getName() === 'limit');
expect('limit optional, null by default', isset($params[2]) && $params[2]->isDefaultValueAvailable() && $params[2]->getDefaultValue() === null);
finish();
