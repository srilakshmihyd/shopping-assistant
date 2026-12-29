"""The cart, and purchases from approval to payment."""

import asyncio
import json
import time
from collections import defaultdict
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import payments
from accounts import require_user
from config import get_setting
from db import database, reading
from notify import notify
from stores import find_product, public_product

TAX_RATE = 0.08  # sample rate; the real one depends on the address

router = APIRouter(prefix="/api")


# Cart


def get_cart(db, user):
    rows = db.execute(
        "SELECT products.*, quantity FROM cart JOIN products ON products.id = product_id WHERE user_id = %s ORDER BY added_at DESC",
        (user["id"],),
    )
    return [{**public_product(row), "quantity": row["quantity"]} for row in rows]


# This one must come before /cart/{product_id}, or "checkout" is read as a product.
@router.post("/cart/checkout")
def check_out(user=Depends(require_user)):
    """Turn the whole cart into one purchase, waiting for approval."""
    with database() as db:
        # Emptying the cart first means a double click can't create two purchases.
        items = db.execute("DELETE FROM cart WHERE user_id = %s RETURNING product_id, quantity", (user["id"],)).fetchall()
        if not items:
            raise HTTPException(409, "Your cart is empty.")
        create_purchase(db, user, [(i["product_id"], i["quantity"]) for i in items])
    return {}


@router.post("/cart/{product_id}")
def add_to_cart(product_id: str, user=Depends(require_user)):
    """Add one. If it is already in the cart, its quantity stays as it is."""
    with database() as db:
        find_product(db, product_id)
        db.execute("INSERT INTO cart VALUES (%s, %s, 1, %s) ON CONFLICT DO NOTHING", (user["id"], product_id, time.time()))
    return {}


class Quantity(BaseModel):
    quantity: int = Field(ge=1, le=20)


@router.put("/cart/{product_id}")
def change_quantity(product_id: str, change: Quantity, user=Depends(require_user)):
    with database() as db:
        db.execute("UPDATE cart SET quantity = %s WHERE user_id = %s AND product_id = %s", (change.quantity, user["id"], product_id))
    return {}


@router.delete("/cart/{product_id}")
def remove_from_cart(product_id: str, user=Depends(require_user)):
    with database() as db:
        db.execute("DELETE FROM cart WHERE user_id = %s AND product_id = %s", (user["id"], product_id))
    return {}


# Purchases


class NewPurchase(BaseModel):
    product_id: str


@router.post("/purchases")
def buy_now(new: NewPurchase, user=Depends(require_user)):
    """Buy one product straight away, without the cart."""
    with database() as db:
        waiting = db.execute(
            "SELECT 1 FROM purchases JOIN purchase_items ON purchase_id = purchases.id"
            " WHERE user_id = %s AND status = 'waiting' GROUP BY purchases.id HAVING COUNT(*) = 1 AND MAX(product_id) = %s",
            (user["id"], new.product_id),
        ).fetchone()
        if not waiting:
            create_purchase(db, user, [(new.product_id, 1)])
    return {}


def create_purchase(db, user, items):
    # Prices come from our database, so nobody can change them in their browser.
    rows = db.execute("SELECT * FROM products WHERE id = ANY(%s)", ([product_id for product_id, _ in items],)).fetchall()
    products = {row["id"]: row for row in rows}
    lines = []
    for product_id, quantity in items:
        product = products.get(product_id)
        if not product:
            raise HTTPException(404, "Product not found. Search for it again.")
        if product["in_stock"] == 0:
            raise HTTPException(409, f"Out of stock: {product['name'][:70]}. Move it to your watchlist first.")
        lines.append((product_id, quantity, round(product["price"] * 100)))
    subtotal = sum(quantity * price for _, quantity, price in lines)
    tax = int(subtotal * TAX_RATE + 0.5)
    purchase_id = db.execute(
        "INSERT INTO purchases (user_id, tax, total, status, updated_at) VALUES (%s, %s, %s, 'waiting', %s) RETURNING id",
        (user["id"], tax, subtotal + tax, time.time()),
    ).fetchone()["id"]
    db.cursor().executemany("INSERT INTO purchase_items VALUES (%s, %s, %s, %s)", [(purchase_id, *line) for line in lines])


