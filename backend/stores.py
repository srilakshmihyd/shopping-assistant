"""Finds products, and rechecks single products, through SerpApi."""

import asyncio
import re
import time

from fastapi import HTTPException
from prometheus_client import Counter

import cache
import limits
from config import get_setting
from db import database, reading
from notify import notify
from web import web_client

SEARCHES = Counter("shop_searches", "Searches, and where the answer came from", ["source"])  # for the dashboard
# The load test points this at a pretend search service instead.
SERPAPI_URL = get_setting("SERPAPI_URL", "https://serpapi.com/search")
RESULTS_PER_SOURCE = 8
REMEMBER_SECONDS = 24 * 3600  # reuse the answer to the same search for a day, to save SerpApi calls


async def ask_serpapi(params):
    key = get_setting("SERPAPI_KEY")
    if not key:
        raise HTTPException(503, "Live search needs a free SerpApi key. Add it to backend/.env.")
    if not await asyncio.to_thread(limits.allow_serpapi_call):
        raise HTTPException(503, "Our searches for today are used up. Popular searches may still work.")
    async with web_client(timeout=30) as client:
        response = await client.get(SERPAPI_URL, params={**params, "api_key": key})
    if response.status_code == 401:
        raise HTTPException(503, "The SerpApi key was not accepted. Check it in backend/.env.")
    if response.status_code == 429:
        raise HTTPException(503, "The SerpApi search limit has been reached. Try again later.")
    response.raise_for_status()
    return response.json()


# Searching. Each source has its own questions and answers, turned into one shape.


async def search_amazon(q, budget):
    data = await ask_serpapi({"engine": "amazon", "k": q, "amazon_domain": "amazon.com"})
    return [
        {
            "id": f"amazon-{item['asin']}",
            "name": item.get("title"),
            "store": "Amazon",
            "link": item.get("link_clean") or item.get("link"),
            "image": item.get("thumbnail"),
            "delivery": ", ".join(item.get("delivery") or []),
            "price": item.get("extracted_price"),
            "page_token": None,
        }
        for item in data.get("organic_results", [])
        if item.get("asin")
    ]


async def search_google(q, budget):
    data = await ask_serpapi({"engine": "google_shopping", "q": q, "gl": "us", "hl": "en", "max_price": budget})
    return [
        {
            "id": f"google-{item['product_id']}",
            "name": item.get("title"),
            "store": item.get("source") or "Unknown store",
            "link": item.get("product_link"),
            "image": item.get("thumbnail"),
            "delivery": item.get("delivery") or "",
            "price": item.get("extracted_price"),
            "page_token": item.get("immersive_product_page_token"),
        }
        for item in data.get("shopping_results", [])
        if item.get("product_id")
    ]


SOURCES = {"Amazon": search_amazon, "Google Shopping": search_google}


async def search_all(names, q, budget):
    # Ask every source at the same time. One failing must not hide the others.
    answers = await asyncio.gather(*(search_once(n, q, budget) for n in names), return_exceptions=True)

    found, failed = {}, []
    for name, answer in zip(names, answers):
        if isinstance(answer, HTTPException):
            raise answer
        if isinstance(answer, Exception):
            # Log only the type: the full message can contain the key.
            print(f"{name} search failed: {type(answer).__name__}")
            failed.append(name)
            continue
        found.update({row["id"]: public_product(row) for row in answer})
    if len(failed) == len(names):
        raise HTTPException(502, "The stores did not answer. Please try again.")
    return {"products": list(found.values()), "failed": failed}


running = {}  # searches that this pod is doing right now


async def search_once(source, q, budget):
    """If several customers search for the same thing at the same moment, ask only once."""
    words = " ".join(q.lower().split())  # "Yoga  Mat" and "yoga mat" are the same search
    # Amazon's answer does not depend on the budget, so it can be reused for any budget.
    price = "any" if source == "Amazon" else budget
    name = f"search:{get_setting('DB_NAME', 'shop')}:{source}:{price}:{words}"
    if name not in running:
        running[name] = asyncio.create_task(search_source(name, source, q, budget))
        running[name].add_done_callback(lambda _: running.pop(name))
    return await asyncio.shield(running[name])


async def search_source(name, source, q, budget):
    # Redis remembers only which products were found. The products themselves come
    # from the database, so everyone always sees the newest price we know.
    ids = await cache.recall(name)
    if ids:
        rows = await asyncio.to_thread(read_products, ids)
        if len(rows) == len(ids):
            SEARCHES.labels("memory").inc()
            return rows

    SEARCHES.labels("store").inc()
    products = await SOURCES[source](q, budget)
    # Skip items we can't compare or link to.
    good = [p for p in products if p["name"] and p["price"] and (p["link"] or "").startswith("https://")]
    unique = {p["id"]: {**p, "in_stock": None} for p in good[:RESULTS_PER_SOURCE]}
    if not unique:
        return []  # not remembered, so the next customer tries again
    rows = await asyncio.to_thread(save_products, list(unique.values()))
    await cache.remember(name, list(unique), REMEMBER_SECONDS)
    return rows


