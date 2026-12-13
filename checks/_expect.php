<?php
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
