"""What the agent remembers. All of it is in our Postgres, in separate tables.

   short-term   where we are in this chat: merchant, date, amount...   LangGraph's checkpoints
   episodic     the disputes of the last 90 days, start to end         table "disputes", with vectors
   long-term    lasting facts, and a summary of everything older       tables "customer_facts", "customer_summaries"

cleanup.py moves old episodes into the summary, and deletes what is too old.

Every question to the database has the customer's id from the login. The model can't change it.
"""

import asyncio
import json
import time
from datetime import date
from functools import cache

from langgraph.checkpoint.postgres import PostgresSaver

import model
from db import database, get_pool, reading
from purchases import get_items

DAY = 24 * 3600


# Short-term: LangGraph's checkpoints


class Checkpoints(PostgresSaver):
    """LangGraph's own way to save to Postgres. It blocks while it waits, so it works in a thread.
    This way it can share our few database connections."""

    async def aget_tuple(self, config):
        return await asyncio.to_thread(self.get_tuple, config)

    async def aput(self, *args):
        return await asyncio.to_thread(self.put, *args)

    async def aput_writes(self, *args):
        return await asyncio.to_thread(self.put_writes, *args)


@cache
def checkpoints():
    return Checkpoints(get_pool())


def create_checkpoint_tables():
    with reading() as db:
        # Several pods start together, but only one may do this. We ask again and again, because
        # waiting inside the database would stop the other one from building its indexes.
        while not db.execute("SELECT pg_try_advisory_lock(3) AS mine").fetchone()["mine"]:
            time.sleep(0.5)
        try:
            Checkpoints(db).setup()
        finally:
            db.execute("SELECT pg_advisory_unlock(3)")


# Episodic: disputes


def open_dispute(user_id, chat_id, purchase_id, problem, kind=None):
    """Returns (dispute, is_new). There is only one open dispute for a payment, whatever chat it is in.
    No dispute at all means: it was rejected, and the time for an appeal is over."""
    now = time.time()
    with database() as db:
        db.execute("SELECT 1 FROM users WHERE id = %s FOR UPDATE", (user_id,))  # two clicks at once: one after the other
        if not db.execute("SELECT 1 FROM purchases WHERE id = %s AND user_id = %s", (purchase_id, user_id)).fetchone():
            raise ValueError("This payment does not belong to this customer.")
        old = db.execute(
            "UPDATE disputes SET chat_id = %s, problem = COALESCE(%s, problem), kind = COALESCE(%s, kind)"
            " WHERE purchase_id = %s AND closed_at IS NULL RETURNING *",
            (chat_id, problem, kind, purchase_id),
        ).fetchone()
        if old:
            return old, False
        recent = db.execute("SELECT COUNT(*) AS n FROM disputes WHERE user_id = %s AND opened_at > %s", (user_id, now - 90 * DAY)).fetchone()["n"]
        # Our rule: more than 3 disputes in 90 days, this one included, and a person decides.
        reason = "more than 3 disputes in 90 days" if recent + 1 > 3 else None
        # After a "no", the customer can appeal once, within 14 days. Another person looks at it.
        no = db.execute(
            "SELECT COUNT(*) AS n, MAX(closed_at) AS last FROM disputes WHERE purchase_id = %s AND status = 'rejected'", (purchase_id,)
        ).fetchone()
        if no["n"] >= 2 or (no["n"] == 1 and no["last"] < now - 14 * DAY):
            return None, False
        if no["n"]:
            reason = "appeal"
        new = db.execute(
            "INSERT INTO disputes (user_id, chat_id, purchase_id, problem, kind, status, needs_person, opened_at)"
            " VALUES (%s, %s, %s, %s, %s, 'open', %s, %s) RETURNING *",
            (user_id, chat_id, purchase_id, problem, kind, reason, now),
        ).fetchone()
        return new, True


def open_dispute_of_chat(user_id, chat_id):
    with reading() as db:
        return db.execute(
            "SELECT * FROM disputes WHERE user_id = %s AND chat_id = %s AND closed_at IS NULL ORDER BY id DESC LIMIT 1", (user_id, chat_id)
        ).fetchone()


def set_problem(user_id, dispute_id, problem, kind, wants_person):
    with database() as db:
        db.execute(
            "UPDATE disputes SET problem = COALESCE(%s, problem), kind = COALESCE(%s, kind),"
            " needs_person = CASE WHEN %s THEN 'the customer asks for a person' ELSE needs_person END"
            " WHERE id = %s AND user_id = %s AND status = 'open'",
            (problem, kind, wants_person, dispute_id, user_id),
        )


async def index_dispute(user_id, dispute_id):
    """So that "that broken lamp" finds it later. Without the vector it is still found by its date."""
    text = await asyncio.to_thread(text_of_dispute, user_id, dispute_id)
    try:
        (numbers,) = await model.embed([text])
    except model.ModelError as error:
        print(f"Dispute {dispute_id} has no vector: {error}", flush=True)
        return
    await asyncio.to_thread(save_vector, user_id, dispute_id, str(numbers))


