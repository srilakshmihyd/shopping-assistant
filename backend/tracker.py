"""Work that happens in the background, without anyone pressing a button."""

import asyncio
import time

from config import get_setting
from db import database
from orders import place_orders, refund_failed_orders
from stores import recheck


async def check_watchlist():
    """Recheck one watched product that is due. Each check uses one search."""
    with database() as db:
        due = db.execute(
            "SELECT id FROM products WHERE next_check_at < ? AND id IN (SELECT product_id FROM watchlist)"
            " ORDER BY next_check_at LIMIT 1",
            (time.time(),),
        ).fetchone()
        if not due:
            return
        # Set the next time first, so a failing product is not retried nonstop.
        wait = float(get_setting("CHECK_HOURS", 24)) * 3600
        db.execute("UPDATE products SET next_check_at = ? WHERE id = ?", (time.time() + wait, due["id"]))
    await recheck(due["id"])


async def run_forever():
    while True:
        for job in (place_orders, refund_failed_orders, check_watchlist):
            try:
                await job()
            except Exception as error:
                print(f"{job.__name__} failed: {type(error).__name__}")
        await asyncio.sleep(5)
