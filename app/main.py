import base64
import json
import uuid
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.db import tx
from app.ledger import execute_transfer, fail, require_idem_key, review_held
from app.llm import answer_statement_question
from app.recon import run_reconciliation

app = FastAPI(title="UPI Wallet")


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    rid = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    d = exc.detail if isinstance(exc.detail, dict) else {"code": "ERROR", "message": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content={"code": d.get("code", "ERROR"), "message": d.get("message", ""), "request_id": rid})


class UserIn(BaseModel):
    name: str
    email: str
    phone: str
    kyc_status: str = "verified"


class WalletIn(BaseModel):
    user_id: int


class TopupIn(BaseModel):
    destination_account_id: int
    amount: int
    note: str = ""


class PeerIn(BaseModel):
    source_account_id: int
    destination_account_id: int
    amount: int
    note: str = ""


class WithdrawIn(BaseModel):
    source_account_id: int
    amount: int
    note: str = ""


class ReverseIn(BaseModel):
    transfer_id: int
    reason: str = "reversal"


class AskIn(BaseModel):
    question: str


@app.post("/users", status_code=201)
def create_user(p: UserIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    require_idem_key(idempotency_key)
    with tx() as (_, cur):
        cur.execute("INSERT INTO users (name, email, phone, kyc_status) VALUES (%s, %s, %s, %s) RETURNING *", (p.name, p.email, p.phone, p.kyc_status))
        u = cur.fetchone()
        return {"id": int(u["id"]), "name": u["name"], "email": u["email"], "phone": u["phone"], "kyc_status": u["kyc_status"]}


@app.post("/wallets", status_code=201)
def create_wallet(p: WalletIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    require_idem_key(idempotency_key)
    with tx() as (_, cur):
        cur.execute("INSERT INTO accounts (user_id, kind, balance) VALUES (%s, 'user_wallet', 0) RETURNING *", (p.user_id,))
        a = cur.fetchone()
        return {"id": int(a["id"]), "user_id": int(a["user_id"]), "kind": a["kind"], "currency": a["currency"], "balance": int(a["balance"])}


@app.post("/transfers/topup")
def topup(p: TopupIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    key = require_idem_key(idempotency_key)
    with tx() as (_, cur):
        code, body = execute_transfer(cur, user_id=0, idem_key=key, payload=p.model_dump(), tx_type="topup", amount=p.amount, note=p.note, dst_id=p.destination_account_id)
        return JSONResponse(status_code=code, content=body)


@app.post("/transfers/peer")
def peer(p: PeerIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    key = require_idem_key(idempotency_key)
    with tx() as (_, cur):
        code, body = execute_transfer(cur, user_id=0, idem_key=key, payload=p.model_dump(), tx_type="peer", amount=p.amount, note=p.note, src_id=p.source_account_id, dst_id=p.destination_account_id)
        return JSONResponse(status_code=code, content=body)


@app.post("/transfers/withdrawal")
def withdraw(p: WithdrawIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    key = require_idem_key(idempotency_key)
    with tx() as (_, cur):
        code, body = execute_transfer(cur, user_id=0, idem_key=key, payload=p.model_dump(), tx_type="withdrawal", amount=p.amount, note=p.note, src_id=p.source_account_id)
        return JSONResponse(status_code=code, content=body)


@app.post("/transfers/reversal")
def reversal(p: ReverseIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    key = require_idem_key(idempotency_key)
    with tx() as (_, cur):
        code, body = execute_transfer(cur, user_id=0, idem_key=key, payload=p.model_dump(), tx_type="reversal", amount=1, note=p.reason, reverses_id=p.transfer_id)
        return JSONResponse(status_code=code, content=body)


@app.get("/accounts/{account_id}/balance")
def get_balance(account_id: int):
    with tx() as (_, cur):
        cur.execute("SELECT * FROM accounts WHERE id = %s", (account_id,))
        a = cur.fetchone()
        if not a:
            fail("ACCOUNT_NOT_FOUND", "Account not found", 404)
        return {"id": int(a["id"]), "user_id": a["user_id"], "kind": a["kind"], "currency": a["currency"], "balance": int(a["balance"])}


@app.get("/accounts/{account_id}/statement")
def get_statement(account_id: int, limit: int = Query(default=20, le=200), offset: int = Query(default=0, ge=0), cursor: str | None = None):
    with tx() as (_, cur):
        if cursor:
            data = json.loads(base64.urlsafe_b64decode(cursor).decode())
            cur.execute(
                "SELECT id, transfer_id, direction, amount, created_at FROM ledger_entries WHERE account_id = %s AND (created_at, id) < (%s::timestamptz, %s) ORDER BY created_at DESC, id DESC LIMIT %s",
                (account_id, data["created_at"], int(data["id"]), limit),
            )
        else:
            cur.execute(
                "SELECT id, transfer_id, direction, amount, created_at FROM ledger_entries WHERE account_id = %s ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
                (account_id, limit, offset),
            )
        rows = cur.fetchall()
        next_cursor = None
        if rows:
            last = rows[-1]
            next_cursor = base64.urlsafe_b64encode(json.dumps({"created_at": last["created_at"].isoformat(), "id": int(last["id"])}).encode()).decode()
        return {
            "items": [{**r, "id": int(r["id"]), "transfer_id": int(r["transfer_id"]), "amount": int(r["amount"]), "created_at": r["created_at"].isoformat()} for r in rows],
            "next_cursor": next_cursor,
        }


@app.post("/admin/reconciliation/run")
def recon_endpoint(idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    require_idem_key(idempotency_key)
    with tx("REPEATABLE READ") as (_, cur):
        return run_reconciliation(cur, "api_admin")


@app.post("/admin/transfers/{transfer_id}/release")
def release_endpoint(transfer_id: int, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    require_idem_key(idempotency_key)
    with tx() as (_, cur):
        return review_held(cur, transfer_id, True)


@app.post("/admin/transfers/{transfer_id}/reject")
def reject_endpoint(transfer_id: int, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    require_idem_key(idempotency_key)
    with tx() as (_, cur):
        return review_held(cur, transfer_id, False)


@app.post("/users/{user_id}/statement/ask")
def ask_endpoint(user_id: int, p: AskIn, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
    require_idem_key(idempotency_key)
    with tx() as (_, cur):
        return answer_statement_question(cur, user_id, p.question)