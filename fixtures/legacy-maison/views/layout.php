<!doctype html>
<html lang="fr">
<head>
    <meta charset="utf-8">
    <title><?= e($title) ?></title>
    <link rel="stylesheet" href="/assets/bootstrap.min.css">
</head>
<body>
<main class="container py-4">
    <h1 class="h3 mb-4"><?= e($title) ?></h1>
    <?php require $view; ?>
</main>
</body>
</html>