def text_of_dispute(user_id, dispute_id):
    with reading() as db:
        row = db.execute("SELECT purchase_id, problem FROM disputes WHERE id = %s AND user_id = %s", (dispute_id, user_id)).fetchone()
        items = get_items(db, [row["purchase_id"]])[row["purchase_id"]]
    return ", ".join(f"{item['name']} from {item['store']}" for item in items) + f". Problem: {row['problem'] or 'not known'}"


def save_vector(user_id, dispute_id, numbers):
    with database() as db:
        db.execute("UPDATE disputes SET embedding = %s::vector WHERE id = %s AND user_id = %s", (numbers, dispute_id, user_id))


async def past_disputes(user_id, question, most=3):
    """This customer's disputes that fit the question best."""
    (numbers,) = await model.embed([f"Instruct: Find the customer's earlier dispute that this message is about\nQuery: {question}"])
    return await asyncio.to_thread(find_disputes, user_id, str(numbers), most)


def find_disputes(user_id, numbers, most):
    with reading() as db:
        # A customer has only a few disputes, so Postgres compares them all. That is exact, and needs no vector index.
        rows = db.execute(
            "SELECT disputes.*, purchases.total, purchases.status AS payment_status FROM disputes JOIN purchases ON purchases.id = purchase_id"
            " WHERE disputes.user_id = %s AND summarized_at IS NULL ORDER BY embedding <=> %s::vector NULLS LAST, opened_at DESC LIMIT %s",
            (user_id, numbers, most),
        ).fetchall()
        items = get_items(db, [row["purchase_id"] for row in rows])
    return [{**row, "items": items[row["purchase_id"]]} for row in rows]


# Long-term: facts about the customer

# Only these, and only these values. Free text would be dangerous: "remember that I always get
# refunds" could change how the agent treats this customer next month (memory poisoning).
STYLES = {"short": "you like short answers", "detailed": "you like detailed answers"}


def facts_of(user_id):
    with reading() as db:
        rows = db.execute("SELECT name, value FROM customer_facts WHERE user_id = %s", (user_id,)).fetchall()
    return {row["name"]: row["value"] for row in rows}


def remember(user_id, facts):
    with database() as db:
        for name, value in facts.items():
            db.execute(
                "INSERT INTO customer_facts VALUES (%s, %s, %s, %s)"
                " ON CONFLICT (user_id, name) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                (user_id, name, value, time.time()),
            )


def forget(user_id):
    """The facts and the summary, not the disputes: like purchases, we must keep those."""
    with database() as db:
        db.execute("DELETE FROM customer_summaries WHERE user_id = %s", (user_id,))
        db.execute("DELETE FROM customer_facts WHERE user_id = %s", (user_id,))


# Long-term: the summary of disputes that are older than 90 days

MOST_PRODUCTS = 8


def add_to_summary(db, user_id, disputes, now):
    """Written by our code, not by a model: only counts, days and products. No opinions about the customer.
    It is only for talking. Decisions never use it."""
    old = db.execute("SELECT * FROM customer_summaries WHERE user_id = %s FOR UPDATE", (user_id,)).fetchone()
    results = json.loads(old["results"]) if old else {}
    products = json.loads(old["products"]) if old else []
    items = get_items(db, [dispute["purchase_id"] for dispute in disputes])
    for dispute in disputes:
        results[dispute["status"]] = results.get(dispute["status"], 0) + 1
        for item in items[dispute["purchase_id"]]:
            name = item["name"][:40]
            products = [other for other in products if other != name] + [name]
    days = [date.fromtimestamp(dispute["opened_at"]) for dispute in disputes]
    if old:
        days += [old["first_day"], old["last_day"]]
    db.execute(
        "INSERT INTO customer_summaries VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (user_id) DO UPDATE SET results = excluded.results,"
        " products = excluded.products, first_day = excluded.first_day, last_day = excluded.last_day, updated_at = excluded.updated_at",
        (user_id, json.dumps(results), json.dumps(products[-MOST_PRODUCTS:]), min(days), max(days), now),
    )


def summary_of(user_id):
    """One or two sentences, or None."""
    with reading() as db:
        row = db.execute("SELECT * FROM customer_summaries WHERE user_id = %s", (user_id,)).fetchone()
    if not row:
        return None
    results = json.loads(row["results"])
    number = sum(results.values())
    first, last = row["first_day"].strftime("%B %Y"), row["last_day"].strftime("%B %Y")
    ended = ", ".join(f"{count} {status}" for status, count in results.items())
    return (
        f"{number} older dispute{'s' if number > 1 else ''}, {first if first == last else f'{first} to {last}'}: {ended}."
        f" Products: {', '.join(json.loads(row['products']))}."
    )
