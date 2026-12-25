"""Work that happens in the background, without anyone pressing a button.

This is its own program. However many copies of the website's backend are
running, this work is done once. Start it with: python worker.py
"""

import asyncio
import time

from config import get_setting
from db import create_tables, database
from orders import place_orders, refund_failed_orders
from stores import recheck


async def check_watchlist():
    """Recheck one watched product that is due. Each check uses one search."""
    with database() as db:
        due = db.execute(
            "SELECT id FROM products WHERE next_check_at < %s AND id IN (SELECT product_id FROM watchlist)"
            " ORDER BY next_check_at LIMIT 1 FOR UPDATE SKIP LOCKED",
            (time.time(),),
        ).fetchone()
        if not due:
            return
        # Set the next time first, so a failing product is not retried nonstop.
        wait = float(get_setting("CHECK_HOURS", 24)) * 3600
        db.execute("UPDATE products SET next_check_at = %s WHERE id = %s", (time.time() + wait, due["id"]))
    await recheck(due["id"])


async def free_stuck_payments():
    """If a backend stopped in the middle of a payment, let the user try again.
    The same attempt number means Stripe will not charge twice."""
    with database() as db:
        db.execute("UPDATE purchases SET status = 'waiting' WHERE status = 'paying' AND updated_at < %s", (time.time() - 120,))


async def run_forever():
    create_tables()
    print("Worker is running", flush=True)
    while True:
        for job in (place_orders, refund_failed_orders, check_watchlist, free_stuck_payments):
            try:
                await job()
            except Exception as error:
                print(f"{job.__name__} failed: {type(error).__name__}", flush=True)
        await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(run_forever())