def get_items(db, purchase_ids):
    """The products in each purchase, as {purchase id: [products]}."""
    rows = db.execute(
        "SELECT purchase_id, name, store, link, image, quantity, purchase_items.price FROM purchase_items"
        " JOIN products ON products.id = product_id WHERE purchase_id = ANY(%s) ORDER BY product_id",
        (purchase_ids,),
    )
    return group_by_purchase(rows)


def get_events(db, purchase_ids):
    rows = db.execute(
        "SELECT purchase_id, number, status, message, place, time * 1000 AS time FROM delivery_events"
        " WHERE purchase_id = ANY(%s) ORDER BY number DESC",
        (purchase_ids,),
    )
    return group_by_purchase(rows)


def group_by_purchase(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row.pop("purchase_id")].append(row)
    return groups


def purchase_name(db, purchase_id):
    items = get_items(db, [purchase_id])[purchase_id]
    more = f" and {len(items) - 1} more" if len(items) > 1 else ""
    return items[0]["name"][:70] + more


def get_purchases(db, user):
    rows = db.execute("SELECT * FROM purchases WHERE user_id = %s ORDER BY updated_at DESC", (user["id"],)).fetchall()
    ids = [row["id"] for row in rows]
    items, events = get_items(db, ids), get_events(db, ids)
    return [
        {
            "id": row["id"],
            "items": [{**item, "price": item["price"] / 100} for item in items[row["id"]]],
            "tax": row["tax"] / 100,
            "total": row["total"] / 100,
            "refunded": row["refunded"] / 100,
            "status": row["status"],
            "card": row["card"],
            "date": row["updated_at"] * 1000,
            "deliveryStatus": row["delivery_status"],
            "trackingNumber": row["tracking_number"],
            "events": events[row["id"]],
        }
        for row in rows
    ]


