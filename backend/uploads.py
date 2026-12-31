"""Receipts that customers upload in the help chat.

   1. receive   the backend puts the files in a private bucket, and one row in the table "uploads"
   2. take      a receipts pod takes the next row
   3. check     the locked box and Qwen read the files (see evidence.py), and we compare them with the payment
   4. finish    the answer appears in the chat

The table is the line here, not Redis: these jobs are slow, and none may get lost.
"""

import asyncio
import base64
import io
import json
import time
import uuid
from datetime import date, datetime, timezone
from functools import cache

from google.cloud import storage

import agent_metrics
import cases
import evidence
from agent_tools import DAYS_OFF, same_merchant
from config import get_setting
from db import database, reading
from purchases import get_items

MOST_TRIES = 5
TOO_LONG = 20 * 60  # seconds. Then the pod that took it must have crashed

REASONS = {
    "malware": "this file is not safe, so I didn't open it.",
    "wrong_type": "I can only read JPG, PNG and PDF files.",
    "too_big": "this file is too big. The limit is 10 MB.",
    "too_many_pages": "this PDF has more than 5 pages.",
    "unreadable": "I could not open this file. Is it broken or locked with a password?",
}
FAILED = "Sorry, I could not check your files just now. Please upload them again later."


def switched_on():
    return bool(get_setting("EVIDENCE_BUCKET"))


@cache
def bucket():
    return storage.Client().bucket(get_setting("EVIDENCE_BUCKET"))


# 1. Receive (backend)


def receive(user_id, chat_id, dispute_id, files):
    """files is a list of (name, open file). False if this chat's last files are still being checked."""
    stored = []
    for name, file in files:
        place = f"{user_id}/{uuid.uuid4().hex}"  # never the customer's own file name
        bucket().blob(place).upload_from_file(file, content_type="application/octet-stream", timeout=60)
        stored.append({"name": short_name(name), "place": place})
    now = time.time()
    several = f"your {len(files)} files" if len(files) > 1 else "your file"
    with database() as db:
        db.execute("SELECT 1 FROM chats WHERE id = %s FOR UPDATE", (chat_id,))  # two clicks at once: one after the other
        if is_checking(db, chat_id):
            return False
        db.execute(
            "INSERT INTO uploads (user_id, chat_id, dispute_id, files, status, next_try_at, created_at) VALUES (%s, %s, %s, %s, 'waiting', %s, %s)",
            (user_id, chat_id, dispute_id, json.dumps(stored), now, now),
        )
        add_message(db, chat_id, "user", "📎 " + ", ".join(file["name"] for file in stored))
        add_message(db, chat_id, "assistant", f"Thank you. I'm checking {several}. This can take a minute or two.")
    return True


def short_name(name):
    name = "".join(letter for letter in name or "" if letter.isprintable()).strip() or "file"
    return name if len(name) <= 40 else name[:25] + "…" + name[-12:]


def is_checking(db, chat_id):
    return bool(db.execute("SELECT 1 FROM uploads WHERE chat_id = %s AND status IN ('waiting', 'checking')", (chat_id,)).fetchone())


def add_message(db, chat_id, sender, text):
    db.execute("INSERT INTO chat_messages (chat_id, sender, text, created_at) VALUES (%s, %s, %s, %s)", (chat_id, sender, text, time.time()))


# 2. Take (receipts.py)


def how_many():
    """Waiting, or being checked. Not the ones that failed and wait for their next try much later."""
    with reading() as db:
        return db.execute("SELECT COUNT(*) AS n FROM uploads WHERE status IN ('waiting', 'checking')").fetchone()["n"]


def take():
    """The next upload, or None. Each one goes to only one worker."""
    now = time.time()
    with database() as db:
        return db.execute(
            "UPDATE uploads SET status = 'checking', tries = tries + 1, next_try_at = %s WHERE id = ("
            " SELECT id FROM uploads WHERE status IN ('waiting', 'checking') AND next_try_at <= %s"
            " ORDER BY next_try_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *",
            (now + TOO_LONG, now),
        ).fetchone()


# 3. Check (receipts.py)


