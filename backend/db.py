"""The database: PostgreSQL. Money in purchases is stored in cents."""

import hashlib
import socket
from contextlib import contextmanager
from functools import cache

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

import jobs
import news
from config import get_setting

TABLES = """
CREATE EXTENSION IF NOT EXISTS vector;  -- search by meaning (pgvector)
CREATE TABLE IF NOT EXISTS users (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    settings TEXT NOT NULL,          -- JSON
    stripe_customer TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS products (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    store TEXT NOT NULL,
    link TEXT NOT NULL,
    image TEXT,
    delivery TEXT,
    price DOUBLE PRECISION NOT NULL,
    in_stock INTEGER,                -- 1, 0, or NULL when we don't know
    page_token TEXT,                 -- Google needs this to look a product up again
    checked_at DOUBLE PRECISION NOT NULL,
    next_check_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS watchlist (
    user_id INTEGER NOT NULL REFERENCES users(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    added_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (user_id, product_id)
);
CREATE TABLE IF NOT EXISTS cart (
    user_id INTEGER NOT NULL REFERENCES users(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    added_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (user_id, product_id)
);
-- One purchase is one payment. It can hold several products.
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    tax INTEGER NOT NULL,
    total INTEGER NOT NULL,          -- products and tax together
    status TEXT NOT NULL,            -- waiting, paying, paid, refunded, store, rejected
    attempt INTEGER NOT NULL DEFAULT 1,
    card TEXT,
    updated_at DOUBLE PRECISION NOT NULL,
    payment_id TEXT UNIQUE,          -- Stripe's name for the payment
    scenario TEXT NOT NULL DEFAULT 'normal',
    delivery_status TEXT,            -- NULL until the store has the order
    tracking_number TEXT
);
-- When we last asked Stripe for this money, while we don't know the answer yet. NULL: all is clear.
ALTER TABLE purchases ADD COLUMN IF NOT EXISTS asked_stripe_at DOUBLE PRECISION;
CREATE TABLE IF NOT EXISTS delivery_events (
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    number INTEGER NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL,
    place TEXT NOT NULL,
    time DOUBLE PRECISION NOT NULL,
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
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    text TEXT NOT NULL,
    page TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);
-- The help chat. A customer can have several chats; the newest one is open.
CREATE TABLE IF NOT EXISTS chats (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    facts TEXT NOT NULL,             -- not used any more: LangGraph's checkpoints have it now
    created_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS chat_messages (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    chat_id INTEGER NOT NULL REFERENCES chats(id),
    sender TEXT NOT NULL,            -- user or assistant
    text TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL
);
-- The agent's memory (see memory.py)
CREATE TABLE IF NOT EXISTS disputes (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    chat_id INTEGER NOT NULL REFERENCES chats(id),
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    problem TEXT,                    -- what went wrong, in one sentence
    status TEXT NOT NULL,            -- open, waiting (for a person), approved, refunded, rejected
    needs_person TEXT,               -- why a person must decide, or NULL
    embedding vector(1024),          -- the meaning of the product and the problem
    opened_at DOUBLE PRECISION NOT NULL,
    closed_at DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS customer_facts (
    user_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,              -- call_me, answers
    value TEXT NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    PRIMARY KEY (user_id, name)
);
ALTER TABLE disputes ADD COLUMN IF NOT EXISTS kind TEXT;               -- see KINDS in checklist.py
ALTER TABLE disputes ADD COLUMN IF NOT EXISTS decided_by TEXT;         -- "checklist", or the email of the human agent
ALTER TABLE disputes ADD COLUMN IF NOT EXISTS decided_at DOUBLE PRECISION;
ALTER TABLE disputes ADD COLUMN IF NOT EXISTS reason TEXT;
ALTER TABLE disputes ADD COLUMN IF NOT EXISTS refund_cents INTEGER NOT NULL DEFAULT 0;
ALTER TABLE purchases ADD COLUMN IF NOT EXISTS refunded INTEGER NOT NULL DEFAULT 0;  -- cents, for refunds of only a part
ALTER TABLE disputes ADD COLUMN IF NOT EXISTS summarized_at DOUBLE PRECISION;  -- its details are only in the summary now
-- Everything older than 90 days, in one row per customer. So it can never grow too big.
CREATE TABLE IF NOT EXISTS customer_summaries (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    results TEXT NOT NULL,           -- JSON: how many disputes ended how, like {"refunded": 3}
    products TEXT NOT NULL,          -- JSON: the newest few
    first_day DATE NOT NULL,
    last_day DATE NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_jobs (
    name TEXT PRIMARY KEY,
    last_run DOUBLE PRECISION NOT NULL
);
-- Receipts from the help chat. A worker takes the rows that are "waiting" (see uploads.py).
CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    chat_id INTEGER NOT NULL REFERENCES chats(id),
    files TEXT NOT NULL,             -- JSON: the name, and the place in the bucket
    status TEXT NOT NULL,            -- waiting, checking, done, failed
    tries INTEGER NOT NULL DEFAULT 0,
    next_try_at DOUBLE PRECISION NOT NULL,
    result TEXT,                     -- JSON: what we read, for the agent and for a person
    created_at DOUBLE PRECISION NOT NULL
);
ALTER TABLE chat_messages ADD COLUMN IF NOT EXISTS choices TEXT;  -- JSON: buttons under this message
ALTER TABLE uploads ADD COLUMN IF NOT EXISTS dispute_id INTEGER REFERENCES disputes(id);
-- Indexes work like the index of a book: they find a user's rows without reading them all.
CREATE INDEX IF NOT EXISTS sessions_user ON sessions (user_id);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions (expires_at);
CREATE INDEX IF NOT EXISTS watchlist_product ON watchlist (product_id);
CREATE INDEX IF NOT EXISTS purchases_user ON purchases (user_id, updated_at);
CREATE INDEX IF NOT EXISTS purchases_status ON purchases (status);
CREATE INDEX IF NOT EXISTS notifications_user ON notifications (user_id, id);
CREATE INDEX IF NOT EXISTS chats_user ON chats (user_id, id);
CREATE INDEX IF NOT EXISTS chat_messages_chat ON chat_messages (chat_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS disputes_one_open ON disputes (purchase_id) WHERE closed_at IS NULL;
CREATE INDEX IF NOT EXISTS disputes_user ON disputes (user_id, opened_at);
CREATE INDEX IF NOT EXISTS disputes_chat ON disputes (chat_id);
CREATE INDEX IF NOT EXISTS disputes_to_summarize ON disputes (closed_at) WHERE summarized_at IS NULL;
CREATE INDEX IF NOT EXISTS uploads_chat ON uploads (chat_id);
CREATE INDEX IF NOT EXISTS uploads_to_do ON uploads (next_try_at) WHERE status IN ('waiting', 'checking');
"""