def read_products(ids):
    with reading() as db:
        return db.execute("SELECT * FROM products WHERE id = ANY(%s)", (ids,)).fetchall()


# Saving. Every new price passes through here, so watchers always hear about changes.


def save_products(products):
    """Save all products together: a few big questions instead of many small ones."""
    now = time.time()
    next_check = now + float(get_setting("CHECK_HOURS", 24)) * 3600
    # Always the same order, so two searches at once can't block each other.
    products = sorted(products, key=lambda p: p["id"])
    ids = [p["id"] for p in products]

    with database() as db:
        # FOR UPDATE makes other copies wait, so a price drop is noticed only once.
        rows = db.execute("SELECT * FROM products WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (ids,)).fetchall()
        before = {row["id"]: row for row in rows}
        db.cursor().executemany(
            "INSERT INTO products VALUES (%(id)s, %(name)s, %(store)s, %(link)s, %(image)s, %(delivery)s, %(price)s,"
            " %(in_stock)s, %(page_token)s, %(checked_at)s, %(next_check_at)s)"
            " ON CONFLICT (id) DO UPDATE SET name = excluded.name, store = excluded.store, link = excluded.link,"
            " image = excluded.image, delivery = excluded.delivery, price = excluded.price,"
            " in_stock = COALESCE(excluded.in_stock, products.in_stock),"
            " page_token = COALESCE(excluded.page_token, products.page_token),"
            " checked_at = excluded.checked_at, next_check_at = excluded.next_check_at",
            [{**p, "checked_at": now, "next_check_at": next_check} for p in products],
        )
        for product in products:
            old = before.get(product["id"])
            if old and old["store"] == product["store"]:
                tell_watchers(db, old, product)
        return db.execute("SELECT * FROM products WHERE id = ANY(%s)", (ids,)).fetchall()


def tell_watchers(db, old, new):
    cheaper = new["price"] < old["price"]
    restocked = old["in_stock"] == 0 and new["in_stock"]
    if not cheaper and not restocked:
        return
    label = f"{new['name'][:70]} at {new['store']}"
    for watcher in db.execute("SELECT user_id FROM watchlist WHERE product_id = %s", (new["id"],)).fetchall():
        if cheaper:
            text = f"Price drop to ${new['price']:,.2f} (was ${old['price']:,.2f}): {label}"
            notify(db, watcher["user_id"], "price", text, "Watchlist")
        if restocked:
            notify(db, watcher["user_id"], "restock", f"Back in stock for ${new['price']:,.2f}: {label}", "Watchlist")


def find_product(db, product_id):
    product = db.execute("SELECT * FROM products WHERE id = %s", (product_id,)).fetchone()
    if not product:
        raise HTTPException(404, "Product not found. Search for it again.")
    return product


def public_product(row):
    """The parts of a product that the website needs."""
    return {
        "id": row["id"],
        "name": row["name"],
        "store": row["store"],
        "link": row["link"],
        "image": row["image"],
        "delivery": row["delivery"],
        "price": row["price"],
        "inStock": None if row["in_stock"] is None else bool(row["in_stock"]),
        "checkedAt": row["checked_at"] * 1000,  # JavaScript counts milliseconds
    }


# Rechecking one product. Each recheck uses one SerpApi search.


def read_stock(text):
    if re.search(r"out of stock|unavailable", text or "", re.I):
        return 0
    if re.search(r"in stock|left", text or "", re.I):
        return 1
    return None


def read_product(product_id):
    with reading() as db:
        return find_product(db, product_id)


async def recheck(product_id):
    product = await asyncio.to_thread(read_product, product_id)

    if product["store"] == "Amazon" and product_id.startswith("amazon-"):
        data = await ask_serpapi({"engine": "amazon_product", "asin": product_id.removeprefix("amazon-")})
        item = data.get("product_results") or {}
        stock = read_stock(item.get("stock"))
    else:
        if not product["page_token"]:
            raise HTTPException(409, "This product can't be rechecked. Search for it again.")
        data = await ask_serpapi({"engine": "google_immersive_product", "page_token": product["page_token"], "more_stores": "1"})
        stores = (data.get("product_results") or {}).get("stores") or []
        item = next((s for s in stores if s.get("name") == product["store"]), {})
        stock = read_stock(" ".join(item.get("details_and_offers") or []))
        if (item.get("link") or "").startswith("https://"):
            product["link"] = item["link"]  # goes straight to the store

    if not item.get("extracted_price") and stock is None:
        raise HTTPException(502, "The store gave no price for this product just now.")
    product["price"] = item.get("extracted_price") or product["price"]
    product["in_stock"] = stock
    await asyncio.to_thread(save_products, [product])
