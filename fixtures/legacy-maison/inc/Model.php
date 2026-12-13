<?php
/**
 * Mini active-record maison. Une classe fille = une table.
 */
abstract class Model
{
    protected static string $table = '';

    public array $data = [];

    public function __construct(array $data = [])
    {
        $this->data = $data;
    }

    public function __get(string $name): mixed
    {
        return $this->data[$name] ?? null;
    }

    public function __set(string $name, mixed $value): void
    {
        $this->data[$name] = $value;
    }

    public static function find(int $id): ?static
    {
        global $DB;
        $rows = $DB->query('SELECT * FROM ' . static::$table . ' WHERE id = ?', [$id]);

        return $rows ? new static($rows[0]) : null;
    }

    /**
     * @param array<string, mixed> $where   égalités colonne => valeur
     * @param string               $orderBy ex. "created_at DESC"
     *
     * @return static[]
     */
    public static function findAll(array $where = [], string $orderBy = ''): array
    {
        global $DB;
        $sql = 'SELECT * FROM ' . static::$table;
        $params = [];
        if ($where) {
            $clauses = [];
            foreach ($where as $column => $value) {
                $clauses[] = $column . ' = ?';
                $params[] = $value;
            }
            $sql .= ' WHERE ' . implode(' AND ', $clauses);
        }
        if ($orderBy !== '') {
            $sql .= ' ORDER BY ' . $orderBy;
        }

        $result = [];
        foreach ($DB->query($sql, $params) as $row) {
            $result[] = new static($row);
        }

        return $result;
    }

    public function save(): void
    {
        global $DB;
        $columns = array_keys($this->data);
        if (!empty($this->data['id'])) {
            $sets = [];
            foreach ($columns as $column) {
                $sets[] = $column . ' = ?';
            }
            $params = array_values($this->data);
            $params[] = $this->data['id'];
            $DB->exec('UPDATE ' . static::$table . ' SET ' . implode(', ', $sets) . ' WHERE id = ?', $params);

            return;
        }
        $marks = implode(', ', array_fill(0, count($columns), '?'));
        $DB->exec(
            'INSERT INTO ' . static::$table . ' (' . implode(', ', $columns) . ') VALUES (' . $marks . ')',
            array_values($this->data)
        );
        $this->data['id'] = $DB->lastId();
    }
}
