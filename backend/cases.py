"""From a decision to money: loads a case, asks the checklist, saves the result, and pays.

   open ──checklist──→ approved ──worker──→ refunded
     │                    ↑
     ├──→ waiting ──person┤        "waiting" is: waiting for a human agent
     │                    ↓
     └──────────────→ rejected

Every step changes the dispute only if it is still in the state before. So two clicks, two workers
or two pods can never decide or pay twice.
"""

import asyncio
import json
import time
from datetime import date, datetime, timezone

import agent_metrics
import payments
from checklist import KINDS, PROBLEMS, WHAT_WENT_WRONG, Case, judge
from db import database, reading
from notify import notify
from purchases import get_items, purchase_name


def day_of(moment):
    return datetime.fromtimestamp(moment, timezone.utc).date() if moment else None


def load_case(db, dispute):
    purchase = db.execute("SELECT * FROM purchases WHERE id = %s", (dispute["purchase_id"],)).fetchone()
    moments = {row["status"]: row["time"] for row in db.execute("SELECT status, time FROM delivery_events WHERE purchase_id = %s ORDER BY number", (purchase["id"],))}
    uploads = db.execute("SELECT status, result FROM uploads WHERE dispute_id = %s ORDER BY id", (dispute["id"],)).fetchall()
    return Case(
        kind=dispute["kind"],
        total=purchase["total"],
        paid=day_of(purchase["updated_at"]),
        opened=day_of(dispute["opened_at"]),
        today=date.today(),
        merchants=[item["store"] for item in get_items(db, [purchase["id"]])[purchase["id"]]],
        payment_status=purchase["status"],
        already_refunded=purchase["refunded"],
        delivery=purchase["delivery_status"],
        shipped=day_of(moments.get("shipped")),
        delivered=day_of(moments.get("delivered")),
        receipts=[receipt for upload in uploads if upload["status"] == "done" for receipt in json.loads(upload["result"] or "null") or []],
        checking=any(upload["status"] in ("waiting", "checking") for upload in uploads),
        person_because=dispute["needs_person"],
    )


def decide(user_id, dispute_id, say_it=False):
    """Asks the checklist, and saves what it says. Returns the text for the customer.

    say_it: also write the text into the chat, when no message of the customer is waiting for it."""
    with database() as db:
        dispute = db.execute("SELECT * FROM disputes WHERE id = %s AND user_id = %s FOR UPDATE", (dispute_id, user_id)).fetchone()
        if dispute["status"] != "open":
            return status_text(dispute)
        outcome = judge(load_case(db, dispute))
        change = {"approve": "approved", "reject": "rejected", "person": "waiting"}.get(outcome.result)
        if change:
            save(db, dispute, change, "checklist", outcome.reason, outcome.cents)
        if say_it:
            choices = what_choices() if outcome.text == WHAT_WENT_WRONG else None
            say(db, dispute["chat_id"], outcome.text, choices)
            db.news_for.add(user_id)  # an open page shows it at once
        return outcome.text


def save(db, dispute, status, by, reason, cents=0):
    now = time.time()
    db.execute(
        "UPDATE disputes SET status = %s, decided_by = %s, reason = %s, refund_cents = %s, decided_at = %s, closed_at = %s,"
        " needs_person = CASE WHEN %s = 'waiting' THEN COALESCE(needs_person, %s) ELSE needs_person END WHERE id = %s",
        (status, by, reason, cents, now, now if status == "rejected" else None, status, reason, dispute["id"]),
    )
    agent_metrics.DECISIONS.labels(status, "person" if "@" in by else "checklist").inc()
    if status == "approved":
        db.jobs.append(("dispute", dispute["id"]))  # a worker pays


def say(db, chat_id, text, choices=None):
    db.execute(
        "INSERT INTO chat_messages (chat_id, sender, text, choices, created_at) VALUES (%s, 'assistant', %s, %s, %s)",
        (chat_id, text, json.dumps(choices) if choices else None, time.time()),
    )


