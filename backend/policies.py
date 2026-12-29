"""Puts our dispute rules (the PDFs in the folder "policies") into the database, so the agent can search them.

   1. read     Qwen writes every page as text with headings and tables
   2. check    its numbers must be the same as in the PDF's own text, or in OCR for a scan
   3. cut      by heading, and long sections again by paragraph and sentence (LangChain)
   4. embed    turn every piece into numbers, to search by meaning
   5. save     only what is new or changed; what is gone is marked as removed

Run it after every change of a rule:   python policies.py ../policies
It is safe to run it twice: the second time, nothing changes.
"""

import asyncio
import base64
import hashlib
import io
import json
import re
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from pathlib import Path

import pypdfium2
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter
from PIL import ImageOps

import model
from config import get_setting
from db import database, reading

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

HEADER, FOOTER = 0.085, 0.065  # the part of a page with the running title and the page number
PIECE = 800  # letters, about 200 tokens
OVERLAP = 100

READ = """Write this page of a company document as Markdown.
- "#" for a chapter title, "##" for a section title. Keep their numbers. Use no other headings.
- Write a table as a Markdown table, row by row. Never merge or skip rows.
- For a chart or picture: write all of its text, in the right order, as sentences.
- Two columns: first the left one, then the right one.
- Copy the words and numbers exactly. Add nothing, explain nothing, leave nothing out.
Answer only with JSON: {"markdown": "..."}"""


class ReadingError(Exception):
    """A person must look at this page. Nothing was saved."""


# 1. Read


async def read_file(path, busy):
    """[(page number, Markdown), ...]"""
    pages = []
    for number, page in enumerate(pypdfium2.PdfDocument(path), 1):
        width, height = page.get_size()
        inside = page.get_textpage().get_text_bounded(bottom=height * FOOTER, top=height * (1 - HEADER))
        picture = page.render(scale=2).to_pil().convert("RGB")
        picture = picture.crop((0, int(picture.height * HEADER), picture.width, int(picture.height * (1 - FOOTER))))
        pages.append((number, inside, picture))
    texts = await asyncio.gather(*[read_page(path.name, *page, busy) for page in pages], return_exceptions=True)
    return [(page[0], text) for page, text in zip(pages, texts)]


async def read_page(name, number, inside, picture, busy):
    file = io.BytesIO()
    picture.save(file, "PNG")
    page_hash = hashlib.sha256(READ.encode() + get_setting("QWEN_MODEL", model.MODELS["QWEN"]).encode() + file.getvalue()).hexdigest()
    known = await asyncio.to_thread(known_page, page_hash)
    if known is not None:
        return known
    async with busy:
        image = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(file.getvalue()).decode()}}
        problem = None
        for _ in range(2):
            answer = await model.ask("QWEN", [{"role": "system", "content": READ}, {"role": "user", "content": [image]}])
            text = clean(json.loads(answer, strict=False)["markdown"])
            seen = await asyncio.to_thread(ocr, picture)
            problem = difference(inside, seen, text)
            if not problem:
                break
        else:
            raise ReadingError(f"{name}, page {number}: {problem}")
    await asyncio.to_thread(remember_page, page_hash, text)
    return text


def ocr(picture):
    file = io.BytesIO()
    ImageOps.autocontrast(ImageOps.grayscale(picture)).save(file, "PNG")
    return subprocess.run(["tesseract", "stdin", "stdout"], input=file.getvalue(), capture_output=True, timeout=60, check=True).stdout.decode()


