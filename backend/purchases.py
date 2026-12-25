"""The cart, and purchases from approval to payment."""

import json
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import payments
from accounts import require_user
from db import database
from notify import notify
from stores import find_product, public_product

TAX_RATE = 0.08  # sample rate; the real one depends on the address

router = APIRouter(prefix="/api")


# Cart


def get_cart(db, user):
    rows = db.execute(
        "SELECT products.*, quantity FROM cart JOIN products ON products.id = product_id WHERE user_id = ? ORDER BY added_at DESC",
        (user["id"],),
    )
    return [{**public_product(row), "quantity": row["quantity"]} for row in rows]


# This one must come before /cart/{product_id}, or "checkout" is read as a product.
@router.post("/cart/checkout")
def check_out(user=Depends(require_user)):
    """Turn the whole cart into one purchase, waiting for approval."""
    with database() as db:
        # Emptying the cart first means a double click can't create two purchases.
        items = db.execute("DELETE FROM cart WHERE user_id = ? RETURNING product_id, quantity", (user["id"],)).fetchall()
        if not items:
            raise HTTPException(409, "Your cart is empty.")
        create_purchase(db, user, [(i["product_id"], i["quantity"]) for i in items])
    return {}


@router.post("/cart/{product_id}")
def add_to_cart(product_id: str, user=Depends(require_user)):
    """Add one. If it is already in the cart, its quantity stays as it is."""
    with database() as db:
        find_product(db, product_id)
        db.execute("INSERT OR IGNORE INTO cart VALUES (?, ?, 1, ?)", (user["id"], product_id, time.time()))
    return {}


class Quantity(BaseModel):
    quantity: int = Field(ge=1, le=20)


@router.put("/cart/{product_id}")
def change_quantity(product_id: str, change: Quantity, user=Depends(require_user)):
    with database() as db:
        db.execute("UPDATE cart SET quantity = ? WHERE user_id = ? AND product_id = ?", (change.quantity, user["id"], product_id))
    return {}


@router.delete("/cart/{product_id}")
def remove_from_cart(product_id: str, user=Depends(require_user)):
    with database() as db:
        db.execute("DELETE FROM cart WHERE user_id = ? AND product_id = ?", (user["id"], product_id))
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
            " WHERE user_id = ? AND status = 'waiting' GROUP BY purchases.id HAVING COUNT(*) = 1 AND MAX(product_id) = ?",
            (user["id"], new.product_id),
        ).fetchone()
        if not waiting:
            create_purchase(db, user, [(new.product_id, 1)])
    return {}


def create_purchase(db, user, items):
    # Prices come from our database, so nobody can change them in their browser.
    lines = []
    for product_id, quantity in items:
        product = find_product(db, product_id)
        if product["in_stock"] == 0:
            raise HTTPException(409, f"Out of stock: {product['name'][:70]}. Move it to your watchlist first.")
        lines.append((product_id, quantity, round(product["price"] * 100)))
    subtotal = sum(quantity * price for _, quantity, price in lines)
    tax = int(subtotal * TAX_RATE + 0.5)
    purchase_id = db.execute(
        "INSERT INTO purchases (user_id, tax, total, status, updated_at) VALUES (?, ?, ?, 'waiting', ?)",
        (user["id"], tax, subtotal + tax, time.time()),
    ).lastrowid
    db.executemany("INSERT INTO purchase_items VALUES (?, ?, ?, ?)", [(purchase_id, *line) for line in lines])


def get_items(db, purchase_id):
    return db.execute(
        "SELECT name, store, link, image, quantity, purchase_items.price FROM purchase_items"
        " JOIN products ON products.id = product_id WHERE purchase_id = ?",
        (purchase_id,),
    ).fetchall()


def purchase_name(db, purchase_id):
    items = get_items(db, purchase_id)
    more = f" and {len(items) - 1} more" if len(items) > 1 else ""
    return items[0]["name"][:70] + more


def get_events(db, purchase_id):
    return [
        dict(row)
        for row in db.execute(
            "SELECT number, status, message, place, time * 1000 AS time FROM delivery_events WHERE purchase_id = ? ORDER BY number DESC",
            (purchase_id,),
        )
    ]


def get_purchases(db, user):
    rows = db.execute("SELECT * FROM purchases WHERE user_id = ? ORDER BY updated_at DESC", (user["id"],)).fetchall()
    return [
        {
            "id": row["id"],
            "items": [{**dict(item), "price": item["price"] / 100} for item in get_items(db, row["id"])],
            "tax": row["tax"] / 100,
            "total": row["total"] / 100,
            "status": row["status"],
            "card": row["card"],
            "date": row["updated_at"] * 1000,
            "deliveryStatus": row["delivery_status"],
            "trackingNumber": row["tracking_number"],
            "events": get_events(db, row["id"]),
        }
        for row in rows
    ]


def spent_this_month(db, user):
    now = time.localtime()
    month_start = time.mktime((now.tm_year, now.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    return db.execute(
        "SELECT COALESCE(SUM(total), 0) FROM purchases WHERE user_id = ? AND status = 'paid' AND updated_at >= ?",
        (user["id"], month_start),
    ).fetchone()[0]


def change_status(user, purchase_id, old, new):
    """Move a purchase on, only if it is still in the old status."""
    with database() as db:
        changed = db.execute(
            "UPDATE purchases SET status = ?, updated_at = ? WHERE id = ? AND user_id = ? AND status = ?",
            (new, time.time(), purchase_id, user["id"], old),
        ).rowcount
        if not changed:
            raise HTTPException(409, "This purchase is no longer waiting for approval.")
        return db.execute("SELECT * FROM purchases WHERE id = ?", (purchase_id,)).fetchone()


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
    purchase = change_status(user, purchase_id, "waiting", "paying")
    try:
        check_limits(user, purchase)
        payment_id = await payments.charge(user, purchase, payment.card_id)
    except payments.CardDeclined as error:
        # A clear "no": the next try is a new attempt.
        back_to_waiting(purchase_id, next_attempt=1)
        raise HTTPException(402, str(error))
    except BaseException:
        # We can't be sure what happened: keep the attempt number, so that
        # trying again can never charge twice.
        back_to_waiting(purchase_id, next_attempt=0)
        raise

    with database() as db:
        db.execute(
            # Next, orders.place_orders picks it up and sends it to the store.
            "UPDATE purchases SET status = 'paid', card = ?, payment_id = ?, scenario = ?, updated_at = ? WHERE id = ?",
            (card["name"], payment_id, payment.scenario, time.time(), purchase_id),
        )
        text = f"Test payment of ${purchase['total'] / 100:,.2f} complete: {purchase_name(db, purchase_id)}"
        notify(db, user["id"], "payment", text, "Purchases")
    return {}


def back_to_waiting(purchase_id, next_attempt):
    with database() as db:
        db.execute("UPDATE purchases SET status = 'waiting', attempt = attempt + ? WHERE id = ?", (next_attempt, purchase_id))


def check_limits(user, purchase):
    settings = json.loads(user["settings"])
    total = purchase["total"]
    with database() as db:
        spent = spent_this_month(db, user)
    if total > settings["maxPerPurchase"] * 100:
        raise HTTPException(400, "This is above your limit per purchase.")
    if spent + total > settings["monthlyBudget"] * 100:
        raise HTTPException(400, "This would go over your monthly budget.")
