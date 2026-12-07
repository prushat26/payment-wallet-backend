from datetime import datetime, timezone
import psycopg
from app.ledger import fail


def run_reconciliation(cur: psycopg.Cursor, actor: str = "system") -> dict:
    try:
        cur.execute("SELECT job_name FROM job_locks WHERE job_name = 'nightly_reconciliation' FOR UPDATE NOWAIT")
    except psycopg.errors.LockNotAvailable:
        fail("JOB_LOCKED", "Reconciliation job already running", 409)

    cur.execute("UPDATE job_locks SET locked_by = %s, locked_at = NOW() WHERE job_name = 'nightly_reconciliation'", (actor,))
    started = datetime.now(timezone.utc)
    cur.execute("INSERT INTO reconciliation_runs (started_at, status) VALUES (%s, 'running') RETURNING id", (started,))
    run_id = int(cur.fetchone()["id"])
    issues = []

    def record(name: str, eid: int | None, expected: str, actual: str):
        cur.execute(
            "INSERT INTO reconciliation_issues (run_id, check_name, entity_id, expected_val, actual_val) VALUES (%s, %s, %s, %s, %s)",
            (run_id, name, eid, expected, actual),
        )
        issues.append({"check_name": name, "entity_id": eid, "expected_val": expected, "actual_val": actual})

    cur.execute("SELECT COALESCE(SUM(CASE WHEN direction='debit' THEN amount ELSE -amount END), 0) AS diff FROM ledger_entries")
    if int(cur.fetchone()["diff"]) != 0:
        record("global_balanced", None, "0", "non-zero")

    cur.execute(
        """
        SELECT transfer_id, SUM(CASE WHEN direction='debit' THEN amount ELSE -amount END) AS diff
        FROM ledger_entries GROUP BY transfer_id HAVING SUM(CASE WHEN direction='debit' THEN amount ELSE -amount END) <> 0
        """
    )
    for r in cur.fetchall():
        record("transfer_balanced", int(r["transfer_id"]), "0", str(r["diff"]))

    cur.execute(
        """
        SELECT a.id, a.balance AS stored, COALESCE(SUM(CASE WHEN le.direction='credit' THEN le.amount ELSE -le.amount END), 0) AS calc
        FROM accounts a LEFT JOIN ledger_entries le ON le.account_id = a.id
        GROUP BY a.id, a.balance
        HAVING a.balance <> COALESCE(SUM(CASE WHEN le.direction='credit' THEN le.amount ELSE -le.amount END), 0)
        """
    )
    for r in cur.fetchall():
        record("balance_matches", int(r["id"]), str(r["calc"]), str(r["stored"]))

    cur.execute("SELECT id, balance FROM accounts WHERE kind = 'user_wallet' AND balance < 0")
    for r in cur.fetchall():
        record("non_negative_wallet", int(r["id"]), ">=0", str(r["balance"]))

    cur.execute(
        """
        SELECT t.id FROM transfers t LEFT JOIN ledger_entries le ON le.transfer_id = t.id
        WHERE t.status IN ('completed', 'reversed') GROUP BY t.id HAVING COUNT(le.id) = 0
        UNION
        SELECT DISTINCT le.transfer_id FROM ledger_entries le LEFT JOIN transfers t ON t.id = le.transfer_id WHERE t.id IS NULL
        """
    )
    for r in cur.fetchall():
        record("no_orphan_transfer", int(r["id"]), "linked", "orphan")

    finished = datetime.now(timezone.utc)
    status = "passed" if not issues else "failed"
    cur.execute("UPDATE reconciliation_runs SET finished_at = %s, status = %s, issue_count = %s WHERE id = %s", (finished, status, len(issues), run_id))
    cur.execute("UPDATE job_locks SET locked_by = NULL, locked_at = NULL WHERE job_name = 'nightly_reconciliation'")
    return {"run_id": run_id, "status": status, "issue_count": len(issues), "issues": issues}