"""Remembers things in Redis for a while, so we don't have to ask again.

Only for copies we can lose. If Redis is off, everything still works, just slower.
"""

import json
from functools import cache

import redis
import redis.asyncio

from config import get_setting


@cache
def get_redis():
    address = get_setting("REDIS_URL")
    return redis.asyncio.from_url(address, socket_timeout=1, socket_connect_timeout=1) if address else None


async def remember(name, value, seconds):
    try:
        if get_redis():
            await get_redis().set(name, json.dumps(value), ex=seconds)  # Redis forgets it by itself
    except redis.RedisError as error:
        print(f"Not remembered: {type(error).__name__}")


async def recall(name):
    try:
        value = await get_redis().get(name) if get_redis() else None
        return json.loads(value) if value else None
    except redis.RedisError as error:
        print(f"Could not look in Redis: {type(error).__name__}")
        return None
