import hashlib
import json
import uuid
from fastapi import HTTPException
import psycopg


def require_idem_key(raw: str | None) -> uuid.UUID:
    if not raw:
        raise HTTPException(status_code=400, detail={"code": "MISSING_IDEMPOTENCY_KEY", "message": "Idempotency-Key UUID required"})
    try:
        return uuid.UUID(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail={"code": "INVALID_IDEMPOTENCY_KEY", "message": "Invalid UUID in Idempotency-Key"})


def fail(code: str, message: str, status: int):
    raise HTTPException(status_code=status, detail={"code": code, "message": message})


def lock_accounts(cur: psycopg.Cursor, ids: list[int]) -> dict[int, dict]:
    ordered = sorted(set(ids))
    cur.execute("SELECT * FROM accounts WHERE id = ANY(%s) ORDER BY id ASC FOR UPDATE", (ordered,))
    rows = {int(r["id"]): r for r in cur.fetchall()}
    for aid in ordered:
        if aid not in rows:
            fail("ACCOUNT_NOT_FOUND", f"Account {aid} not found", 404)
    return rows


def post_double_entry(cur: psycopg.Cursor, tid: int, src_id: int, dst_id: int, amount: int) -> None:
    cur.executemany(
        "INSERT INTO ledger_entries (account_id, transfer_id, direction, amount) VALUES (%s, %s, %s, %s)",
        [(src_id, tid, "debit", amount), (dst_id, tid, "credit", amount)],
    )
    cur.execute(
        "UPDATE accounts SET balance = balance - %s WHERE id = %s AND (kind <> 'user_wallet' OR balance >= %s) RETURNING id",
        (amount, src_id, amount),
    )
    if not cur.fetchone():
        fail("INSUFFICIENT_FUNDS", "Insufficient funds", 422)

    cur.execute("UPDATE accounts SET balance = balance + %s WHERE id = %s RETURNING id", (amount, dst_id))
    if not cur.fetchone():
        fail("ACCOUNT_NOT_FOUND", "Destination account not found", 404)


def eval_risk(cur: psycopg.Cursor, src: dict, dst_id: int, amount: int) -> list[dict]:
    cur.execute("SELECT * FROM risk_rules WHERE enabled = TRUE")
    fired = []
    for r in cur.fetchall():
        p = r["params"] or {}
        code = r["rule_code"]
        hit = False
        if code == "large_amount" and amount >= int(p.get("max_paise", 5000000)):
            hit = True
        elif code == "velocity_per_min":
            cur.execute(
                "SELECT COUNT(*) AS c FROM transfers WHERE source_account_id = %s AND created_at >= NOW() - INTERVAL '1 minute'",
                (src["id"],),
            )
            if int(cur.fetchone()["c"]) >= int(p.get("max_per_min", 10)):
                hit = True
        elif code == "new_wallet_large" and src["kind"] == "user_wallet" and amount >= int(p.get("min_paise", 2000000)):
            cur.execute("SELECT 1 FROM accounts WHERE id = %s AND created_at >= NOW() - INTERVAL '24 hours'", (src["id"],))
            if cur.fetchone():
                hit = True
        elif code == "many_recipients":
            cur.execute(
                "SELECT COUNT(DISTINCT destination_account_id) AS c FROM transfers WHERE source_account_id = %s AND created_at >= NOW() - INTERVAL '1 day'",
                (src["id"],),
            )
            if int(cur.fetchone()["c"]) >= int(p.get("max_distinct", 15)):
                hit = True
        elif code == "round_trip" and amount >= int(p.get("min_paise", 50000)):
            cur.execute(
                "SELECT 1 FROM transfers WHERE source_account_id = %s AND destination_account_id = %s AND created_at >= NOW() - INTERVAL '1 day' LIMIT 1",
                (dst_id, src["id"]),
            )
            if cur.fetchone():
                hit = True
        if hit:
            fired.append(r)
    return fired


