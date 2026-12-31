"""Stand-ins for the outside companies: SerpApi (search), Stripe (payments) and OpenRouter (AI models).
As slow as the real ones, but free and without limits.

The chaos test can break them (/control) and look into their cash book (/book)."""

import asyncio
import hashlib
import json
import random
import re
import secrets
import time
from urllib.parse import parse_qs

from fastapi import FastAPI, Header, HTTPException, Request, Response

app = FastAPI()

mode = {"stripe": "ok", "search": "ok", "models": "ok"}  # or "down". Models can also be "busy": every fourth call fails. Stripe can also be "lost": it takes the money, but its answer never arrives
opened = time.time()
book_name = secrets.token_hex(4)  # another name means: we restarted, and the old book is gone
charges = {}  # idempotency key -> the payment
refunds = {}  # idempotency key -> what was given back


@app.post("/control")
def control(stripe: str = "ok", search: str = "ok", models: str = "ok"):
    mode.update(stripe=stripe, search=search, models=models)
    return mode


@app.get("/book")
def book():
    whole = [refund["payment"] for refund in refunds.values() if not refund["amount"]]
    parts = [refund for refund in refunds.values() if refund["amount"]]  # these come from disputes
    return {"name": book_name, "opened": opened, "charges": list(charges.values()), "refunds": whole, "parts": parts}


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
    data = await form(request)
    await asyncio.sleep(random.uniform(0.3, 0.8))
    refunds.setdefault(idempotency_key, {"payment": data.get("payment_intent"), "amount": int(data.get("amount", 0)), "name": data.get("metadata[name]")})
    return {"status": "succeeded"}


@app.get("/v1/refunds")
def refunds_of(payment_intent: str):
    fail_if_down("stripe")
    return {"data": [{"metadata": {"name": r["name"]}} for r in refunds.values() if r["payment"] == payment_intent]}


# The AI models. They don't think: they know the few sentences of our pretend customers (disputes.py).


async def think(shortest, longest):
    if mode["models"] == "down" or (mode["models"] == "busy" and random.random() < 0.25):
        raise HTTPException(429 if mode["models"] == "busy" else 503, "Too many people are asking")
    await asyncio.sleep(random.uniform(shortest, longest))


def say(content=None, tool=None, values=None):
    message = {"role": "assistant", "content": content}
    if tool:
        message["tool_calls"] = [{"id": secrets.token_hex(4), "type": "function", "function": {"name": tool, "arguments": json.dumps(values)}}]
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 1100, "completion_tokens": 300}}


@app.post("/v1/chat/completions")
async def chat(request: Request):
    messages = (await request.json())["messages"]
    task, last = messages[0]["content"], messages[-1]
    if task.startswith("You read documents"):  # Qwen, looking at a receipt
        await think(1.2, 1.8)
        text = last["content"][0]["text"]
        total, day = re.search(r"TOTAL\W*([\d.]+)", text), re.search(r"(\d\d)/(\d\d)/(\d{4})", text)
        return say(json.dumps({"merchant": "Pretend store" if "Pretend" in text else None, "date": f"{day[3]}-{day[1]}-{day[2]}" if day else None,
                               "total": float(total[1]) if total else None, "items": [], "orders_to_ai": []}))
    if task.startswith("You read messages"):  # GPT-OSS, understanding a customer
        await think(1, 2.5)
        text = json.loads(re.search(r"The customer's new message: (.*)\n\nFill in", last["content"], re.S)[1])
        payment = re.search(r"Pretend store, (\d\d)/(\d\d)/(\d{4}), \$([\d.]+)", text)
        if payment:
            return say(json.dumps({"kind": "payment", "merchant": "Pretend store", "date": f"{payment[3]}-{payment[1]}-{payment[2]}", "amount": float(payment[4])}))
        return say(json.dumps({"kind": "past" if "last dispute" in text else "question", "question": text}))
    # GPT-OSS, working out an answer: first it searches, then it answers with what it found
    await think(1, 2.5)
    if last["role"] != "tool":
        if "last dispute" in last["content"]:
            return say(tool="past_disputes", values={"question": "the last dispute"})
        return say(tool="search_policy", values={"question": "How long do refunds take?"})
    found = json.loads(last["content"])
    if "disputes" in found:  # the memory
        status = found["disputes"][0]["status"] if found["disputes"] else None
        return say(tool="give_answer", values={"answer": f"Your last dispute is {status}." if status else None, "rules": [], "customer_data": True})
    rules = found.get("rules", [])
    return say(tool="give_answer", values={"answer": "It takes some days." if rules else None, "rules": [rule["id"] for rule in rules[:1]], "customer_data": False})


@app.post("/v1/embeddings")
async def embeddings(request: Request):
    texts = (await request.json())["input"]
    await think(0.2, 0.4)
    # Always the same numbers for the same text
    numbers = lambda text: [random.Random(text).random() for _ in range(1)] + [random.Random(f"{text}{n}").random() for n in range(1023)]
    return {"data": [{"index": at, "embedding": numbers(text)} for at, text in enumerate(texts)], "usage": {"prompt_tokens": 30}}


@app.post("/v1/rerank")
async def rerank(request: Request):
    documents = (await request.json())["documents"]
    await think(0.2, 0.5)
    return {"results": [{"index": at, "relevance_score": 0.9 - at / 100} for at in range(len(documents))]}
