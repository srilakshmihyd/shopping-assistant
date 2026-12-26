"""Stand-ins for the two outside companies: SerpApi (search) and Stripe (payments).
As slow as the real ones, but free and without limits."""

import asyncio
import hashlib
import random

from fastapi import FastAPI, Header

app = FastAPI()


@app.get("/search")
async def search(engine: str, k: str = "", q: str = ""):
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
    await asyncio.sleep(random.uniform(0.1, 0.3))
    card = {"brand": "visa", "last4": "4242", "exp_month": 12, "exp_year": 2030}
    return {"data": [{"id": "pm_pretend", "card": card}]}


@app.post("/v1/payment_intents")
async def pay(idempotency_key: str = Header()):
    await asyncio.sleep(random.uniform(0.5, 1.0))
    # Like Stripe: asking twice with the same key gives the same payment.
    return {"id": "pi_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:24], "status": "succeeded"}