def what_choices():
    """Buttons for "what went wrong?". A click can't be misunderstood."""
    return [{"label": label, "text": label} for label in PROBLEMS]


def status_text(dispute):
    money = f"${dispute['refund_cents'] / 100:,.2f}"
    return {
        "open": "Your dispute is open.",
        "waiting": "A human agent is looking at your case. The answer will be here.",
        "approved": f"Your dispute is approved. The refund of {money} is on its way.",
        "refunded": f"Your dispute is finished. We refunded {money}.",
        "rejected": f"Your dispute was rejected: {dispute['reason']}.",
    }[dispute["status"]]


# Paying (worker)


async def pay(dispute_id):
    dispute, purchase = await asyncio.to_thread(what_to_pay, dispute_id)
    if not dispute:
        return  # already paid, or never approved
    await payments.refund_part(purchase["payment_id"], dispute["refund_cents"], f"dispute-{dispute_id}")
    await asyncio.to_thread(paid, dispute_id)


def what_to_pay(dispute_id):
    with reading() as db:
        dispute = db.execute("SELECT * FROM disputes WHERE id = %s AND status = 'approved'", (dispute_id,)).fetchone()
        if not dispute:
            return None, None
        purchase = db.execute("SELECT * FROM purchases WHERE id = %s", (dispute["purchase_id"],)).fetchone()
    if purchase["status"] == "paid" and not 0 < dispute["refund_cents"] <= purchase["total"] - purchase["refunded"]:
        raise ValueError(f"Dispute {dispute_id}: this refund is more than what is left of the payment.")
    return dispute, purchase


def paid(dispute_id):
    now = time.time()
    with database() as db:
        dispute = db.execute(
            "UPDATE disputes SET status = 'refunded', closed_at = %s WHERE id = %s AND status = 'approved' RETURNING *", (now, dispute_id)
        ).fetchone()
        if not dispute:  # another worker was faster
            return
        db.execute(
            "UPDATE purchases SET refunded = refunded + %s, status = CASE WHEN refunded + %s >= total THEN 'refunded' ELSE status END WHERE id = %s",
            (dispute["refund_cents"], dispute["refund_cents"], dispute["purchase_id"]),
        )
        money = f"${dispute['refund_cents'] / 100:,.2f}"
        say(db, dispute["chat_id"], f"Done: we refunded {money} to your card. You will see it in 5 to 14 business days, depending on your card.")
        notify(db, dispute["user_id"], "payment", f"Refunded {money}: {purchase_name(db, dispute['purchase_id'])}", "Purchases")


def forgotten_refunds():
    """Approved more than a minute ago, but not paid, for example after Redis lost the job."""
    with reading() as db:
        rows = db.execute("SELECT id FROM disputes WHERE status = 'approved' AND decided_at < %s LIMIT 100", (time.time() - 60,)).fetchall()
    return [("dispute", row["id"]) for row in rows]


# For the agent: what is this chat about?


def case_of_chat(user_id, chat_id):
    """One line about the newest dispute in this chat, or None."""
    with reading() as db:
        dispute = db.execute("SELECT * FROM disputes WHERE user_id = %s AND chat_id = %s ORDER BY id DESC LIMIT 1", (user_id, chat_id)).fetchone()
        if not dispute:
            return None
        purchase = db.execute("SELECT * FROM purchases WHERE id = %s", (dispute["purchase_id"],)).fetchone()
        items = get_items(db, [purchase["id"]])[purchase["id"]]
    names = ", ".join(f"{item['name'][:60]} from {item['store']}" for item in items)
    problem = f" Problem: {KINDS.get(dispute['kind'], 'not known yet')}."
    return f"order {purchase['id']}, {names}, ${purchase['total'] / 100:,.2f}, paid on {day_of(purchase['updated_at'])}.{problem} {status_text(dispute)}"
