<?php
// Fonctions globales utilisées partout dans les vues et les contrôleurs.

function e(?string $value): string
{
    return htmlspecialchars((string) $value, ENT_QUOTES, 'UTF-8');
}

/** Heure courante. Les tests la figent via $GLOBALS['NOW']. */
function now(): int
{
    return $GLOBALS['NOW'] ?? time();
}

/** Montant en centimes vers "12,50 €". */
function format_price(int $cents): string
{
    return number_format($cents / 100, 2, ',', ' ') . ' €';
}

function redirect(string $url): never
{
    header('Location: ' . $url);
    exit;
}

function flash(string $message, string $type = 'success'): void
{
    $_SESSION['flash'][] = ['message' => $message, 'type' => $type];
}