def clean(text):
    text = text.replace("\u00a0", " ").replace("\u00ad", "")
    text = re.sub(r"<sup>(.*?)</sup>|([⁰¹²³⁴-⁹]+)", lambda mark: f"({mark[1] or unicodedata.normalize('NFKC', mark[2])})", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# 2. Check


def numbers(text):
    return Counter(number.strip(".,") for number in re.findall(r"\d[\d.,]*", text))


def difference(inside, seen, written):
    """In rules, a wrong number is the worst mistake. None if all is well."""
    is_scan = len(inside.strip()) < 30
    truth, ours = numbers(seen if is_scan else inside), numbers(written)
    missing = truth - ours
    # A picture in a normal PDF has numbers that are not in the PDF's own text, but OCR sees them.
    invented = [number for number in ours if number not in truth and number not in numbers(seen)]
    if missing or invented:
        return f"numbers missing: {sorted(missing)}, numbers that are not on the page: {invented}"
    words = lambda text: set(re.findall(r"[a-z]{4,}", text.lower()))
    lost = words(seen if is_scan else inside) - words(written)
    if len(lost) > 0.05 * len(words(seen if is_scan else inside)):
        return f"words missing: {sorted(lost)[:10]}"
    return None


# 3. Cut


by_heading = MarkdownHeaderTextSplitter([("#", "chapter"), ("##", "section")])
by_size = RecursiveCharacterTextSplitter(chunk_size=PIECE, chunk_overlap=OVERLAP, separators=["\n\n", "\n", ". ", " "], keep_separator="end")


def fix_headings(pages):
    """Qwen finds the headings, but not always their level. Their numbers are more reliable:
    "5." and "Appendix A." are chapters, "5.1" is a section. Without numbers, the first heading is the chapter."""
    fixed, has_chapter = [], False
    for number, text in pages:
        lines = text.split("\n")
        first = next((line for line in lines if line.strip()), "")
        if re.fullmatch(r"#*\s*(table of )?contents", first.strip(), re.I):
            continue
        for at, line in enumerate(lines):
            marked = re.match(r"#+\s+(.*)", line)
            title = (marked[1] if marked else line).strip().strip("*").strip()
            is_title = marked or (len(title) < 90 and not title.endswith((".", ":", "|")))
            if is_title and re.match(r"\d+\.\d+\.?\s+\S", title):
                lines[at] = f"\n## {title}\n"
            elif re.match(r"(\d+|Appendix [A-Z])\.\s+\S", title) and (marked or (is_title and line is first)):
                lines[at], has_chapter = f"\n# {title}\n", True
            elif marked:
                lines[at], has_chapter = f"\n{'##' if has_chapter else '#'} {title}\n", True
        fixed.append((number, "\n".join(lines).strip()))
    return fixed


def cut(info, pages):
    text = "\n\n".join(f"[page {number}]\n\n{text}" for number, text in fix_headings(pages))
    pieces, page = [], 1
    for part in by_heading.split_text(text):
        marks = re.findall(r"\[page (\d+)\]", part.page_content)
        body = re.sub(r"\[page \d+\]\s*", "", part.page_content).strip()
        # A mark at the end belongs to the next section.
        starts_with_mark = part.page_content.startswith("[page")
        first = int(marks[0]) if marks and starts_with_mark else page
        page = int(marks[-1]) if marks else page
        chapter = without_number(part.metadata.get("chapter", ""))
        if not body or not chapter:  # the cover is no rule
            continue
        section = without_number(part.metadata.get("section", chapter))
        for piece in cut_section(body):
            pieces.append({**info, "chapter": chapter, "section": section, "page": first, "text": piece, "whole_section": body})
    for piece in pieces:
        piece["hash"] = fingerprint(piece)
    return list({piece["hash"]: piece for piece in pieces}.values())


def without_number(title):
    return re.sub(r"^(Appendix [A-Z]\.|\d+(\.\d+)*\.?)\s+", "", title).strip()


def cut_section(body):
    """Text by paragraph and sentence. Tables by row, and every piece gets the first row with the names again."""
    pieces = []
    for block in re.split(r"((?:^\|.*\|[ ]*$\n?)+)", body, flags=re.M):
        if block.startswith("|") and len(block) > PIECE:
            head, line, *rows = block.strip().split("\n")
            group = []
            for row in rows:
                if group and len("\n".join([head, line, *group, row])) > PIECE:
                    pieces.append("\n".join([head, line, *group]))
                    group = []
                group.append(row)
            pieces.append("\n".join([head, line, *group]))
        elif block.strip():
            pieces.append(block.strip())
    # Small neighbors go together, so a table keeps the sentence before it.
    joined = []
    for piece in pieces:
        if joined and len(joined[-1]) + len(piece) + 2 <= PIECE:
            joined[-1] += "\n\n" + piece
        else:
            joined.append(piece)
    return [small for piece in joined for small in (by_size.split_text(piece) if len(piece) > PIECE and not piece.startswith("|") else [piece])]


def fingerprint(piece):
    parts = [piece[name] for name in ("file", "title", "chapter", "section", "text", "whole_section")]
    return hashlib.sha256(json.dumps([*parts, get_setting("EMBED_MODEL", model.MODELS["EMBED"])]).encode()).hexdigest()


def text_to_embed(piece):
    """With the titles, because "Wait 7 days" alone doesn't say what it is about."""
    return f"{piece['title']} > {piece['chapter']} > {piece['section']}\n{piece['text']}"


# 4. and 5. Embed and save


def known_page(page_hash):
    with reading() as db:
        row = db.execute("SELECT text FROM policy_pages WHERE page_hash = %s", (page_hash,)).fetchone()
        return row and row["text"]


def remember_page(page_hash, text):
    with database() as db:
        db.execute("INSERT INTO policy_pages VALUES (%s, %s) ON CONFLICT DO NOTHING", (page_hash, text))


def saved_hashes():
    with reading() as db:
        return {row["hash"] for row in db.execute("SELECT hash FROM policy_pieces WHERE removed_at IS NULL")}


async def ingest(folder, allow_big_removal=False):
    """All or nothing: a search never sees half of a new version."""
    folder = Path(folder)
    with database() as db:
        db.execute(TABLES)
    catalog = json.loads((folder / "catalog.json").read_text())
    busy = asyncio.Semaphore(6)
    contents = await asyncio.gather(*[read_file(folder / entry["file"], busy) for entry in catalog])
    problems = [str(text) for pages in contents for _, text in pages if isinstance(text, Exception)]
    if problems:
        raise ReadingError("\n".join(problems))
    pieces = {piece["hash"]: piece for entry, pages in zip(catalog, contents) for piece in cut(entry, pages)}

    before = await asyncio.to_thread(saved_hashes)
    new = [piece for hash_, piece in pieces.items() if hash_ not in before]
    gone = before - pieces.keys()
    if len(gone) > len(before) / 2 and not allow_big_removal:
        raise ReadingError(f"This would remove {len(gone)} of {len(before)} pieces. If that is right, run it again with --yes.")
    for start in range(0, len(new), 50):
        group = new[start : start + 50]
        for piece, numbers_ in zip(group, await model.embed([text_to_embed(piece) for piece in group])):
            piece["embedding"] = str(numbers_)
    await asyncio.to_thread(save, pieces, new, gone)
    return {"pieces": len(pieces), "new": len(new), "removed": len(gone)}


def save(pieces, new, gone):
    now = time.time()
    with database() as db:
        db.execute("SELECT pg_advisory_xact_lock(2)")  # one at a time
        db.execute("UPDATE policy_pieces SET removed_at = %s WHERE removed_at IS NULL AND hash = ANY(%s)", (now, list(gone)))
        names = ("file", "title", "chapter", "section", "page", "version", "valid_from", "valid_to", "text", "whole_section", "hash", "embedding")
        used = get_setting("EMBED_MODEL", model.MODELS["EMBED"])
        db.cursor().executemany(
            f"INSERT INTO policy_pieces ({', '.join(names)}, embedding_model, saved_at) VALUES ({', '.join(['%s'] * (len(names) + 2))}) ON CONFLICT DO NOTHING",
            [(*(piece[name] for name in names), used, now) for piece in new],
        )
        # Dates, versions and page numbers can change while the text stays the same.
        db.cursor().executemany(
            "UPDATE policy_pieces SET page = %s, version = %s, valid_from = %s, valid_to = %s WHERE hash = %s AND removed_at IS NULL",
            [(piece["page"], piece["version"], piece["valid_from"], piece["valid_to"], hash_) for hash_, piece in pieces.items()],
        )


if __name__ == "__main__":
    try:
        print(asyncio.run(ingest(sys.argv[1], "--yes" in sys.argv)))
    except (ReadingError, model.ModelError) as error:
        sys.exit(f"Nothing was changed. {error}")