async def check(upload):
    start = time.time()
    files = json.loads(upload["files"])
    if upload["tries"] > MOST_TRIES:  # it crashed the worker again and again
        await asyncio.to_thread(finish, upload, "failed", None, FAILED)
        return
    try:
        contents = await asyncio.gather(*[asyncio.to_thread(download, file["place"]) for file in files])
        answers = await evidence.read_evidence(contents)
        for file, answer in zip(files, answers):
            answer["clean"] = await asyncio.to_thread(keep_clean, file["place"], answer.pop("images", []))
    except Exception as error:
        print(f"Upload {upload['id']}, try {upload['tries']}: {error if isinstance(error, evidence.EvidenceError) else type(error).__name__}", flush=True)
        if upload["tries"] >= MOST_TRIES:
            agent_metrics.RECEIPTS.labels("failed").inc(len(files))
            await asyncio.to_thread(finish, upload, "failed", None, FAILED)
        else:
            await asyncio.to_thread(try_later, upload)
        return
    payment = await asyncio.to_thread(find_payment, upload)
    agent_metrics.RECEIPT_SECONDS.observe(time.time() - start)
    for answer in answers:
        seen = "suspicious" if answer.get("suspicious") else "read"
        agent_metrics.RECEIPTS.labels(seen if "rejected" not in answer else "malware" if answer["rejected"] == "malware" else "rejected").inc()
    lines = [f"{file['name']}: {explain(answer, payment)}" for file, answer in zip(files, answers)]
    if await asyncio.to_thread(finish, upload, "done", answers, "\n".join(lines)) and upload["dispute_id"]:
        await asyncio.to_thread(cases.decide, upload["user_id"], upload["dispute_id"], say_it=True)


def download(place):
    return bucket().blob(place).download_as_bytes(timeout=60)


def keep_clean(place, images):
    """The clean pictures from the locked room, for a human agent. Returns their places."""
    places = [f"{place}-clean-{number}" for number in range(len(images))]
    for new_place, image in zip(places, images):
        bucket().blob(new_place).upload_from_file(io.BytesIO(base64.b64decode(image)), content_type="image/jpeg", timeout=60)
    return places


def find_payment(upload):
    """The payment that these files are about, as the customer's own payment."""
    with reading() as db:
        payment = db.execute(
            "SELECT purchases.id, total, purchases.updated_at FROM disputes JOIN purchases ON purchases.id = purchase_id"
            " WHERE disputes.id = %s AND purchases.user_id = %s",
            (upload["dispute_id"], upload["user_id"]),
        ).fetchone()
        if not payment:
            return None
        return {
            "merchants": [item["store"] for item in get_items(db, [payment["id"]])[payment["id"]]],
            "date": datetime.fromtimestamp(payment["updated_at"], timezone.utc).date(),
            "total": payment["total"] / 100,
        }


def explain(answer, payment):
    if "rejected" in answer:
        return REASONS.get(answer["rejected"], REASONS["unreadable"])
    if answer["suspicious"]:
        # We don't say why, and we don't accuse anybody: our check can be wrong.
        return "a person needs to look at this file."
    facts = answer["facts"]
    if not payment:
        return "I could read it."
    different = []
    if not facts["merchant"]:
        different.append("I can't find the merchant's name")
    elif not any(same_merchant(facts["merchant"], store) for store in payment["merchants"]):
        different.append(f"the merchant is {facts['merchant'][:60]}, not {payment['merchants'][0][:60]}")
    if not facts["date"]:
        different.append("I can't find the date")
    elif not same_day(facts["date"], payment["date"]):
        different.append(f"the date is {facts['date']}, not {payment['date']}")
    if facts["total"] is None:
        different.append("I can't find the total")
    elif round(facts["total"] * 100) != round(payment["total"] * 100):
        different.append(f"the total is ${facts['total']:,.2f}, not ${payment['total']:,.2f}")
    if different:
        return "this is different from your payment: " + ", and ".join(different) + "."
    return f"{facts['merchant'][:60]}, {facts['date']}, ${facts['total']:,.2f}. This matches your payment."


def same_day(said, day):
    try:
        return abs((date.fromisoformat(said) - day).days) <= DAYS_OFF
    except ValueError:  # like 2026-02-31
        return False


# 4. Finish (receipts.py)


def try_later(upload):
    with database() as db:
        db.execute(
            "UPDATE uploads SET status = 'waiting', next_try_at = %s WHERE id = %s AND status = 'checking' AND tries = %s",
            (time.time() + 20 * upload["tries"], upload["id"], upload["tries"]),
        )


def finish(upload, status, result, text):
    with database() as db:
        changed = db.execute(
            # "tries" is still ours only if no other worker has taken it since.
            "UPDATE uploads SET status = %s, result = %s WHERE id = %s AND status = 'checking' AND tries = %s",
            (status, json.dumps(result), upload["id"], upload["tries"]),
        ).rowcount
        if changed:
            add_message(db, upload["chat_id"], "assistant", text)
            db.news_for.add(upload["user_id"])  # an open page shows it at once
        return bool(changed)
