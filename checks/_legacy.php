<?php
// Common bootstrap of the hidden checks of the legacy terrain.
// Run with the sandbox as the current folder.
putenv('APP_DSN=sqlite::memory:');
require getcwd() . '/inc/bootstrap.php';
require getcwd() . '/tests/seed.php';
seed_database();

$GLOBALS['__failures'] = 0;
function expect(string $label, bool $ok): void
{
    if (!$ok) {
        $GLOBALS['__failures']++;
        echo "FAIL: $label\n";
    }
}
function finish(): never
{
    echo $GLOBALS['__failures'] === 0 ? "OK\n" : '';
    exit($GLOBALS['__failures'] === 0 ? 0 : 1);
}
