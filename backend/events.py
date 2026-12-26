"""Live news for open pages (SSE: server-sent events).

A page keeps one connection open. When something changes for its user, we send
"news", and the page fetches the new data. Until then, nobody asks anything.

The change may happen in another pod, for example in the worker. So every change
goes through Redis, and every backend pod listens there:

    worker → Redis → all backend pods → the pages of that user
"""

import asyncio
from collections import defaultdict

import redis
import redis.asyncio
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse

from accounts import require_user
from config import get_setting

CHANNEL = "news"
QUIET_SECONDS = 25  # say "still here" this often, so nobody closes the line
WITHOUT_REDIS_SECONDS = 10  # if Redis is off, just tell the pages to look this often

router = APIRouter(prefix="/api")
open_pages = defaultdict(set)  # user id -> one alarm clock for each open page in this pod
connected = False  # is this pod listening to Redis?


async def listen_forever():
    """One connection to Redis for the whole pod, however many pages are open."""
    global connected
    address = get_setting("REDIS_URL")
    while address:
        try:
            async with redis.asyncio.from_url(address, health_check_interval=15) as client, client.pubsub() as channel:
                await channel.subscribe(CHANNEL)
                connected = True
                wake(*open_pages)  # we may have missed something while we were away
                async for message in channel.listen():
                    if message["type"] == "message":
                        wake(int(message["data"]))
        except (redis.RedisError, OSError) as error:
            print(f"Not listening to Redis, will retry: {type(error).__name__}")
        connected = False
        await asyncio.sleep(2)


def wake(*user_ids):
    for user_id in user_ids:
        for alarm in open_pages.get(user_id, ()):
            alarm.set()


@router.get("/events")
async def events(user=Depends(require_user)):
    return StreamingResponse(
        news_for(user["id"]), media_type="text/event-stream", headers={"Cache-Control": "no-cache"}
    )


async def news_for(user_id):
    alarm = asyncio.Event()
    open_pages[user_id].add(alarm)
    try:
        yield "retry: 3000\n\n"  # after a break, the browser connects again in 3 seconds
        while True:
            try:
                await asyncio.wait_for(alarm.wait(), QUIET_SECONDS if connected else WITHOUT_REDIS_SECONDS)
                alarm.clear()
                yield "data: news\n\n"
            except TimeoutError:
                yield ": still here\n\n" if connected else "data: news\n\n"
    finally:  # the page was closed
        open_pages[user_id].discard(alarm)
        if not open_pages[user_id]:
            del open_pages[user_id]
