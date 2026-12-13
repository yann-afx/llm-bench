<?php
/**
 * Enrobage PDO historique. Toute l'appli passe par la variable globale $DB.
 */
class Db
{
    private PDO $pdo;

    public function __construct(string $dsn)
    {
        $this->pdo = new PDO($dsn);
        $this->pdo->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
        $this->pdo->setAttribute(PDO::ATTR_DEFAULT_FETCH_MODE, PDO::FETCH_ASSOC);
    }

    /** Requête préparée, renvoie toutes les lignes. */
    public function query(string $sql, array $params = []): array
    {
        $stmt = $this->pdo->prepare($sql);
        $stmt->execute($params);

        return $stmt->fetchAll();
    }

    /** Requête préparée d'écriture, renvoie le nombre de lignes touchées. */
    public function exec(string $sql, array $params = []): int
    {
        $stmt = $this->pdo->prepare($sql);
        $stmt->execute($params);

        return $stmt->rowCount();
    }

    /** Ancienne méthode sans paramètres. À ne plus utiliser. */
    public function raw(string $sql): array
    {
        return $this->pdo->query($sql)->fetchAll();
    }

    public function script(string $sql): void
    {
        $this->pdo->exec($sql);
    }

    public function lastId(): int
    {
        return (int) $this->pdo->lastInsertId();
    }
}
