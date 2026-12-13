#!/usr/bin/env bash
# Installe le terrain Symfony du banc dans ./app. À relancer pour repartir de zéro.
set -euo pipefail
cd "$(dirname "$0")"
rm -rf app
composer create-project --no-interaction "symfony/skeleton:7.4.*" app
cd app
composer require --no-interaction symfony/orm-pack symfony/validator symfony/twig-bundle
composer require --no-interaction --dev phpstan/phpstan phpstan/phpstan-symfony phpstan/phpstan-doctrine
cp -r ../overlay/. .
echo 'DATABASE_URL="sqlite:///%kernel.project_dir%/var/data.db"' > .env.local
php bin/console cache:clear --no-interaction
echo "Terrain Symfony prêt."
