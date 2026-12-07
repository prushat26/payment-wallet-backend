# Payments Wallet Backend

A high-performance, ACID-compliant, double-entry digital wallet backend built with **PostgreSQL 16**, **FastAPI**, and **`psycopg` (v3)** using raw SQL (no ORM). Currency is stored as `BIGINT` minor units (paise) in Indian rupees or `INR`.

---

## Architecture & Services

The system runs via `docker compose` across three services:

* **`postgres`:** PostgreSQL 16 database holding `users`, `accounts`, `transfers`, `ledger_entries`, `idempotency_keys`, `transfer_audit_log`, `job_locks`, `reconciliation_runs`, `reconciliation_issues`, `risk_rules`, and `risk_flags`.
* **`api`:** FastAPI application handling transfers, balance lookups, statements, idempotency, fraud/hold review actions, reconciliation triggers, and statement Q&A.
* **`worker`:** Background worker supporting scheduled/async tasks such as reconciliation and held-transfer processing.

---

## Run & Test

Start the stack and run the integration test suite:

```powershell
docker compose build --no-cache api worker
docker compose up -d
docker compose ps
docker compose exec api pytest -v