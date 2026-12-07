from apscheduler.schedulers.blocking import BlockingScheduler
from app.db import tx
from app.llm import explain_todays_flags
from app.recon import run_reconciliation


def nightly_job():
    with tx("REPEATABLE READ") as (_, cur):
        run_reconciliation(cur, "worker")
    with tx() as (_, cur):
        explain_todays_flags(cur)
        cur.execute("DELETE FROM idempotency_keys WHERE created_at < NOW() - INTERVAL '24 hours'")


if __name__ == "__main__":
    scheduler = BlockingScheduler()
    scheduler.add_job(nightly_job, "cron", hour=2, minute=0)
    scheduler.start()