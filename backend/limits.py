"""Rate limiting: how often may somebody do something?

The counts are in Redis, so all backend pods share them. If Redis is off,
nobody is stopped: a shop that is open without limits is better than a closed one.
"""

import hashlib
import ipaddress
import time

import redis
from fastapi import Depends, HTTPException, Request

from accounts import find_user
from config import get_setting
from news import get_redis

MINUTE, HOUR, DAY = 60, 3600, 24 * 3600


def allow(what, who, most, seconds):
    """Count one more. False if that is too many for this period."""
    store = get_redis()
    if not store:
        return True
    period = int(time.time() // seconds)  # a new period starts with a new name, so from zero
    person = hashlib.sha256(str(who).encode()).hexdigest()[:20]  # no emails or addresses in Redis
    name = f"limit:{get_setting('DB_NAME', 'shop')}:{what}:{seconds}:{period}:{person}"
    try:
        with store.pipeline() as both:
            both.incr(name)
            both.expire(name, seconds)
            return both.execute()[0] <= most
    except redis.RedisError as error:
        print(f"Limits are not checked: {type(error).__name__}")
        return True


def visitor_address(request: Request):
    """Google's load balancer adds "visitor, load balancer" at the end of this header.
    Anything before that was sent by the visitor and could be a lie."""
    parts = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",")]
    address = parts[-2] if len(parts) >= 2 else request.client.host
    try:
        if ipaddress.ip_address(address).version == 6:  # one home has very many of these
            return str(ipaddress.ip_network(f"{address}/64", strict=False))
    except ValueError:
        pass
    return address


def stop(message, seconds):
    raise HTTPException(429, message, headers={"Retry-After": str(seconds)})


def limit_searches(request: Request, user=Depends(find_user)):
    who = f"user {user['id']}" if user else visitor_address(request)
    if not allow("search", who, 10, MINUTE):
        stop("That was a lot of searches. Please wait a minute.", MINUTE)
    if not allow("search", who, 50, DAY):
        stop("You have used your 50 searches for today. Please come back tomorrow.", HOUR)


def limit_sign_in(address, email):
    if not allow("sign-in", f"{address} {email}", 5, MINUTE) or not allow("sign-in", address, 30, MINUTE):
        stop("Too many attempts. Please wait a minute.", MINUTE)


def limit_sign_up(address):
    if not allow("sign-up", address, 5, HOUR):
        stop("Too many new accounts from here. Please try again in an hour.", HOUR)


def allow_serpapi_call():
    """For the whole site: never use up our plan in one day."""
    return allow("serpapi", "everyone", int(get_setting("SERPAPI_PER_DAY", 60)), DAY)
