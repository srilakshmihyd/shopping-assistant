"""The tools of the dispute agent.

user_id always comes from the customer's login, never from the AI model.
So nobody can talk the model into showing another customer's data.
"""

import asyncio
from datetime import datetime, timedelta, timezone

from db import reading
from purchases import get_items

DAYS_OFF = 3  # people don't always remember the exact day


async def check_transaction(user_id, merchant, date, amount):
    """Find this customer's payment. date looks like 2026-12-20, amount is in dollars.

    One match: go on. Several: ask the customer which one. None: ask to check the details."""
    # Our database code blocks while it waits. In a thread, it doesn't hold up the other disputes.
    return await asyncio.to_thread(find_transactions, user_id, merchant, date, amount)


def find_transactions(user_id, merchant, date, amount):
    try:
        day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        first, last = day - timedelta(days=DAYS_OFF), day + timedelta(days=DAYS_OFF + 1)
        cents = round(float(amount) * 100)
    except (ValueError, OverflowError):
        return {"error": "The date must look like 2026-12-20, and the amount like 54.00."}
    with reading() as db:
        payments = db.execute(
            # For these two statuses, updated_at is the moment of the payment.
            "SELECT id, status, total, updated_at FROM purchases WHERE user_id = %s AND status IN ('paid', 'refunded')"
            " AND total = %s AND updated_at >= %s AND updated_at < %s ORDER BY updated_at DESC",
            (user_id, cents, first.timestamp(), last.timestamp()),
        ).fetchall()
        items = get_items(db, [payment["id"] for payment in payments])
    return {
        "matches": [
            {
                "order": payment["id"],
                "date": datetime.fromtimestamp(payment["updated_at"], timezone.utc).strftime("%Y-%m-%d"),
                "amount": payment["total"] / 100,
                "status": payment["status"],
                "items": [{"name": i["name"], "merchant": i["store"], "quantity": i["quantity"]} for i in items[payment["id"]]],
            }
            for payment in payments
            if any(same_merchant(merchant, item["store"]) for item in items[payment["id"]])
        ]
    }


def same_merchant(said, store):
    """"best buy" and "BestBuy.com" are the same shop."""
    said, store = (("".join(c for c in name.lower() if c.isalnum())) for name in (said, store))
    return bool(said and store) and (said in store or store in said)
