"""Tells Redis that something changed for a user. See events.py for the other end."""

from functools import cache

import redis

from config import get_setting


@cache
def get_redis():
    address = get_setting("REDIS_URL")
    return redis.from_url(address, socket_timeout=2, socket_connect_timeout=2) if address else None


def tell(user_ids):
    try:
        for user_id in user_ids:
            if get_redis():
                get_redis().publish("news", user_id)
    except redis.RedisError as error:
        # The change itself is saved. The page just hears about it later.
        print(f"News not sent: {type(error).__name__}")