@cache
def get_pool():
    """Opening a connection is slow and the database allows only a few,
    so we keep some open and share them. That is called a pool."""
    return ConnectionPool(
        kwargs={
            "host": get_setting("DB_HOST"),
            "dbname": get_setting("DB_NAME", "shop"),
            "user": get_setting("DB_USER"),
            "password": get_setting("DB_PASSWORD"),
            "sslmode": get_setting("DB_SSLMODE", "require"),  # always encrypted
            "connect_timeout": 10,
            "application_name": socket.gethostname(),  # the pod's name, so we can see who is connected
            "autocommit": True,
            "row_factory": dict_row,  # each row is a dict, like {"id": 1, "email": ...}
        },
        min_size=1,
        max_size=int(get_setting("DB_POOL_SIZE", 4)),
        check=ConnectionPool.check_connection,  # replaces connections that have died
        open=True,
    )


@contextmanager
def database():
    """For changes. Saves everything if all went well, or nothing if something failed."""
    with get_pool().connection() as db:
        db.news_for = set()  # users whose open pages should look again
        db.jobs = []  # work for the workers, like ("order", 42)
        with db.transaction():
            yield db
        users, new_jobs = db.news_for, db.jobs
    # Only now, because now it is really saved.
    jobs.add(new_jobs)
    news.tell(users)


@contextmanager
def reading():
    """For looking things up. Quicker, because there is nothing to save or undo."""
    with get_pool().connection() as db:
        yield db


def create_tables():
    """Only when TABLES is new or has changed. CREATE INDEX stops all writing to its table
    for a moment, even if the index exists, so a starting pod would block the customers."""
    version = hashlib.sha256(TABLES.encode()).hexdigest()
    is_ready = "SELECT 1 FROM setup WHERE version = %s"
    with reading() as db:
        exists = db.execute("SELECT to_regclass('setup') AS name").fetchone()["name"]
        if exists and db.execute(is_ready, (version,)).fetchone():
            return
    with database() as db:
        # Several copies may start together. The lock lets them do this one at a time.
        db.execute("SELECT pg_advisory_xact_lock(1)")
        db.execute("CREATE TABLE IF NOT EXISTS setup (version TEXT PRIMARY KEY)")
        if db.execute(is_ready, (version,)).fetchone():  # another copy was faster
            return
        db.execute(TABLES)
        db.execute("INSERT INTO setup VALUES (%s)", (version,))
