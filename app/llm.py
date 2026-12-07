import json
import re
import psycopg


class MockLLM:
    def explain_flag(self, rule_code: str, recent_transfers: list[dict]) -> tuple[str, str]:
        top = max((int(t.get("amount", 0)) for t in recent_transfers), default=0)
        label = "likely_fraud" if top >= 5000000 else "review"
        return label, f"Triggered {rule_code}. Reviewed last {len(recent_transfers)} wallet transfers."

    def parse_question(self, question: str) -> str:
        q = question.lower()
        if any(w in q for w in ["all users", "password", "drop ", "delete ", "weather"]):
            return json.dumps({"error": "unsupported"})
        dates = re.findall(r"\b(20\d\d-\d{2}-\d{2})\b", q)
        d_from = dates[0] if len(dates) >= 1 else None
        d_to = dates[1] if len(dates) >= 2 else None
        m = re.search(r"\b(?:sent|send)\s+to\s+([a-zA-Z0-9_.-]+)", q)
        if m:
            return json.dumps(
                {
                    "type": 1,
                    "counterparty": m.group(1).rstrip("?!.,").capitalize(),
                    "from": d_from,
                    "to": d_to,
                }
            )
        if "received" in q:
            return json.dumps({"type": 2, "from": d_from, "to": d_to})
        if "largest" in q or "biggest" in q:
            return json.dumps({"type": 3, "from": d_from, "to": d_to})
        if "count" in q or "how many" in q:
            return json.dumps({"type": 4, "from": d_from, "to": d_to})
        return json.dumps({"error": "unsupported"})


def explain_todays_flags(cur: psycopg.Cursor, llm: MockLLM | None = None) -> int:
    provider = llm or MockLLM()
    cur.execute(
        """
        SELECT rf.id, rf.transfer_id, rr.rule_code, t.source_account_id
        FROM risk_flags rf
        JOIN transfers t ON t.id = rf.transfer_id
        JOIN risk_rules rr ON rr.id = rf.rule_id
        WHERE rf.llm_label IS NULL AND rf.created_at >= NOW() - INTERVAL '1 day'
        """
    )
    rows = cur.fetchall()
    for r in rows:
        cur.execute(
            "SELECT id, type, status, amount, created_at FROM transfers WHERE source_account_id = %s OR destination_account_id = %s ORDER BY id DESC LIMIT 10",
            (r["source_account_id"], r["source_account_id"]),
        )
        history = [{**h, "created_at": h["created_at"].isoformat()} for h in cur.fetchall()]
        label, summary = provider.explain_flag(r["rule_code"], history)
        cur.execute("UPDATE risk_flags SET llm_label = %s, llm_explanation = %s WHERE id = %s", (label, summary, int(r["id"])))
    return len(rows)


def answer_statement_question(cur: psycopg.Cursor, user_id: int, question: str, llm: MockLLM | None = None) -> dict:
    cur.execute("SELECT id FROM accounts WHERE user_id = %s", (user_id,))
    accts = [int(r["id"]) for r in cur.fetchall()]
    if not accts:
        return {"question_type": None, "value": 0, "transfer_ids": [], "answer": "No wallet found for user."}

    raw = (llm or MockLLM()).parse_question(question)
    try:
        spec = json.loads(raw)
    except Exception:
        spec = None

    qtype = spec.get("type") if isinstance(spec, dict) else None
    if not isinstance(spec, dict) or spec.get("error") or qtype not in (1, 2, 3, 4):
        return {
            "question_type": None,
            "value": None,
            "transfer_ids": [],
            "answer": "I can only answer: (1) total sent to a person, (2) total received, (3) largest transfer, or (4) transfer count in a date range.",
        }

    where = ["t.status = 'completed'"]
    params: list = []
    if spec.get("from"):
        where.append("t.created_at >= %s::date")
        params.append(spec["from"])
    if spec.get("to"):
        where.append("t.created_at < (%s::date + INTERVAL '1 day')")
        params.append(spec["to"])

    if qtype == 1:
        where.append("t.source_account_id = ANY(%s)")
        params.append(accts)
        sql = (
            "SELECT COALESCE(SUM(t.amount), 0) AS v, COALESCE(ARRAY_AGG(t.id ORDER BY t.id), '{}') AS ids "
            "FROM transfers t LEFT JOIN accounts d ON d.id = t.destination_account_id LEFT JOIN users u ON u.id = d.user_id "
            f"WHERE {' AND '.join(where)}"
        )
        if spec.get("counterparty"):
            sql += " AND u.name ILIKE %s"
            params.append(f"%{spec['counterparty']}%")
    elif qtype == 2:
        where.append("t.type = 'peer'")
        where.append("t.destination_account_id = ANY(%s)")
        params.append(accts)
        sql = f"SELECT COALESCE(SUM(t.amount), 0) AS v, COALESCE(ARRAY_AGG(t.id ORDER BY t.id), '{{}}') AS ids FROM transfers t WHERE {' AND '.join(where)}"
    elif qtype == 3:
        where.append("t.type = 'peer'")
        where.append("(t.source_account_id = ANY(%s) OR t.destination_account_id = ANY(%s))")
        params.extend([accts, accts])
        sql = f"SELECT COALESCE(MAX(t.amount), 0) AS v, COALESCE(ARRAY_AGG(t.id ORDER BY t.amount DESC), '{{}}') AS ids FROM transfers t WHERE {' AND '.join(where)}"
    else:
        where.append("t.type = 'peer'")
        where.append("(t.source_account_id = ANY(%s) OR t.destination_account_id = ANY(%s))")
        params.extend([accts, accts])
        sql = f"SELECT COUNT(*) AS v, COALESCE(ARRAY_AGG(t.id ORDER BY t.id), '{{}}') AS ids FROM transfers t WHERE {' AND '.join(where)}"

    cur.execute(sql, params)
    row = cur.fetchone()
    val = int(row["v"] or 0)
    ids = [int(x) for x in (row["ids"] or [])]
    if qtype == 3 and ids:
        ids = [ids[0]]
    return {"question_type": qtype, "value": val, "transfer_ids": ids, "answer": f"Result: {val}"}