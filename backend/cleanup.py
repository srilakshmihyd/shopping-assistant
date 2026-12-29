"""Keeps the agent's memory small. A worker runs this about once a day, whenever the shop is on.

   short-term   30 days after the last message: delete the chat's checkpoints. Before that, keep only the newest
   episodic     90 days after a dispute was closed: add it to the customer's summary, and forget its details
   chats        90 days after the last message: delete the messages and what we read in the receipts

Every chat and every dispute has its own clock. An open dispute is never touched.
What stays is the bare record of a dispute (order, result, dates), because it is about money.
It is safe to run this late, twice, or on two workers at once.
"""

import time

import memory
from db import database, reading

DAY = 24 * 3600
EVERY = 20 * 3600
SHORT_TERM = 30 * DAY
DETAILS = 90 * DAY
AT_ONCE = 100
MOST_GROUPS = 200  # the rest waits until tomorrow, so this can never run forever

LAST_MESSAGE = "COALESCE((SELECT MAX(created_at) FROM chat_messages WHERE chat_id = chats.id), chats.created_at)"


def clean_up_if_due():
    """The database remembers the last time, so only one worker does it."""
    now = time.time()
    with database() as db:
        db.execute("INSERT INTO daily_jobs VALUES ('clean up', 0) ON CONFLICT DO NOTHING")
        mine = db.execute("UPDATE daily_jobs SET last_run = %s WHERE name = 'clean up' AND last_run < %s", (now, now - EVERY)).rowcount
    if mine:
        print(f"Cleaned up: {clean_up(now)}", flush=True)


def clean_up(now):
    counts = {}
    for name, step in (("checkpoints", clean_checkpoints), ("disputes", summarize_disputes), ("chats", delete_messages)):
        counts[name] = 0
        for _ in range(MOST_GROUPS):  # small groups, so the shop never waits for us
            done = step(now)
            counts[name] += done
            if not done:
                break
    return counts


# Short-term


def clean_checkpoints(now):
    with reading() as db:
        old = threads(db, f"AND {LAST_MESSAGE} < %s", (now - SHORT_TERM,))
        # Chats that are still going on, but with more than their newest checkpoint.
        long = threads(db, "AND (SELECT COUNT(*) FROM checkpoints WHERE thread_id = chats.user_id || ':' || chats.id) > 1", ())
    if old:
        memory.checkpoints().prune(old, strategy="delete")
    memory.checkpoints().prune([thread for thread in long if thread not in old], strategy="keep_latest")
    return len(set(old) | set(long))


def threads(db, condition, values):
    rows = db.execute(
        "SELECT user_id || ':' || id AS thread FROM chats"
        f" WHERE EXISTS (SELECT 1 FROM checkpoints WHERE thread_id = chats.user_id || ':' || chats.id) {condition} ORDER BY id LIMIT {AT_ONCE}",
        values,
    )
    return [row["thread"] for row in rows]


# Episodic → long-term


def summarize_disputes(now):
    """One customer at a time. Adding to the summary and forgetting the details happen together, or not at all."""
    with database() as db:
        customer = db.execute(
            "SELECT id FROM users WHERE id = (SELECT user_id FROM disputes WHERE closed_at < %s AND summarized_at IS NULL ORDER BY closed_at LIMIT 1)"
            " FOR UPDATE",
            (now - DETAILS,),
        ).fetchone()
        if not customer:
            return 0
        rows = db.execute(
            "UPDATE disputes SET problem = NULL, embedding = NULL, summarized_at = %s"
            " WHERE user_id = %s AND closed_at < %s AND summarized_at IS NULL RETURNING id, purchase_id, status, opened_at",
            (now, customer["id"], now - DETAILS),
        ).fetchall()
        if rows:
            memory.add_to_summary(db, customer["id"], sorted(rows, key=lambda row: row["opened_at"]), now)
        return len(rows)


# Messages and receipts


def delete_messages(now):
    with database() as db:
        chats = [
            row["id"]
            for row in db.execute(
                "SELECT id FROM chats"
                " WHERE (EXISTS (SELECT 1 FROM chat_messages WHERE chat_id = chats.id) OR EXISTS (SELECT 1 FROM uploads WHERE chat_id = chats.id))"
                f" AND {LAST_MESSAGE} < %s"
                # Not while a dispute of this chat is open, or was closed less than 90 days ago.
                " AND NOT EXISTS (SELECT 1 FROM disputes WHERE chat_id = chats.id AND (closed_at IS NULL OR closed_at >= %s))"
                " AND NOT EXISTS (SELECT 1 FROM uploads JOIN disputes ON disputes.id = dispute_id"
                "   WHERE uploads.chat_id = chats.id AND (closed_at IS NULL OR closed_at >= %s))"
                f" ORDER BY id LIMIT {AT_ONCE} FOR UPDATE SKIP LOCKED",
                (now - DETAILS, now - DETAILS, now - DETAILS),
            )
        ]
        db.execute("DELETE FROM chat_messages WHERE chat_id = ANY(%s)", (chats,))
        # The files themselves are deleted by the bucket, also after 90 days (./cloud.sh evidence-storage).
        db.execute("DELETE FROM uploads WHERE chat_id = ANY(%s)", (chats,))
        return len(chats)
