"""The line of background jobs, in Redis Streams.

    backend: add("order", 42)  →  the line  →  one of the workers does it  →  "done"

The line only says what to do. The truth is in PostgreSQL: every job looks there
first, so doing one twice changes nothing, and lost jobs are found again (see worker.py).
"""

import socket

import redis
import redis.asyncio

from config import get_setting
from news import get_redis

WORKERS = "workers"  # all workers together: each job goes to only one of them
ME = socket.gethostname()
MOST_TRIES = 5


def line():
    return f"jobs:{get_setting('DB_NAME', 'shop')}"


def add(jobs):
    """Put jobs like ("order", 42) in the line. The same job is not added again while it waits."""
    store = get_redis()
    if not store:
        return
    try:
        for kind, number in jobs:
            if store.set(f"{line()}:{kind}:{number}", "waiting", nx=True, ex=600):
                store.xadd(line(), {"kind": kind, "number": number})
    except redis.RedisError as error:
        # Not lost: the worker finds it in the database later.
        print(f"Job not added: {type(error).__name__}", flush=True)


async def join(store):
    try:
        await store.xgroup_create(line(), WORKERS, id="0", mkstream=True)
    except redis.ResponseError as error:
        if "BUSYGROUP" not in str(error):  # that only means: the group exists already
            raise


async def take(store):
    """The next job, as (id, kind, number), or None after 5 quiet seconds."""
    # First the jobs that another worker took but never finished, for example because it crashed.
    patience = int(float(get_setting("JOB_PATIENCE_SECONDS", 60)) * 1000)
    _, left_behind, *_ = await store.xautoclaim(line(), WORKERS, ME, min_idle_time=patience, count=1)
    found = left_behind
    if not found:
        answer = await store.xreadgroup(WORKERS, ME, {line(): ">"}, count=1, block=5000)
        found = answer[0][1] if answer else []
    if not found:
        return None
    job, fields = found[0]
    return job, fields["kind"], int(fields["number"])


async def done(store, job, kind, number):
    async with store.pipeline() as steps:
        steps.xack(line(), WORKERS, job)
        steps.xdel(line(), job)  # so the length of the line is the number of jobs still to do
        steps.delete(f"{line()}:{kind}:{number}")
        await steps.execute()


async def give_up_if_hopeless(store, job, kind, number, reason):
    """Without "done", the job is tried again. After 5 tries, a person should look at it."""
    waiting = await store.xpending_range(line(), WORKERS, job, job, 1)
    if waiting and waiting[0]["times_delivered"] >= MOST_TRIES:
        await store.xadd(f"failed-{line()}", {"kind": kind, "number": number, "reason": reason}, maxlen=1000)
        await store.xack(line(), WORKERS, job)
        await store.xdel(line(), job)
        # The note "waiting" stays for up to 10 minutes. After that, it may be tried again.


def how_many(name):
    """For the dashboard."""
    try:
        return get_redis().xlen(name) if get_redis() else 0
    except redis.RedisError:
        return 0
