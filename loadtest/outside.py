"""Stand-ins for the two outside companies: SerpApi (search) and Stripe (payments).
As slow as the real ones, but free and without limits.

The chaos test can break them (/control) and look into their cash book (/book)."""

import asyncio
import hashlib
import random
import secrets
import time
from urllib.parse import parse_qs

from fastapi import FastAPI, Header, HTTPException, Request, Response

app = FastAPI()

mode = {"stripe": "ok", "search": "ok"}  # or "down". Stripe can also be "lost": it takes the money, but its answer never arrives
opened = time.time()
book_name = secrets.token_hex(4)  # another name means: we restarted, and the old book is gone
charges = {}  # idempotency key -> the payment
refunds = {}  # idempotency key -> the payment that was given back


@app.post("/control")
def control(stripe: str = "ok", search: str = "ok"):
    mode.update(stripe=stripe, search=search)
    return mode


@app.get("/book")
def book():
    return {"name": book_name, "opened": opened, "charges": list(charges.values()), "refunds": list(refunds.values())}


async def form(request):
    return {name: values[0] for name, values in parse_qs((await request.body()).decode()).items()}


def fail_if_down(service):
    if mode[service] == "down":
        raise HTTPException(503, "Out of order")


@app.get("/search")
async def search(engine: str, k: str = "", q: str = ""):
    fail_if_down("search")
    words = k or q
    amazon = engine == "amazon"
    # Our trace showed 2.5 seconds for Amazon and 2 for Google.
    await asyncio.sleep(random.uniform(2.2, 2.6) if amazon else random.uniform(1.8, 2.2))
    items = [
        {
            "asin": f"{words}-{i}".replace(" ", "-"),
            "product_id": f"{words}-{i}".replace(" ", "-"),
            "title": f"Pretend {words} {i}",
            "link": "https://example.com/product",
            "product_link": "https://example.com/product",
            "source": "Pretend store",
            "extracted_price": 20.0 + i * 5,
        }
        for i in range(8)
    ]
    return {"organic_results" if amazon else "shopping_results": items}


@app.get("/v1/customers/{customer}/payment_methods")
async def cards(customer: str):
    fail_if_down("stripe")
    await asyncio.sleep(random.uniform(0.1, 0.3))
    card = {"brand": "visa", "last4": "4242", "exp_month": 12, "exp_year": 2030}
    return {"data": [{"id": "pm_pretend", "card": card}]}


@app.post("/v1/payment_intents")
async def pay(request: Request, idempotency_key: str = Header()):
    fail_if_down("stripe")
    data = await form(request)
    await asyncio.sleep(random.uniform(0.5, 1.0))
    # Like Stripe: asking twice with the same key gives the same payment.
    payment = charges.setdefault(idempotency_key, {
        # With the name of the book: after a new start, purchase 2001 is another purchase than before.
        "id": "pi_" + hashlib.sha256(f"{book_name} {idempotency_key}".encode()).hexdigest()[:24],
        "purchase": int(data.get("metadata[purchase_id]", 0)),
        "amount": int(data.get("amount", 0)),
        "customer": data.get("customer"),
        "asked": 0,
    })
    payment["asked"] += 1
    if mode["stripe"] == "lost":
        return Response(headers={"Content-Length": "99"})  # promises an answer, and then the line goes dead
    return {"id": payment["id"], "status": "succeeded"}


@app.get("/v1/payment_intents")
def payments(customer: str):
    fail_if_down("stripe")
    mine = [c for c in charges.values() if c["customer"] == customer]
    return {"data": [{"id": c["id"], "status": "succeeded", "metadata": {"purchase_id": str(c["purchase"])}} for c in mine]}


@app.post("/v1/refunds")
async def give_back(request: Request, idempotency_key: str = Header()):
    fail_if_down("stripe")
    refunds[idempotency_key] = (await form(request)).get("payment_intent")
    return {"status": "succeeded"}
