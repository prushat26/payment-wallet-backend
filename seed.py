import random
from app.db import tx


def main():
    rng = random.Random(42)
    with tx() as (_, cur):
        cur.executemany(
            "INSERT INTO users (name, email, phone) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
            [(f"User {i}", f"u{i}@test.local", f"+9190{i:08d}") for i in range(1, 1001)],
        )
        cur.execute("SELECT id FROM users WHERE id > 0 ORDER BY id LIMIT 1000")
        uids = [int(r["id"]) for r in cur.fetchall()]
        cur.executemany("INSERT INTO accounts (user_id, kind, balance) VALUES (%s, 'user_wallet', 0)", [(u,) for u in uids for _ in range(2)])
        cur.execute("SELECT id FROM accounts WHERE kind = 'user_wallet'")
        wids = [int(r["id"]) for r in cur.fetchall()]
        cur.execute("SELECT id FROM accounts WHERE kind = 'cash_in' LIMIT 1")
        cash_in = int(cur.fetchone()["id"])

        bals = {w: 0 for w in wids}
        tids = []
        for i in range(100_000):
            if i < 20_000:
                dst = wids[i % len(wids)]
                amt = 100_000
                cur.execute("INSERT INTO transfers (type, status, amount, source_account_id, destination_account_id) VALUES ('topup', 'completed', %s, %s, %s) RETURNING id", (amt, cash_in, dst))
                tids.append((int(cur.fetchone()["id"]), cash_in, dst, amt))
                bals[dst] += amt
            else:
                src = rng.choice(wids)
                dst = rng.choice(wids)
                if src == dst:
                    dst = wids[(wids.index(src) + 1) % len(wids)]
                if bals[src] < 100:
                    cur.execute("INSERT INTO transfers (type, status, amount, source_account_id, destination_account_id) VALUES ('topup', 'completed', 50000, %s, %s) RETURNING id", (cash_in, src))
                    tids.append((int(cur.fetchone()["id"]), cash_in, src, 50000))
                    bals[src] += 50000
                cur.execute("INSERT INTO transfers (type, status, amount, source_account_id, destination_account_id) VALUES ('peer', 'completed', 100, %s, %s) RETURNING id", (src, dst))
                tids.append((int(cur.fetchone()["id"]), src, dst, 100))
                bals[src] -= 100
                bals[dst] += 100

        entries = []
        for tid, s, d, a in tids:
            entries.append((s, tid, "debit", a))
            entries.append((d, tid, "credit", a))
        cur.executemany("INSERT INTO ledger_entries (account_id, transfer_id, direction, amount) VALUES (%s, %s, %s, %s)", entries)
        for w, b in bals.items():
            cur.execute("UPDATE accounts SET balance = %s WHERE id = %s", (b, w))
        print(f"Seeded {len(uids)} users, {len(wids)} wallets, {len(tids)} transfers.")


if __name__ == "__main__":
    main()