"""Finds the rules that answer a customer's question (policies.py puts them into the database).

   1. by_meaning   cosine similarity of the embeddings, in Postgres with pgvector
   2. by_words     the same words, in Postgres
   3. join         a piece that is high in both lists wins (RRF)
   4. rerank       a second model reads the question and every piece together, and sorts again

Only rules that were valid on the day of the payment are searched.
"""

import asyncio
from datetime import date

import model
from db import reading

CANDIDATES = 20  # pieces from each list
BEST = 4  # sections for the model that answers
# Below this, a rule doesn't answer the question. On the practice questions, everything
# without an answer in the rules scored 0.02 or less.
GOOD_ENOUGH = 0.03

TASK = "Instruct: Given a customer's question, find the company rule that answers it\nQuery: "
VALID = "removed_at IS NULL AND valid_from <= %(day)s AND (valid_to IS NULL OR valid_to >= %(day)s)"
COLUMNS = "id, file, title, chapter, section, page, version, text, whole_section"


async def search_policy(question, payment_date=None):
    """The best rules for this question, best first. An empty list means: our rules don't say.

    payment_date looks like 2026-12-20. Without it, we use the rules of today."""
    day = payment_date or date.today().isoformat()
    question = question[:1000]
    (numbers,), words = await asyncio.gather(model.embed([TASK + question]), asyncio.to_thread(by_words, question, day))
    meaning = await asyncio.to_thread(by_meaning, numbers, day)
    candidates = join(meaning, words)[:CANDIDATES]
    if not candidates:
        return []
    scores = await model.rerank(question, [as_text(piece) for piece in candidates])
    best = {}
    for score, piece in sorted(zip(scores, candidates), key=lambda pair: -pair[0]):
        if score >= GOOD_ENOUGH and len(best) < BEST:
            # Several pieces of one section: the model gets the whole section, once.
            best.setdefault((piece["file"], piece["chapter"], piece["section"]), (score, piece))
    return [
        {
            "id": piece["id"],
            "source": f"{piece['title']}, version {piece['version']}, page {piece['page']}",
            "file": piece["file"],
            "chapter": piece["chapter"],
            "section": piece["section"],
            "rule": piece["whole_section"],
            "score": round(score, 3),
        }
        for score, piece in best.values()
    ]


def by_meaning(numbers, day):
    with reading() as db:
        return db.execute(
            # <=> is the cosine distance: 0 means the same direction, so the same meaning.
            f"SELECT {COLUMNS} FROM policy_pieces WHERE {VALID} ORDER BY embedding <=> %(numbers)s::vector LIMIT {CANDIDATES}",
            {"numbers": str(numbers), "day": day},
        ).fetchall()


def by_words(question, day):
    with reading() as db:
        return db.execute(
            # One of the words is enough ("|"). More and rarer matches come first.
            f"SELECT {COLUMNS} FROM policy_pieces, (SELECT replace(plainto_tsquery('english', %(question)s)::text, '&', '|')::tsquery AS query) AS q"
            f" WHERE {VALID} AND words @@ query ORDER BY ts_rank_cd(words, query, 1) DESC, id LIMIT {CANDIDATES}",
            {"question": question, "day": day},
        ).fetchall()


def join(*lists):
    """Reciprocal Rank Fusion. It uses only the places, because the scores of the two lists can't be compared."""
    points, pieces = {}, {}
    for pieces_in_order in lists:
        for place, piece in enumerate(pieces_in_order, 1):
            points[piece["id"]] = points.get(piece["id"], 0) + 1 / (60 + place)
            pieces[piece["id"]] = piece
    return [pieces[id_] for id_ in sorted(points, key=points.get, reverse=True)]


def as_text(piece):
    return f"{piece['title']} > {piece['chapter']} > {piece['section']}\n{piece['text']}"
