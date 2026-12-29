"""Saved cards and payments, through Stripe's test mode (sandbox).

Card numbers are typed on Stripe's own page. We only ever see "Visa, 4242".
"""

import asyncio

import httpx
from fastapi import HTTPException

from config import get_setting
from db import database
from web import web_client

# The load test points this at a stand-in, because Stripe does not allow load tests.
STRIPE_URL = get_setting("STRIPE_URL", "https://api.stripe.com/v1")


class CardDeclined(Exception):
    """Stripe clearly said no, so no money was taken."""


async def ask_stripe(method, path, data=None, params=None, idempotency_key=None):
    key = get_setting("STRIPE_SECRET_KEY")
    if not key:
        raise HTTPException(503, "Payments need a Stripe test key. Add it to backend/.env.")
    if not key.startswith(("sk_test_", "rk_test_")):
        # A real payment would take money without ordering anything.
        raise HTTPException(503, "Use a Stripe test key. It starts with sk_test_.")

    headers = {"Stripe-Version": "2025-02-24.acacia"}
    if idempotency_key:
        # Stripe charges only once for the same key, even if we ask twice.
        headers["Idempotency-Key"] = idempotency_key
    try:
        async with web_client(timeout=30) as client:
            response = await client.request(
                method, STRIPE_URL + path, data=data, params=params, headers=headers, auth=(key, "")
            )
    except httpx.HTTPError:
        raise HTTPException(502, "Stripe did not answer. Try again with the same card. You won't be charged twice.")

    if response.status_code == 401:
        raise HTTPException(503, "The Stripe key was not accepted. Check it in backend/.env.")
    if response.status_code == 402:
        error = response.json()["error"]
        if error.get("code") == "authentication_required":
            raise CardDeclined("Your bank wants to confirm this payment, which this site can't do yet. Use another card.")
        raise CardDeclined(error.get("message", "The card was declined."))
    if response.is_error and "charge_already_refunded" in response.text:
        return {}  # someone refunded it in the Stripe dashboard
    if response.is_error:
        print(f"Stripe refused {path.split('/')[1]}: {response.status_code}")
        raise HTTPException(502, "Stripe could not do this. Please try again.")
    return response.json()


async def get_customer(user):
    """Each of our users gets one Stripe customer, which holds their cards."""
    if user["stripe_customer"]:
        return user["stripe_customer"]
    customer = await ask_stripe(
        "POST", "/customers", {"email": user["email"]}, idempotency_key=f"customer-{user['email']}"
    )
    await asyncio.to_thread(save_customer, user["id"], customer["id"])
    return customer["id"]


def save_customer(user_id, customer_id):
    with database() as db:
        db.execute("UPDATE users SET stripe_customer = %s WHERE id = %s", (customer_id, user_id))


async def card_page(user, return_page):
    """The address of Stripe's page for saving a card."""
    site = get_setting("SITE_URL", "http://localhost:5173")
    session = await ask_stripe("POST", "/checkout/sessions", {
        "mode": "setup",
        "currency": "usd",
        "customer": await get_customer(user),
        "payment_method_types[]": "card",
        "success_url": f"{site}/#{return_page}",
        "cancel_url": f"{site}/#{return_page}",
    })
    return session["url"]


async def list_cards(user):
    if not user["stripe_customer"]:
        return []
    data = await ask_stripe("GET", f"/customers/{user['stripe_customer']}/payment_methods", params={"type": "card"})
    return [
        {
            "id": m["id"],
            "name": f"{m['card']['brand'].capitalize()} ending in {m['card']['last4']}",
            "expiry": f"{m['card']['exp_month']:02}/{m['card']['exp_year'] % 100:02}",
        }
        for m in data["data"]
    ]


async def own_card(user, card_id):
    """Find a card, but only among this user's own cards."""
    card = next((c for c in await list_cards(user) if c["id"] == card_id), None)
    if not card:
        raise HTTPException(404, "That card is not saved in your account.")
    return card


async def remove_card(user, card_id):
    await own_card(user, card_id)
    await ask_stripe("POST", f"/payment_methods/{card_id}/detach")


async def charge(user, purchase, card_id):
    payment = await ask_stripe(
        "POST",
        "/payment_intents",
        {
            "amount": purchase["total"],
            "currency": "usd",
            "customer": user["stripe_customer"],
            "payment_method": card_id,
            "payment_method_types[]": "card",
            "confirm": "true",
            "error_on_requires_action": "true",
            "metadata[purchase_id]": purchase["id"],
        },
        idempotency_key=f"purchase-{user['stripe_customer']}-{purchase['id']}-{purchase['attempt']}",
    )
    if payment["status"] != "succeeded":
        raise HTTPException(502, "Stripe has not confirmed this payment yet. Try again with the same card.")
    return payment["id"]


async def find_payment(customer, purchase_id, since):
    """Did Stripe take the money for this purchase? Its payment id, or None."""
    params = {"customer": customer, "created[gte]": int(since) - 300, "limit": 100}
    while True:
        page = await ask_stripe("GET", "/payment_intents", params=params)
        for payment in page["data"]:
            if payment["status"] == "succeeded" and payment["metadata"].get("purchase_id") == str(purchase_id):
                return payment["id"]
        if not page.get("has_more"):
            return None
        params["starting_after"] = page["data"][-1]["id"]


async def refund(payment_id):
    await ask_stripe("POST", "/refunds", {"payment_intent": payment_id}, idempotency_key=f"refund-{payment_id}")


async def refund_part(payment_id, cents, name):
    """Gives back a part of a payment, or all of it. "name" is our name for this refund."""
    # Stripe forgets our idempotency keys after some time. So first we look if this refund already exists.
    known = await ask_stripe("GET", "/refunds", params={"payment_intent": payment_id, "limit": 100})
    if any(refund.get("metadata", {}).get("name") == name for refund in known.get("data", [])):
        return
    data = {"payment_intent": payment_id, "amount": cents, "metadata[name]": name}
    await ask_stripe("POST", "/refunds", data, idempotency_key=f"refund-{name}")
