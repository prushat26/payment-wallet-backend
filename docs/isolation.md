# Isolation Levels Lab

Connect two `psql` sessions (`Session A` and `Session B`) to the database:

```powershell
docker compose exec postgres psql -U wallet -d wallet
```

## 1. Read Committed
SQL
-- Session A
BEGIN;
SELECT balance FROM accounts WHERE id = 1; -- 50000

-- Session B
BEGIN;
UPDATE accounts SET balance = balance + 10000 WHERE id = 1;
COMMIT;

-- Session A
SELECT balance FROM accounts WHERE id = 1; -- 60000
COMMIT;
Each statement reads the latest committed data, so Session A sees 60000 after Session B commits.

## 2. Repeatable Read
SQL
-- Session A
BEGIN ISOLATION LEVEL REPEATABLE READ;
SELECT balance FROM accounts WHERE id = 1; -- 60000

-- Session B
BEGIN;
UPDATE accounts SET balance = balance + 10000 WHERE id = 1;
COMMIT;

-- Session A
SELECT balance FROM accounts WHERE id = 1; -- 60000
COMMIT;
Session A keeps its initial transaction snapshot, so it still sees 60000.

## 3. Serializable
SQL
-- Session A
BEGIN ISOLATION LEVEL SERIALIZABLE;
SELECT balance FROM accounts WHERE id = 1;

-- Session B
BEGIN ISOLATION LEVEL SERIALIZABLE;
SELECT balance FROM accounts WHERE id = 1;
UPDATE accounts SET balance = balance - 1000 WHERE id = 1;
COMMIT;

-- Session A
UPDATE accounts SET balance = balance - 1000 WHERE id = 1;
COMMIT;
-- ERROR: could not serialize access due to read/write dependencies among transactions (SQLSTATE 40001)
PostgreSQL aborts one conflicting transaction with SQLSTATE 40001 so the client can retry.

## 4. Repeatable Read with a Join
SQL
-- Session A
BEGIN ISOLATION LEVEL REPEATABLE READ;
SELECT u.id, a.balance
FROM users u
JOIN accounts a ON a.user_id = u.id
WHERE a.id = 1; -- 60000

-- Session B
BEGIN;
UPDATE accounts SET balance = balance + 5000 WHERE id = 1;
COMMIT;

-- Session A
SELECT u.id, a.balance
FROM users u
JOIN accounts a ON a.user_id = u.id
WHERE a.id = 1; -- 60000
COMMIT;

```