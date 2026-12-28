"""Makes the pretend users: 2,000 accounts that are already signed in."""

import json
import time

from accounts import DEFAULT_SETTINGS, hash_token
from config import get_setting
from db import create_tables, database

USERS = 2000
PRODUCTS = 20

if get_setting("DB_NAME") != "shop_test":
    raise SystemExit("Stopped: this may only run on the test database.")

create_tables()
now = time.time()
# No spending limits, so the pretend customers can keep buying.
settings = json.dumps({**DEFAULT_SETTINGS, "monthlyBudget": 1_000_000, "maxPerPurchase": 1_000_000})
with database() as db:
    db.execute(
        "TRUNCATE users, sessions, products, watchlist, cart, purchases, purchase_items,"
        " delivery_events, notifications RESTART IDENTITY CASCADE"
    )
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
print(f"Made {USERS} pretend users")
