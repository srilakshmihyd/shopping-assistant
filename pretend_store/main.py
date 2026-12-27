"""A pretend store, for learning. It takes orders and "delivers" them.

It is a separate program on purpose: our shop can only talk to it over the
network, just like with a real store. When something happens to an order, it
sends our shop a message. That kind of message is called a webhook.
"""

import asyncio
import hashlib
import hmac
import json
import os
import secrets
import socket
import time
from contextlib import asynccontextmanager, contextmanager
from functools import cache
from pathlib import Path
from typing import Literal

import httpx
from dotenv import dotenv_values
from fastapi import Depends, FastAPI, Header, HTTPException
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, Field

FOLDER = Path(__file__).parent


def get_setting(name, default=None):
    return dotenv_values(FOLDER / ".env").get(name) or os.getenv(name) or default


# What happens to an order in each scenario: (status, message, place)
PLACED = ("placed", "Order received by the store", "Online")
SHIPPED = ("shipped", "Package left the warehouse", "Memphis, TN")
OUT = ("out_for_delivery", "Package is on the delivery van", "Your city")
DELIVERED = ("delivered", "Package left at the front door", "Your home")

SCENARIOS = {
    "normal": [PLACED, SHIPPED, OUT, DELIVERED],
    "delayed": [PLACED, SHIPPED, ("delayed", "Bad weather is slowing this package down", "Chicago, IL"), OUT, DELIVERED],
    "lost": [PLACED, SHIPPED, ("lost", "The carrier can't find this package", "Unknown")],
    "sold_out": [],  # refused straight away
}

TABLES = """
CREATE TABLE IF NOT EXISTS orders (
    id TEXT PRIMARY KEY,
    reference TEXT UNIQUE NOT NULL,  -- the shop's own name for this order
    items TEXT NOT NULL,             -- JSON
    scenario TEXT NOT NULL,
    tracking_number TEXT NOT NULL,
    next_step_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    order_id TEXT NOT NULL REFERENCES orders(id),
    number INTEGER NOT NULL,         -- 1, 2, 3... for each order
    status TEXT NOT NULL,
    message TEXT NOT NULL,
    place TEXT NOT NULL,
    time DOUBLE PRECISION NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0, -- 1 when the shop has received it
    PRIMARY KEY (order_id, number)
);
"""


@cache
def get_pool():
    return ConnectionPool(
        kwargs={
            "host": get_setting("DB_HOST"),
            "dbname": get_setting("DB_NAME", "pretend_store"),
            "user": get_setting("DB_USER"),
            "password": get_setting("DB_PASSWORD"),
            "sslmode": get_setting("DB_SSLMODE", "require"),
            "connect_timeout": 10,
            "application_name": socket.gethostname(),  # the pod's name, so we can see who is connected
            "autocommit": True,
            "row_factory": dict_row,
        },
        min_size=1,
        max_size=int(get_setting("DB_POOL_SIZE", 2)),
        check=ConnectionPool.check_connection,
        open=True,
    )


@contextmanager
def database():
    with get_pool().connection() as db, db.transaction():
        yield db


@asynccontextmanager
async def lifespan(app):
    with database() as db:
        db.execute("SELECT pg_advisory_xact_lock(1)")  # one copy at a time
        db.execute(TABLES)
    background = asyncio.create_task(run_forever())
    yield
    background.cancel()


app = FastAPI(title="Pretend store", lifespan=lifespan)


def check_key(authorization: str = Header(default="")):
    """Only our shop, which knows the key, may order."""
    key = get_setting("STORE_KEY")
    if not key or not hmac.compare_digest(authorization, f"Bearer {key}"):
        raise HTTPException(401, "Wrong or missing store key.")


# Taking orders


class Item(BaseModel):
    name: str
    quantity: int = Field(ge=1)


class NewOrder(BaseModel):
    reference: str = Field(min_length=1, max_length=100)
    items: list[Item] = Field(min_length=1)
    scenario: Literal["normal", "delayed", "lost", "sold_out"] = "normal"