def spent_this_month(db, user):
    now = time.localtime()
    month_start = time.mktime((now.tm_year, now.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    return db.execute(
        "SELECT COALESCE(SUM(total - refunded), 0) AS spent FROM purchases WHERE user_id = %s AND status = 'paid' AND updated_at >= %s",
        (user["id"], month_start),
    ).fetchone()["spent"]


def change_status(user, purchase_id, old, new):
    """Move a purchase on, only if it is still in the old status."""
    with database() as db:
        changed = db.execute(
            "UPDATE purchases SET status = %s, updated_at = %s WHERE id = %s AND user_id = %s AND status = %s RETURNING *",
            (new, time.time(), purchase_id, user["id"], old),
        ).fetchone()
    if not changed:
        raise HTTPException(409, "This purchase is no longer waiting for approval.")
    return changed


@router.post("/purchases/{purchase_id}/reject")
def reject(purchase_id: int, user=Depends(require_user)):
    change_status(user, purchase_id, "waiting", "rejected")
    return {}


@router.post("/purchases/{purchase_id}/store")
def buy_at_store(purchase_id: int, user=Depends(require_user)):
    change_status(user, purchase_id, "waiting", "store")
    return {}


class Payment(BaseModel):
    card_id: str
    # What the pretend store should do with this order
    scenario: Literal["normal", "delayed", "lost", "sold_out"] = "normal"


@router.post("/purchases/{purchase_id}/pay")
async def pay(purchase_id: int, payment: Payment, user=Depends(require_user)):
    card = await payments.own_card(user, payment.card_id)
    # "paying" blocks a second click while Stripe is working.
    purchase = await asyncio.to_thread(change_status, user, purchase_id, "waiting", "paying")
    try:
        await asyncio.to_thread(check_limits, user, purchase)
        # From here on, money may be taken. If we never hear the answer, a worker asks Stripe again.
        await asyncio.to_thread(note_question, purchase_id, card, payment.scenario)
        payment_id = await payments.charge(user, purchase, payment.card_id)
    except payments.CardDeclined as error:
        # A clear "no": the next try is a new attempt.
        await asyncio.to_thread(back_to_waiting, purchase_id, next_attempt=1)
        raise HTTPException(402, str(error))
    except BaseException:
        # We can't be sure what happened: keep the attempt number, so that
        # trying again can never charge twice. See finish_unclear_payments.
        await asyncio.to_thread(back_to_waiting, purchase_id, next_attempt=0)
        raise
    await asyncio.to_thread(mark_paid, user, purchase, card, payment_id, payment.scenario)
    return {}


def note_question(purchase_id, card, scenario):
    with database() as db:
        db.execute(
            "UPDATE purchases SET asked_stripe_at = %s, card = %s, scenario = %s WHERE id = %s",
            (time.time(), card["name"], scenario, purchase_id),
        )


def mark_paid(user, purchase, card, payment_id, scenario):
    with database() as db:
        changed = db.execute(
            # Next, a worker sends it to the store.
            "UPDATE purchases SET status = 'paid', card = %s, payment_id = %s, scenario = %s, updated_at = %s, asked_stripe_at = NULL"
            " WHERE id = %s AND status IN ('waiting', 'paying')",
            (card["name"], payment_id, scenario, time.time(), purchase["id"]),
        ).rowcount
        if not changed:  # a worker was faster
            return
        db.jobs.append(("order", purchase["id"]))
        text = f"Test payment of ${purchase['total'] / 100:,.2f} complete: {purchase_name(db, purchase['id'])}"
        notify(db, user["id"], "payment", text, "Purchases")


def back_to_waiting(purchase_id, next_attempt):
    with database() as db:
        db.execute(
            # After a clear "no" (next_attempt = 1), there is nothing left to find out.
            "UPDATE purchases SET status = 'waiting', attempt = attempt + %s,"
            " asked_stripe_at = CASE WHEN %s = 0 THEN asked_stripe_at END WHERE id = %s AND status = 'paying'",
            (next_attempt, next_attempt, purchase_id),
        )


def unclear_payments():
    """Asked Stripe more than a minute ago, and still no answer. By then, no question is on its way any more."""
    old = time.time() - float(get_setting("UNCLEAR_AFTER_SECONDS", 60))
    with reading() as db:
        return db.execute(
            "SELECT purchases.*, stripe_customer FROM purchases JOIN users ON users.id = user_id"
            " WHERE asked_stripe_at < %s ORDER BY asked_stripe_at LIMIT 50",
            (old,),
        ).fetchall()


async def finish_unclear_payments():
    """The connection broke, or our pod crashed, while Stripe was taking the money. The customer
    may be gone. So we ask Stripe what happened, and nobody pays for nothing."""
    for purchase in await asyncio.to_thread(unclear_payments):
        try:
            payment_id = await payments.find_payment(purchase["stripe_customer"], purchase["id"], purchase["asked_stripe_at"])
            if payment_id and purchase["status"] in ("rejected", "store"):
                await payments.refund(payment_id)  # the customer has changed their mind since
        except HTTPException as error:
            print(f"Stripe did not tell us about purchase {purchase['id']}, will ask again: {error.detail}", flush=True)
            continue
        await asyncio.to_thread(finish_payment, purchase, payment_id)


def finish_payment(purchase, payment_id):
    if payment_id and purchase["status"] in ("waiting", "paying"):
        mark_paid({"id": purchase["user_id"]}, purchase, {"name": purchase["card"]}, payment_id, purchase["scenario"])
        return
    with database() as db:
        # Only if nothing has happened since we looked. Otherwise we look again in the next round.
        same = " WHERE id = %s AND status = %s AND asked_stripe_at = %s"
        this = (purchase["id"], purchase["status"], purchase["asked_stripe_at"])
        if payment_id:
            if db.execute("UPDATE purchases SET status = 'refunded', payment_id = %s, asked_stripe_at = NULL" + same, (payment_id, *this)).rowcount:
                text = f"Refunded ${purchase['total'] / 100:,.2f}: {purchase_name(db, purchase['id'])}"
                notify(db, purchase["user_id"], "payment", text, "Purchases")
        else:
            db.execute("UPDATE purchases SET asked_stripe_at = NULL, status = CASE status WHEN 'paying' THEN 'waiting' ELSE status END" + same, this)


def check_limits(user, purchase):
    settings = json.loads(user["settings"])
    total = purchase["total"]
    with reading() as db:
        spent = spent_this_month(db, user)
    if total > settings["maxPerPurchase"] * 100:
        raise HTTPException(400, "This is above your limit per purchase.")
    if spent + total > settings["monthlyBudget"] * 100:
        raise HTTPException(400, "This would go over your monthly budget.")
