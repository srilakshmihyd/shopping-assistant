"""Makes the pretend users: 3,000 accounts that are already signed in."""

import json
import time

from accounts import DEFAULT_SETTINGS, hash_token
from config import get_setting
from db import create_tables, database
from memory import create_checkpoint_tables
from policy_tables import TABLES

USERS = 3000  # 1 to 2000 go shopping (users.js), 2001 to 3000 have a dispute (disputes.py)
PRODUCTS = 20

if get_setting("DB_NAME") != "shop_test":
    raise SystemExit("Stopped: this may only run on the test database.")

create_tables()
create_checkpoint_tables()
now = time.time()
# No spending limits, so the pretend customers can keep buying.
settings = json.dumps({**DEFAULT_SETTINGS, "monthlyBudget": 1_000_000, "maxPerPurchase": 1_000_000})
with database() as db:
    db.execute(
        "TRUNCATE users, sessions, products, watchlist, cart, purchases, purchase_items,"
        " delivery_events, notifications RESTART IDENTITY CASCADE"
    )
    # The numbers of the chats start again at 1. Without this, a new chat would remember an old one.
    db.execute("TRUNCATE checkpoints, checkpoint_blobs, checkpoint_writes")
    db.execute(TABLES)
    db.execute("TRUNCATE policy_pieces")
    many = db.cursor().executemany
    many(
        "INSERT INTO products VALUES (%s, %s, 'Pretend store', 'https://example.com', NULL, '', %s, 1, NULL, %s, %s)",
        [(f"load-{p}", f"Pretend product {p}", 10 + p, now, now + 1e9) for p in range(PRODUCTS)],
    )
    many(
        "INSERT INTO users (email, password_hash, settings, stripe_customer) VALUES (%s, 'none', %s, %s)",
        [(f"user{u}@example.com", settings, f"cus_{u}") for u in range(1, USERS + 1)],
    )
    everyone = range(1, USERS + 1)
    many("INSERT INTO sessions VALUES (%s, %s, %s)", [(hash_token(f"load-{u}"), u, now + 1e6) for u in everyone])
    # Give everyone something to look at: 3 watched products, 2 in the cart, 1 old purchase.
    many("INSERT INTO watchlist VALUES (%s, %s, %s)", [(u, f"load-{(u + i) % PRODUCTS}", now) for u in everyone for i in range(3)])
    many("INSERT INTO cart VALUES (%s, %s, 1, %s)", [(u, f"load-{(u + i) % PRODUCTS}", now) for u in everyone for i in range(2)])
    many(
        "INSERT INTO purchases (user_id, tax, total, status, updated_at, delivery_status) VALUES (%s, 80, 1080, 'paid', %s, 'delivered')",
        [(u, now) for u in everyone],
    )
    many("INSERT INTO purchase_items VALUES (%s, %s, 1, 1000)", [(u, f"load-{u % PRODUCTS}") for u in everyone])
    # For the disputes: 3 payments each, from yesterday. Stripe's stand-in accepts any payment for a refund.
    old = [(3 * (u - 1) + k + 1 + USERS, u, 2080 + 1000 * k) for u in everyone for k in range(3)]
    many(
        "INSERT INTO purchases (user_id, tax, total, status, updated_at, delivery_status, payment_id) VALUES (%s, 80, %s, 'paid', %s, 'delivered', %s)",
        [(u, total, now - 24 * 3600, f"pi_seed_{number}") for number, u, total in old],
    )
    many("INSERT INTO purchase_items VALUES (%s, %s, 1, %s)", [(number, f"load-{u % PRODUCTS}", total - 80) for number, u, total in old])
    # A few pretend rules, with pretend vectors
    vector = "[" + ",".join(["0.03"] * 1024) + "]"
    many(
        "INSERT INTO policy_pieces (file, title, chapter, section, page, version, valid_from, text, whole_section, hash, embedding_model, embedding, saved_at)"
        " VALUES ('pretend.pdf', 'Pretend rules', 'Refunds', %s, 1, 1, '2026-01-01', %s, %s, %s, 'pretend', %s::vector, 0)",
        [(f"Rule {n}", f"Refunds take some days {n}", f"Refunds take some days {n}", f"pretend-{n}", vector) for n in range(100)],
    )
print(f"Made {USERS} pretend users")
