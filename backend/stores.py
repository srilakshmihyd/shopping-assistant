"""Finds products, and rechecks single products, through SerpApi."""

import asyncio
import re
import time

import httpx
from fastapi import HTTPException

from config import get_setting
from db import database
from notify import notify

SERPAPI_URL = "https://serpapi.com/search"
RESULTS_PER_SOURCE = 8


async def ask_serpapi(params):
    key = get_setting("SERPAPI_KEY")
    if not key:
        raise HTTPException(503, "Live search needs a free SerpApi key. Add it to backend/.env.")
    async with httpx.AsyncClient(timeout=30) as client:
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
    answers = await asyncio.gather(*(SOURCES[n](q, budget) for n in names), return_exceptions=True)

    found, failed = {}, []
    for name, answer in zip(names, answers):
        if isinstance(answer, HTTPException):
            raise answer
        if isinstance(answer, Exception):
            # Log only the type: the full message can contain the key.
            print(f"{name} search failed: {type(answer).__name__}")
            failed.append(name)
            continue
        # Skip items we can't compare or link to.
        good = [p for p in answer if p["name"] and p["price"] and (p["link"] or "").startswith("https://")]
        found.update({p["id"]: {**p, "in_stock": None} for p in good[:RESULTS_PER_SOURCE]})
    if len(failed) == len(names):
        raise HTTPException(502, "The stores did not answer. Please try again.")

    with database() as db:
        saved = [save_product(db, p) for p in found.values()]
    return {"products": saved, "failed": failed}


# Saving. Every new price passes through here, so watchers always hear about changes.


def save_product(db, new):
    old = db.execute("SELECT * FROM products WHERE id = ?", (new["id"],)).fetchone()
    now = time.time()
    row = {**new, "checked_at": now, "next_check_at": now + float(get_setting("CHECK_HOURS", 24)) * 3600}
    db.execute(
        "INSERT INTO products VALUES (:id, :name, :store, :link, :image, :delivery, :price, :in_stock,"
        " :page_token, :checked_at, :next_check_at)"
        " ON CONFLICT (id) DO UPDATE SET name = :name, store = :store, link = :link, image = :image,"
        " delivery = :delivery, price = :price, in_stock = COALESCE(:in_stock, in_stock),"
        " page_token = COALESCE(:page_token, page_token), checked_at = :checked_at, next_check_at = :next_check_at",
        row,
    )
    if old and old["store"] == new["store"]:
        watchers = db.execute("SELECT user_id FROM watchlist WHERE product_id = ?", (new["id"],)).fetchall()
        for (user_id,) in watchers:
            label = f"{new['name'][:70]} at {new['store']}"
            if new["price"] < old["price"]:
                notify(db, user_id, "price", f"Price drop to ${new['price']:,.2f} (was ${old['price']:,.2f}): {label}", "Watchlist")
            if old["in_stock"] == 0 and new["in_stock"]:
                notify(db, user_id, "restock", f"Back in stock for ${new['price']:,.2f}: {label}", "Watchlist")
    return public_product(db.execute("SELECT * FROM products WHERE id = ?", (new["id"],)).fetchone())


def find_product(db, product_id):
    product = db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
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


async def recheck(product_id):
    with database() as db:
        product = dict(db.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone())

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
    with database() as db:
        save_product(db, product)
