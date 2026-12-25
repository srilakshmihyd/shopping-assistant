"""Ordering from the pretend store, and hearing back about deliveries.

After a payment:   1. place_orders   sends the order to the store
                   2. store_webhook  hears "shipped", "delivered", ...
If it goes wrong:  3. refund_failed_orders gives the money back
"""

import hashlib
import hmac
import time

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel

import payments
from config import get_setting
from db import database
from notify import notify
from purchases import get_items, purchase_name

router = APIRouter(prefix="/api")

FAILED = ("sold_out", "lost")
TITLES = {
    "placed": "Order placed",
    "shipped": "Shipped",
    "delayed": "Delayed",
    "out_for_delivery": "Out for delivery",
    "delivered": "Delivered",
    "lost": "Package lost",
    "sold_out": "Sold out",
}


# 1. Placing orders. Runs in the background, so an order is never forgotten:
#    if the store is offline, we simply try again a few seconds later.


async def place_orders():
    with database() as db:
        rows = db.execute("SELECT * FROM purchases WHERE status = 'paid' AND delivery_status IS NULL").fetchall()
        waiting = [(row, get_items(db, row["id"])) for row in rows]
    for purchase, items in waiting:
        try:
            await place_order(purchase, items)
        except httpx.HTTPError as error:
            print(f"Order for purchase {purchase['id']} not placed, will retry: {type(error).__name__}")


async def place_order(purchase, items):
    order = {
        # Asking twice with the same reference never orders twice.
        "reference": purchase["payment_id"],
        "items": [{"name": i["name"], "quantity": i["quantity"]} for i in items],
        "scenario": purchase["scenario"],
    }
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(
            get_setting("PRETEND_STORE_URL", "http://127.0.0.1:8001") + "/orders",
            json=order,
            headers={"Authorization": f"Bearer {get_setting('PRETEND_STORE_KEY', '')}"},
        )
    with database() as db:
        if response.status_code == 409:
            add_event(db, purchase, 1, "sold_out", "The store ran out before your order arrived", "Online", time.time())
            return
        response.raise_for_status()
        db.execute(
            "UPDATE purchases SET delivery_status = COALESCE(delivery_status, 'placed'), tracking_number = ? WHERE id = ?",
            (response.json()["tracking_number"], purchase["id"]),
        )


# 2. Hearing back from the store


class StoreEvent(BaseModel):
    reference: str
    tracking_number: str
    number: int
    status: str
    message: str
    place: str
    time: float


@router.post("/webhooks/store")
async def store_webhook(
    request: Request,
    x_store_time: str = Header(default=""),
    x_store_signature: str = Header(default=""),
):
    """Anyone on the internet can call this address, so check who is talking."""
    body = await request.body()
    secret = get_setting("PRETEND_STORE_WEBHOOK_SECRET", "")
    expected = hmac.new(secret.encode(), f"{x_store_time}.".encode() + body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(expected.encode(), x_store_signature.encode()):
        raise HTTPException(401, "This message is not from the store.")
    if abs(time.time() - int(x_store_time)) > 300:
        raise HTTPException(401, "This message is too old.")

    event = StoreEvent.model_validate_json(body)
    with database() as db:
        purchase = db.execute("SELECT * FROM purchases WHERE payment_id = ?", (event.reference,)).fetchone()
        if purchase and event.status in TITLES:
            db.execute("UPDATE purchases SET tracking_number = ? WHERE id = ?", (event.tracking_number, purchase["id"]))
            add_event(db, purchase, event.number, event.status, event.message, event.place, event.time)
    return {}


def add_event(db, purchase, number, status, message, place, moment):
    # The store may send the same event twice. The second one changes nothing.
    is_new = db.execute(
        "INSERT OR IGNORE INTO delivery_events VALUES (?, ?, ?, ?, ?, ?)",
        (purchase["id"], number, status, message, place, moment),
    ).rowcount
    if not is_new:
        return
    db.execute(
        "UPDATE purchases SET delivery_status = (SELECT status FROM delivery_events WHERE purchase_id = ?"
        " ORDER BY number DESC LIMIT 1) WHERE id = ?",
        (purchase["id"], purchase["id"]),
    )
    notify(db, purchase["user_id"], "delivery", f"{TITLES[status]}: {purchase_name(db, purchase['id'])}", "Purchases")


# 3. Giving the money back


async def refund_failed_orders():
    with database() as db:
        failed = db.execute("SELECT * FROM purchases WHERE status = 'paid' AND delivery_status IN (?, ?)", FAILED).fetchall()
    for purchase in failed:
        try:
            await payments.refund(purchase["payment_id"])
        except HTTPException as error:
            print(f"Refund for purchase {purchase['id']} failed, will retry: {error.detail}")
            continue
        with database() as db:
            db.execute("UPDATE purchases SET status = 'refunded' WHERE id = ?", (purchase["id"],))
            text = f"Refunded ${purchase['total'] / 100:,.2f}: {purchase_name(db, purchase['id'])}"
            notify(db, purchase["user_id"], "payment", text, "Purchases")
