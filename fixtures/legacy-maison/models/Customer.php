<?php
/**
 * @property int    $id
 * @property string $name
 * @property string $email
 */
class Customer extends Model
{
    protected static string $table = 'customers';

    /**
     * Recherche par morceau de nom, triée par nom.
     *
     * @return Customer[]
     */
    public static function search(string $term): array
    {
        global $DB;
        $rows = $DB->raw("SELECT * FROM customers WHERE name LIKE '%" . $term . "%' ORDER BY name");

        $result = [];
        foreach ($rows as $row) {
            $result[] = new Customer($row);
        }

        return $result;
    }

    /** @return Order[] */
    public function orders(): array
    {
        return Order::findAll(['customer_id' => $this->id], 'created_at DESC');
    }
}