def execute_transfer(
    cur: psycopg.Cursor,
    *,
    user_id: int,
    idem_key: uuid.UUID,
    payload: dict,
    tx_type: str,
    amount: int,
    note: str = "",
    src_id: int | None = None,
    dst_id: int | None = None,
    reverses_id: int | None = None,
) -> tuple[int, dict]:
    if amount <= 0 and tx_type != "reversal":
        fail("INVALID_AMOUNT", "Amount must be positive paise", 422)

    req_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    try:
        cur.execute("SAVEPOINT sp_idem")
        cur.execute(
            "INSERT INTO idempotency_keys (user_id, key, request_hash, status) VALUES (%s, %s, %s, 'in_progress') RETURNING id",
            (user_id, str(idem_key), req_hash),
        )
        idem_id = int(cur.fetchone()["id"])
        cur.execute("RELEASE SAVEPOINT sp_idem")
    except psycopg.errors.UniqueViolation:
        cur.execute("ROLLBACK TO SAVEPOINT sp_idem")
        cur.execute(
            "SELECT request_hash, status, response_code, response_body FROM idempotency_keys WHERE user_id = %s AND key = %s",
            (user_id, str(idem_key)),
        )
        row = cur.fetchone()
        if row["request_hash"] != req_hash:
            fail("IDEMPOTENCY_HASH_MISMATCH", "Payload differs from original request", 422)
        if row["status"] == "in_progress":
            fail("IDEMPOTENCY_IN_PROGRESS", "Request already in progress", 409)
        body = row["response_body"] if isinstance(row["response_body"], dict) else json.loads(row["response_body"])
        return int(row["response_code"] or 200), body

    if tx_type == "topup":
        cur.execute("SELECT id FROM accounts WHERE kind = 'cash_in' LIMIT 1")
        sys_id = int(cur.fetchone()["id"])
        locked = lock_accounts(cur, [sys_id, int(dst_id)])
        s_acc, d_acc = locked[sys_id], locked[int(dst_id)]
    elif tx_type == "withdrawal":
        cur.execute("SELECT id FROM accounts WHERE kind = 'cash_out' LIMIT 1")
        sys_id = int(cur.fetchone()["id"])
        locked = lock_accounts(cur, [int(src_id), sys_id])
        s_acc, d_acc = locked[int(src_id)], locked[sys_id]
        if s_acc["kind"] == "user_wallet" and int(s_acc["balance"]) < amount:
            fail("INSUFFICIENT_FUNDS", "Insufficient funds", 422)
    elif tx_type == "peer":
        if src_id == dst_id:
            fail("SAME_ACCOUNT", "Source and destination must differ", 422)
        locked = lock_accounts(cur, [int(src_id), int(dst_id)])
        s_acc, d_acc = locked[int(src_id)], locked[int(dst_id)]
        if s_acc["kind"] == "user_wallet" and int(s_acc["balance"]) < amount:
            fail("INSUFFICIENT_FUNDS", "Insufficient funds", 422)
    elif tx_type == "reversal":
        cur.execute("SELECT * FROM transfers WHERE id = %s FOR UPDATE", (reverses_id,))
        orig = cur.fetchone()
        if not orig or orig["status"] != "completed":
            fail("INVALID_REVERSAL", "Only completed transfers can be reversed", 422)
        amount = int(orig["amount"])
        locked = lock_accounts(cur, [int(orig["source_account_id"]), int(orig["destination_account_id"])])
        s_acc, d_acc = locked[int(orig["destination_account_id"])], locked[int(orig["source_account_id"])]
        if s_acc["kind"] == "user_wallet" and int(s_acc["balance"]) < amount:
            fail("INSUFFICIENT_FUNDS", "Insufficient funds for reversal", 422)
    else:
        fail("UNSUPPORTED_TYPE", "Unsupported transfer type", 422)

    fired = eval_risk(cur, s_acc, int(d_acc["id"]), amount)
    held = any(f["outcome"] == "hold" for f in fired)
    status = "held" if held else "completed"

    cur.execute(
        "INSERT INTO transfers (type, status, amount, note, source_account_id, destination_account_id, reverses_transfer_id) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *",
        (tx_type, status, amount, note, int(s_acc["id"]), int(d_acc["id"]), reverses_id),
    )
    t = cur.fetchone()
    tid = int(t["id"])
    cur.execute("INSERT INTO transfer_audit_log (transfer_id, actor, old_status, new_status) VALUES (%s, %s, NULL, %s)", (tid, f"user:{user_id}", status))
    for f in fired:
        cur.execute("INSERT INTO risk_flags (transfer_id, rule_id, outcome) VALUES (%s, %s, %s)", (tid, int(f["id"]), f["outcome"]))

    if status == "completed":
        post_double_entry(cur, tid, int(s_acc["id"]), int(d_acc["id"]), amount)
        if tx_type == "reversal" and reverses_id:
            cur.execute("UPDATE transfers SET status = 'reversed' WHERE id = %s", (reverses_id,))
            cur.execute("INSERT INTO transfer_audit_log (transfer_id, actor, old_status, new_status) VALUES (%s, %s, 'completed', 'reversed')", (reverses_id, f"user:{user_id}"))

    body = {
        "id": tid,
        "type": t["type"],
        "status": t["status"],
        "amount": int(t["amount"]),
        "note": t["note"],
        "source_account_id": t["source_account_id"],
        "destination_account_id": t["destination_account_id"],
        "reverses_transfer_id": t["reverses_transfer_id"],
        "risk_flags": [{"rule_code": f["rule_code"], "outcome": f["outcome"]} for f in fired],
        "created_at": t["created_at"].isoformat(),
    }
    code = 202 if held else 201
    cur.execute(
        "UPDATE idempotency_keys SET status = 'completed', response_code = %s, response_body = %s::jsonb WHERE id = %s",
        (code, json.dumps(body), idem_id),
    )
    return code, body


def review_held(cur: psycopg.Cursor, tid: int, approve: bool, actor: str = "admin") -> dict:
    cur.execute("SELECT * FROM transfers WHERE id = %s FOR UPDATE", (tid,))
    t = cur.fetchone()
    if not t or t["status"] != "held":
        fail("INVALID_STATUS", "Transfer is not held", 422)
    new_status = "completed" if approve else "rejected"
    if approve:
        locked = lock_accounts(cur, [int(t["source_account_id"]), int(t["destination_account_id"])])
        src = locked[int(t["source_account_id"])]
        if src["kind"] == "user_wallet" and int(src["balance"]) < int(t["amount"]):
            fail("INSUFFICIENT_FUNDS", "Insufficient funds", 422)
        post_double_entry(cur, tid, int(t["source_account_id"]), int(t["destination_account_id"]), int(t["amount"]))
    cur.execute("UPDATE transfers SET status = %s WHERE id = %s RETURNING *", (new_status, tid))
    u = cur.fetchone()
    cur.execute("INSERT INTO transfer_audit_log (transfer_id, actor, old_status, new_status) VALUES (%s, %s, 'held', %s)", (tid, actor, new_status))
    return {
        "id": int(u["id"]),
        "type": u["type"],
        "status": u["status"],
        "amount": int(u["amount"]),
        "note": u["note"],
        "source_account_id": u["source_account_id"],
        "destination_account_id": u["destination_account_id"],
        "reverses_transfer_id": u["reverses_transfer_id"],
        "created_at": u["created_at"].isoformat(),
    }