<?php

declare(strict_types=1);

namespace App\Dto;

final readonly class CartLine
{
    public function __construct(
        public string $label,
        public int $quantity,
        public int $unitPriceCents,
        /** Taux de TVA en pourcentage, par exemple 20.0 ou 5.5. */
        public float $vatRate,
    ) {
    }
}