@app.post("/orders", dependencies=[Depends(check_key)])
def create_order(order: NewOrder):
    time.sleep(float(get_setting("SLOW_SECONDS", 0)))  # a slow store, only for a load test
    if order.scenario == "sold_out":
        raise HTTPException(409, "sold_out")
    with database() as db:
        # Asking twice with the same reference must not order twice.
        db.execute(
            "INSERT INTO orders VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (
                f"order_{secrets.token_hex(6)}",
                order.reference,
                json.dumps([i.model_dump() for i in order.items]),
                order.scenario,
                f"TEST{secrets.randbelow(10**10):010}",
                time.time(),
            ),
        )
        row = db.execute("SELECT * FROM orders WHERE reference = %s", (order.reference,)).fetchone()
    return {"id": row["id"], "tracking_number": row["tracking_number"]}


@app.get("/orders/{order_id}", dependencies=[Depends(check_key)])
def read_order(order_id: str):
    with database() as db:
        order = db.execute("SELECT * FROM orders WHERE id = %s", (order_id,)).fetchone()
        if not order:
            raise HTTPException(404, "Order not found.")
        events = db.execute("SELECT * FROM events WHERE order_id = %s ORDER BY number", (order_id,)).fetchall()
    return {**order, "items": json.loads(order["items"]), "events": events}


# Delivering, and telling the shop about it


def move_orders():
    """Give every order that is due its next event."""
    step_seconds = float(get_setting("STEP_SECONDS", 20))
    with database() as db:
        for order in db.execute("SELECT * FROM orders WHERE next_step_at <= %s FOR UPDATE SKIP LOCKED", (time.time(),)).fetchall():
            done = db.execute("SELECT COUNT(*) AS n FROM events WHERE order_id = %s", (order["id"],)).fetchone()["n"]
            steps = SCENARIOS[order["scenario"]]
            if done < len(steps):
                db.execute("INSERT INTO events VALUES (%s, %s, %s, %s, %s, %s, 0)", (order["id"], done + 1, *steps[done], time.time()))
            finished = done + 1 >= len(steps)
            db.execute(
                "UPDATE orders SET next_step_at = %s WHERE id = %s",
                (float("inf") if finished else time.time() + step_seconds, order["id"]),
            )


def sign(body, moment):
    """Proves that a message comes from us and was not changed on the way."""
    secret = get_setting("WEBHOOK_SECRET", "")
    return hmac.new(secret.encode(), f"{moment}.".encode() + body, hashlib.sha256).hexdigest()


async def send_webhooks():
    """Send events the shop has not received yet. If it is offline, try again later."""
    with database() as db:
        waiting = db.execute(
            "SELECT events.*, reference, tracking_number FROM events JOIN orders ON orders.id = order_id"
            " WHERE sent = 0 ORDER BY order_id, number"
        ).fetchall()
    failed = set()
    async with httpx.AsyncClient(timeout=10) as client:
        for event in waiting:
            if event["order_id"] in failed:
                continue  # keep each order's events in the right sequence
            fields = ("reference", "tracking_number", "number", "status", "message", "place", "time")
            body = json.dumps({f: event[f] for f in fields}).encode()
            moment = str(int(time.time()))
            headers = {"Content-Type": "application/json", "X-Store-Time": moment, "X-Store-Signature": sign(body, moment)}
            try:
                response = await client.post(get_setting("WEBHOOK_URL"), content=body, headers=headers)
                response.raise_for_status()
            except httpx.HTTPError as error:
                print(f"Webhook not delivered, will retry: {type(error).__name__}")
                failed.add(event["order_id"])
                continue
            with database() as db:
                db.execute("UPDATE events SET sent = 1 WHERE order_id = %s AND number = %s", (event["order_id"], event["number"]))


async def run_forever():
    while True:
        try:
            move_orders()
            await send_webhooks()
        except Exception as error:
            print(f"Store background work failed: {type(error).__name__}")
        await asyncio.sleep(2)
