"""The database: one SQLite file. Money in purchases is stored in cents."""

import sqlite3
from contextlib import contextmanager

from config import FOLDER, get_setting

TABLES = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    settings TEXT NOT NULL,          -- JSON
    stripe_customer TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    store TEXT NOT NULL,
    link TEXT NOT NULL,
    image TEXT,
    delivery TEXT,
    price REAL NOT NULL,
    in_stock INTEGER,                -- 1, 0, or NULL when we don't know
    page_token TEXT,                 -- Google needs this to look a product up again
    checked_at REAL NOT NULL,
    next_check_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist (
    user_id INTEGER NOT NULL REFERENCES users(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    added_at REAL NOT NULL,
    PRIMARY KEY (user_id, product_id)
);
CREATE TABLE IF NOT EXISTS cart (
    user_id INTEGER NOT NULL REFERENCES users(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    added_at REAL NOT NULL,
    PRIMARY KEY (user_id, product_id)
);
-- One purchase is one payment. It can hold several products.
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    tax INTEGER NOT NULL,
    total INTEGER NOT NULL,          -- products and tax together
    status TEXT NOT NULL,            -- waiting, paying, paid, refunded, store, rejected
    attempt INTEGER NOT NULL DEFAULT 1,
    card TEXT,
    updated_at REAL NOT NULL,
    payment_id TEXT UNIQUE,          -- Stripe's name for the payment
    scenario TEXT NOT NULL DEFAULT 'normal',
    delivery_status TEXT,            -- NULL until the store has the order
    tracking_number TEXT
);
CREATE TABLE IF NOT EXISTS delivery_events (
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    number INTEGER NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL,
    place TEXT NOT NULL,
    time REAL NOT NULL,
    PRIMARY KEY (purchase_id, number)
);
CREATE TABLE IF NOT EXISTS purchase_items (
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    price INTEGER NOT NULL,          -- for one, at the time of buying
    PRIMARY KEY (purchase_id, product_id)
);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    text TEXT NOT NULL,
    page TEXT NOT NULL,
    created_at REAL NOT NULL
);
"""


@contextmanager
def database():
    """Open the database, save if all went well, undo if something failed."""
    connection = sqlite3.connect(get_setting("DB_FILE", FOLDER / "shop.db"), timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def create_tables():
    with database() as db:
        db.executescript(TABLES)
        # If the server stopped during a payment, let the user try again.
        # The same attempt number means Stripe will not charge twice.
        db.execute("UPDATE purchases SET status = 'waiting' WHERE status = 'paying'")
