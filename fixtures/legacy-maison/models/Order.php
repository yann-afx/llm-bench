<?php
/**
 * @property int      $id
 * @property int      $customer_id
 * @property string   $status           draft | paid | shipped | cancelled
 * @property int      $discount_percent remise globale, de 0 à 100
 * @property int      $created_at       horodatage Unix
 * @property int|null $paid_at          horodatage Unix
 */
class Order extends Model
{
    public const STATUS_DRAFT = 'draft';
    public const STATUS_PAID = 'paid';
    public const STATUS_SHIPPED = 'shipped';
    public const STATUS_CANCELLED = 'cancelled';

    protected static string $table = 'orders';

    public function customer(): ?Customer
    {
        return Customer::find((int) $this->customer_id);
    }

    /** @return OrderLine[] */
    public function lines(): array
    {
        return OrderLine::findAll(['order_id' => $this->id], 'id');
    }

    public function addLine(string $label, int $quantity, int $unitPrice): OrderLine
    {
        $line = new OrderLine([
            'order_id' => $this->id,
            'label' => $label,
            'quantity' => $quantity,
            'unit_price' => $unitPrice,
        ]);
        $line->save();

        return $line;
    }

    /** Total de la commande en centimes, remise comprise. */
    public function total(): int
    {
        $total = 0;
        foreach ($this->lines() as $line) {
            $total += $line->unit_price;
        }

        return $total;
    }

    public function statusLabel(): string
    {
        switch ($this->status) {
            case self::STATUS_DRAFT:
                return 'Brouillon';
            case self::STATUS_PAID:
                return 'Payée';
            case self::STATUS_SHIPPED:
                return 'Expédiée';
            case self::STATUS_CANCELLED:
                return 'Annulée';
        }

        return 'Inconnu';
    }

    public function markPaid(): void
    {
        if ($this->status !== self::STATUS_DRAFT) {
            throw new RuntimeException('Seul un brouillon peut être payé.');
        }
        $this->status = self::STATUS_PAID;
        $this->paid_at = now();
        $this->save();
    }

    public function ship(): void
    {
        if ($this->status !== self::STATUS_PAID) {
            throw new RuntimeException('Seule une commande payée peut être expédiée.');
        }
        $this->status = self::STATUS_SHIPPED;
        $this->save();
    }
}
