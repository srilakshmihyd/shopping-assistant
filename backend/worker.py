"""Work that happens in the background, without anyone pressing a button.

This is its own program: python worker.py
Several can run at the same time. Each job in the line goes to one of them (see jobs.py).
"""

import asyncio
import signal
import time

import redis
import redis.asyncio

import agent_metrics
import cases
import jobs
import uploads
from cleanup import clean_up_if_due
from config import get_setting
from db import create_tables, database, reading
from orders import FAILED, place_order, place_orders, refund, refund_failed_orders
from purchases import finish_unclear_payments, get_items
from stores import recheck

AT_ONCE = 5  # a job mostly waits for the store or Stripe, so one worker can do several

stopping = asyncio.Event()


# 1. The jobs in the line


def look_up(number):
    with reading() as db:
        purchase = db.execute("SELECT * FROM purchases WHERE id = %s", (number,)).fetchone()
        return purchase, get_items(db, [number])[number]


async def do(kind, number):
    if kind == "dispute":
        await cases.pay(number)
        return
    purchase, items = await asyncio.to_thread(look_up, number)
    # The database knows whether it still has to be done.
    if not purchase or purchase["status"] != "paid":
        return
    if kind == "order" and purchase["delivery_status"] is None:
        await place_order(purchase, items)
    if kind == "refund" and purchase["delivery_status"] in FAILED:
        await refund(purchase)


async def work(store):
    """One pair of hands. Each worker has several."""
    while not stopping.is_set():
        try:
            found = await jobs.take(store)
            if not found:
                continue
            job, kind, number = found
            try:
                await do(kind, number)
                await jobs.done(store, job, kind, number)
            except Exception as error:
                reason = getattr(error, "detail", None) or type(error).__name__
                print(f"{kind} {number} failed, will retry: {reason}", flush=True)
                await jobs.give_up_if_hopeless(store, job, kind, number, str(reason))
        except redis.ResponseError:  # Redis restarted and forgot the line
            await jobs.join(store)
        except (redis.RedisError, OSError) as error:
            print(f"The line is not reachable: {type(error).__name__}", flush=True)
            await asyncio.sleep(2)


async def work_the_line():
    address = get_setting("REDIS_URL")
    if not address:
        return
    # We wait up to 5 seconds for a job, so the connection must be more patient than that.
    async with redis.asyncio.from_url(
        address, decode_responses=True, max_connections=AT_ONCE + 2, socket_timeout=15, socket_connect_timeout=3
    ) as store:
        while not stopping.is_set():
            try:
                await jobs.join(store)
                break
            except (redis.RedisError, OSError):
                await asyncio.sleep(2)
        await asyncio.gather(*(work(store) for _ in range(AT_ONCE)))


# 2. Receipts from the help chat


async def check_receipts():
    """One upload at a time, beside the other jobs. It is mostly waiting, so orders don't become slower."""
    while uploads.switched_on() and not stopping.is_set():
        try:
            upload = await asyncio.to_thread(uploads.take)
            if upload:
                await uploads.check(upload)
                continue
        except Exception as error:
            print(f"check_receipts failed: {type(error).__name__}", flush=True)
        try:
            await asyncio.wait_for(stopping.wait(), 2)
        except TimeoutError:
            pass


# 3. Regular rounds


async def find_forgotten_jobs():
    """Paid orders and failed deliveries that are not in the line, for example after Redis lost it."""
    old = time.time() - float(get_setting("FORGOTTEN_AFTER_SECONDS", 60))
    with reading() as db:
        rows = db.execute(
            "SELECT id, delivery_status FROM purchases WHERE status = 'paid' AND updated_at < %s"
            " AND (delivery_status IS NULL OR delivery_status = ANY(%s)) ORDER BY id LIMIT 500",
            (old, list(FAILED)),
        ).fetchall()
    jobs.add([("refund" if row["delivery_status"] else "order", row["id"]) for row in rows])
    jobs.add(cases.forgotten_refunds())


async def without_the_line():
    """If Redis is off, do the work directly, as we did before there was a line."""
    if not await asyncio.to_thread(line_is_reachable):
        await place_orders()
        await refund_failed_orders()


def line_is_reachable():
    try:
        return bool(jobs.get_redis() and jobs.get_redis().ping())
    except redis.RedisError:
        return False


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


async def clean_up():
    await asyncio.to_thread(clean_up_if_due)


async def free_stuck_payments():
    """If a backend stopped in the middle of a payment, let the user try again.
    The same attempt number means Stripe will not charge twice."""
    with database() as db:
        db.execute("UPDATE purchases SET status = 'waiting' WHERE status = 'paying' AND updated_at < %s", (time.time() - 120,))


async def make_rounds():
    while not stopping.is_set():
        for job in (find_forgotten_jobs, without_the_line, check_watchlist, finish_unclear_payments, free_stuck_payments, clean_up):
            try:
                await job()
            except Exception as error:
                print(f"{job.__name__} failed: {type(error).__name__}", flush=True)
        try:
            await asyncio.wait_for(stopping.wait(), 5)
        except TimeoutError:
            pass


async def main():
    create_tables()
    agent_metrics.start()
    # When Kubernetes stops this pod: finish the jobs in our hands, and take no new ones.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stopping.set)
    print("Worker is running", flush=True)
    await asyncio.gather(work_the_line(), check_receipts(), make_rounds())


if __name__ == "__main__":
    asyncio.run(main())
