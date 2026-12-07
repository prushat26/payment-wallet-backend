# Schema Design (`docs/schema.md`)

## 1. Noun Analysis

| Noun in Brief | Table? | Decision & Rationale |
|---|---|---|
| `user` | Yes (`users`) | Stores user identity (`name`, `email`, `phone`) and `kyc_status`. |
| `wallet` / `system account` | Yes (`accounts`) | Both share balance, currency, and ownership rules; stored together using `kind` (`user_wallet`, `cash_in`, `cash_out`, `fee_revenue`). |
| `transfer` | Yes (`transfers`) | Represents a money movement (`topup`, `peer`, `withdrawal`, `reversal`) with status (`completed`, `held`, `rejected`), `BIGINT` amount in paise, and optional reversal reference. |
| `ledger entry` | Yes (`ledger_entries`) | Immutable double-entry posting (`debit` or `credit`) linked to `transfer_id` and `account_id`; enforced by triggers that block updates and deletes. |
| `idempotency key` | Yes (`idempotency_keys`) | Deduplicates retries per `(user_id, key)` and stores request hash plus cached response status and body. |
| `audit log` | Yes (`transfer_audit_log`) | Tracks transfer state transitions (`held` -> `completed` or `rejected`), actor, and timestamp. |
| `job lock` | Yes (`job_locks`) | Coordinates exclusive execution of background/nightly jobs such as `nightly_reconciliation`. |
| `reconciliation run` / `issue` | Yes (`reconciliation_runs`, `reconciliation_issues`) | Records each reconciliation execution and every detected discrepancy (`check_name`, `entity_id`, `expected_val`, `actual_val`). |
| `fraud rule` / `risk flag` | Yes (`risk_rules`, `risk_flags`) | Stores configurable risk thresholds and per-transfer flag reasons or LLM explanations. |
| `rupee` / `paise` | No (column) | Stored as `BIGINT` minor units (`INR`) rather than a separate table. |
| `statement` | No (query) | Derived dynamically from `ledger_entries` ordered by `(created_at DESC, id DESC)`. |

## 2. Cardinality & Foreign Keys

- **`users` (1) -> `accounts` (M):** `accounts.user_id` references `users.id` (`NULL` for system accounts, non-null for `user_wallet`).
- **`accounts` (1) -> `transfers` (M):** `transfers.source_account_id` and `transfers.destination_account_id` reference `accounts.id` (`CHECK` enforces valid account combinations per transfer type).
- **`transfers` (1) -> `transfers` (0..1):** `transfers.reverses_transfer_id` is `UNIQUE` and references `transfers.id` so a transfer can be reversed at most once.
- **`transfers` (1) -> `ledger_entries` (M) and `accounts` (1) -> `ledger_entries` (M):** Each transfer posts balanced `debit` and `credit` rows to `ledger_entries`.
- **`users` (1) -> `idempotency_keys` (M):** `idempotency_keys.user_id` references `users.id`, with `UNIQUE (user_id, key)`.
- **`transfers` (1) -> `transfer_audit_log` (M) and `risk_flags` (M):** Captures full review history and triggered risk evaluations per transfer.
- **`risk_rules` (1) -> `risk_flags` (M):** Links each risk flag to the rule that triggered it.
- **`reconciliation_runs` (1) -> `reconciliation_issues` (M):** `reconciliation_issues.run_id` references `reconciliation_runs.id` with `ON DELETE CASCADE`.

## 3. ER Diagram

```mermaid
erDiagram
    users ||--o{ accounts : owns
    users ||--o{ idempotency_keys : submits
    accounts ||--o{ transfers : sources
    accounts ||--o{ transfers : receives
    transfers ||--o| transfers : reverses
    accounts ||--o{ ledger_entries : posts
    transfers ||--o{ ledger_entries : contains
    transfers ||--o{ transfer_audit_log : logs
    transfers ||--o{ risk_flags : triggers
    risk_rules ||--o{ risk_flags : defines
    reconciliation_runs ||--o{ reconciliation_issues : reports