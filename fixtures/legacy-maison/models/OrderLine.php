<?php
/**
 * @property int    $id
 * @property int    $order_id
 * @property string $label
 * @property int    $quantity
 * @property int    $unit_price prix unitaire en centimes
 */
class OrderLine extends Model
{
    protected static string $table = 'order_lines';
}
