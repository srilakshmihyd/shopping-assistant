"""The backend's front door: every address the website can call."""

import asyncio
import json
import time
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

import accounts
import chat
import desk
import events
import metrics
import orders
import payments
import purchases
import stores
import telemetry
from accounts import find_user, require_user
from db import create_tables, database, reading
from limits import limit_searches
from memory import create_checkpoint_tables
from stores import find_product


@asynccontextmanager
async def lifespan(app):
    create_tables()
    create_checkpoint_tables()
    metrics.start()
    listening = asyncio.create_task(events.listen_forever())
    yield
    listening.cancel()


app = FastAPI(lifespan=lifespan)
app.include_router(accounts.router)
app.include_router(purchases.router)
app.include_router(orders.router)
app.include_router(events.router)
app.include_router(chat.router)
app.include_router(desk.router)
telemetry.start(app)
app.add_middleware(metrics.Measure)


@app.get("/api/health")
def health():
    """Google asks this every few seconds to know that we are running."""
    return {}


# Everything the website shows for a user


@app.get("/api/state")
def get_state(user=Depends(find_user)):
    if not user:
        return {"user": None, "settings": accounts.DEFAULT_SETTINGS, "cart": [], "watchlist": [], "purchases": [], "notifications": [], "spent": 0}
    with reading() as db:
        watchlist = db.execute(
            "SELECT products.* FROM products JOIN watchlist ON product_id = products.id WHERE user_id = %s ORDER BY added_at DESC",
            (user["id"],),
        ).fetchall()
        notifications = db.execute(
            "SELECT id, text, page, created_at * 1000 AS time FROM notifications WHERE user_id = %s ORDER BY id DESC LIMIT 20",
            (user["id"],),
        ).fetchall()
        cart = purchases.get_cart(db, user)
        user_purchases = purchases.get_purchases(db, user)
        spent = purchases.spent_this_month(db, user)
    return {
        "user": {"email": user["email"], "isAgent": desk.is_agent(user)},
        "settings": json.loads(user["settings"]),
        "cart": cart,
        "watchlist": [stores.public_product(p) for p in watchlist],
        "purchases": user_purchases,
        "notifications": notifications,
        "spent": spent / 100,
    }


class Notify(BaseModel):
    price: bool
    restock: bool
    payment: bool
    delivery: bool


class Settings(BaseModel):
    monthlyBudget: float = Field(ge=0, le=1_000_000)
    maxPerPurchase: float = Field(ge=0, le=1_000_000)
    sources: list[Literal["Amazon", "Google Shopping"]]
    hideOutOfStock: bool
    notify: Notify


@app.put("/api/settings")
def save_settings(settings: Settings, user=Depends(require_user)):
    with database() as db:
        db.execute("UPDATE users SET settings = %s WHERE id = %s", (settings.model_dump_json(), user["id"]))
    return {}


# Searching


@app.get("/api/search", dependencies=[Depends(limit_searches)])
async def search(
    q: str = Query(min_length=1, max_length=100),
    budget: int = Query(gt=0),
    source: list[str] = Query(default=list(stores.SOURCES)),
):
    names = [s for s in stores.SOURCES if s in source]
    if not names:
        raise HTTPException(400, "Choose at least one place to search in Settings.")
    return await stores.search_all(names, q, budget)


# Watchlist


@app.post("/api/watchlist/{product_id}")
def watch(product_id: str, user=Depends(require_user)):
    with database() as db:
        find_product(db, product_id)
        db.execute("INSERT INTO watchlist VALUES (%s, %s, %s) ON CONFLICT DO NOTHING", (user["id"], product_id, time.time()))
    return {}


@app.delete("/api/watchlist/{product_id}")
def stop_watching(product_id: str, user=Depends(require_user)):
    with database() as db:
        db.execute("DELETE FROM watchlist WHERE user_id = %s AND product_id = %s", (user["id"], product_id))
    return {}


def is_watching(user, product_id):
    with reading() as db:
        return db.execute("SELECT 1 FROM watchlist WHERE user_id = %s AND product_id = %s", (user["id"], product_id)).fetchone()


@app.post("/api/watchlist/{product_id}/check")
async def check_now(product_id: str, user=Depends(require_user)):
    if not await asyncio.to_thread(is_watching, user, product_id):
        raise HTTPException(404, "This product is not in your watchlist.")
    try:
        await stores.recheck(product_id)
    except HTTPException:
        raise
    except Exception as error:
        print(f"Recheck failed: {type(error).__name__}")
        raise HTTPException(502, "The store did not answer. Please try again.")
    return {}


# Cards


class CardPage(BaseModel):
    return_page: Literal["settings", "purchases"]


@app.get("/api/cards")
async def cards(user=Depends(require_user)):
    return {"cards": await payments.list_cards(user)}


@app.post("/api/cards")
async def add_card(page: CardPage, user=Depends(require_user)):
    return {"url": await payments.card_page(user, page.return_page)}


@app.delete("/api/cards/{card_id}")
async def delete_card(card_id: str, user=Depends(require_user)):
    await payments.remove_card(user, card_id)
    return {}
