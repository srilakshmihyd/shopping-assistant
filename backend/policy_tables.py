"""The tables for the dispute rules (see policies.py)."""

import model

TABLES = f"""
CREATE EXTENSION IF NOT EXISTS vector;
-- Pages we have read before. Reading again costs money, and could give slightly other words.
CREATE TABLE IF NOT EXISTS policy_pages (
    page_hash TEXT PRIMARY KEY,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS policy_pieces (
    id INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file TEXT NOT NULL,
    title TEXT NOT NULL,
    chapter TEXT NOT NULL,
    section TEXT NOT NULL,
    page INTEGER NOT NULL,
    version INTEGER NOT NULL,
    valid_from DATE NOT NULL,        -- compared with the day of the payment
    valid_to DATE,                   -- NULL: still valid
    text TEXT NOT NULL,              -- the piece we search
    whole_section TEXT NOT NULL,     -- what the model gets to read
    hash TEXT NOT NULL,              -- a fingerprint, to notice changes
    embedding_model TEXT NOT NULL,   -- numbers of two models can't be compared
    embedding vector({model.DIMENSIONS}) NOT NULL,
    words TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', chapter || ' ' || section || ' ' || text)) STORED,
    saved_at DOUBLE PRECISION NOT NULL,
    removed_at DOUBLE PRECISION      -- NULL: in use. We keep old pieces, to explain old decisions
);
CREATE UNIQUE INDEX IF NOT EXISTS policy_pieces_hash ON policy_pieces (hash) WHERE removed_at IS NULL;
CREATE INDEX IF NOT EXISTS policy_pieces_words ON policy_pieces USING gin (words);
CREATE INDEX IF NOT EXISTS policy_pieces_meaning ON policy_pieces USING hnsw (embedding vector_cosine_ops);
"""
