"""A pretend world for testing and training the choice of tools: no database, no tool server.

The model sees exactly the same tools as in the real shop (their names, descriptions and values come
from backend/tools_server.py). Only the results come from here: a pretend customer with payments,
disputes and receipts, and our real rules, kept in memory.
"""

import asyncio
import json
import os
import random
import sys
from contextvars import ContextVar
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).parent
os.environ.setdefault("TOOLS_KEY", "only-for-the-pretend-world-" * 2)
sys.path.insert(0, str(HERE.parent / "backend"))
import model  # noqa: E402
import policy_search  # noqa: E402
import research  # noqa: E402
import tools_client  # noqa: E402
import tools_server  # noqa: E402
from agent_tools import DAYS_OFF, same_merchant  # noqa: E402

customer = ContextVar("customer")  # every question can have its own customer
used = ContextVar("used")  # the tools that were called: [(name, values), ...]
RULES = HERE / "rules.json"  # made by make_rules(): the pieces of our handbook, with their vectors
rules = []


today = ContextVar("today", default=date(2026, 12, 30))  # always the same day, so the test never changes


class PretendDate(date):
    @classmethod
    def today(cls):
        return today.get()


research.date = PretendDate


def day(ago):
    return (today.get() - timedelta(days=ago)).isoformat()


def payment(order, day, amount, status, product, merchant):
    return {"order": order, "date": day, "amount": amount, "status": status, "items": [{"name": product, "merchant": merchant, "quantity": 1}]}


def usual_customer():
    """The customer of the test. Always the same."""
    dispute = lambda order, product, merchant, amount, problem, opened, status, closed, person: {
        "order": order, "products": [product], "merchant": merchant, "amount": amount, "problem": problem,
        "opened": opened, "status": status, "closed": closed, "a_person_decides": person}
    file = lambda name, facts=None, rejected=None, look=False: {"name": name, "facts": facts, "rejected": rejected, "a_person_must_look": look}
    return {
        "payments": [
            payment(11, "2026-12-21", 54.0, "paid", "Wireless headphones", "Best Buy"),
            payment(12, "2026-12-10", 32.4, "paid", "Desk lamp", "Ikea"),
            payment(13, "2026-11-19", 86.4, "refunded", "Rain jacket", "REI"),
            payment(14, "2026-12-05", 249.99, "paid", "Coffee machine", "Target"),
            payment(15, "2026-11-02", 118.8, "paid", "Running shoes", "Nike"),
            payment(16, "2026-12-27", 43.19, "paid", "Backpack", "Amazon"),
        ],
        "disputes": [
            dispute(12, "Desk lamp", "Ikea", 32.4, "The lamp arrived with a broken foot", "2026-12-18", "waiting", None, True),
            dispute(13, "Rain jacket", "REI", 86.4, "I got the wrong color", "2026-11-25", "refunded", "2026-11-30", False),
            dispute(15, "Running shoes", "Nike", 118.8, "The sole came off after two weeks", "2026-11-20", "rejected", "2026-12-22", True),
        ],
        "older": "In summer 2026: a broken blender ($61, refunded) and a book that never arrived ($18, rejected).",
        "uploads": [{"status": "done", "files": [
            file("receipt.jpg", {"merchant": "Best Buy", "date": "2026-12-21", "total": 50.0, "items": [{"name": "Wireless headphones", "price": 46.3}]}),
            file("box.png", rejected="We couldn't read any text in this picture."),
        ]}],
    }


async def make_rules():
    """Once: cuts the pages that we have read already, and gets their vectors."""
    import policies

    folder = HERE.parent / "policies"
    pages = json.loads(Path(os.environ["PAGES"]).read_text())  # page_hash -> text, saved by an earlier ingestion
    known = {page["page_hash"]: page["text"] for page in pages}
    policies.known_page = known.get
    pieces = []
    for entry in json.loads((folder / "catalog.json").read_text()):
        pieces += policies.cut(entry, await policies.read_file(folder / entry["file"], asyncio.Semaphore(1)))
    for start in range(0, len(pieces), 50):
        group = pieces[start : start + 50]
        for piece, numbers in zip(group, await model.embed([policies.text_to_embed(piece) for piece in group])):
            piece["embedding"] = [round(n, 5) for n in numbers]
    for number, piece in enumerate(pieces, 1):
        piece["id"] = number
    RULES.write_text(json.dumps(pieces))
    return len(pieces)


def all_rules():
    if not rules:
        rules.extend(json.loads(RULES.read_text()))
    return rules


async def search(question, payment_date):
    when = payment_date or today.get().isoformat()
    (numbers,) = await model.embed([policy_search.TASK + question])
    valid = [r for r in all_rules() if r["valid_from"] <= when and (not r["valid_to"] or r["valid_to"] >= when)]
    valid.sort(key=lambda r: -sum(a * b for a, b in zip(numbers, r["embedding"])))
    found = []
    for r in valid:
        if len(found) < 4 and not any(r["section"] == f["section"] and r["file"] == f["file"] for f in found):
            found.append(r)
    return {"rules": [{"id": r["id"], "chapter": r["chapter"], "section": r["section"], "rule": r["whole_section"], "source": f"{r['title']}, version {r['version']}, page {r['page']}"} for r in found]}


async def run(name, values):
    who = customer.get()
    try:
        if name == "search_policy":
            return await search(str(values["question"]), values.get("payment_date"))
        if name == "add_days":
            result = date.fromisoformat(values["day"]) + timedelta(days=int(values["days"]))
            return {"date": result.isoformat(), "days_from_today": (result - today.get()).days}
        if name == "check_transaction":
            wanted = date.fromisoformat(values["date"])
            fits = lambda p: (abs((date.fromisoformat(p["date"]) - wanted).days) <= DAYS_OFF and abs(p["amount"] - float(values["amount"])) < 0.005
                              and any(same_merchant(values["merchant"], i["merchant"]) for i in p["items"]))
            return {"matches": [p for p in who["payments"] if fits(p)]}
        if name == "past_disputes":
            values["question"]
            return {"older_than_90_days": who["older"], "disputes": who["disputes"][:3]}
        if name == "evidence_result":
            return {"uploads": who["uploads"]}
        return {"error": f"Unknown tool: {name}"}
    except (KeyError, ValueError, TypeError) as error:
        return {"error": f"Wrong values: {type(error).__name__} {error}"}


tool_list = []


async def list_tools(user_id, chat_id):
    if not tool_list:
        for tool in await tools_server.server.list_tools():
            schema = getattr(tool, "input_schema", None) or tool.inputSchema
            tool_list.append({"type": "function", "function": {"name": tool.name, "description": tool.description, "parameters": schema}})
    return tool_list


async def use_tools(user_id, chat_id, calls):
    used.get().extend(calls)
    return await asyncio.gather(*[run(name, dict(values)) for name, values in calls])


tools_client.list_tools = list_tools
tools_client.use_tools = use_tools


async def ask(question, who=None, payment_date=None, case=None):
    """One question to the agent in this world. Returns (outcome, tools used)."""
    customer.set(who or usual_customer())
    used.set([])
    outcome = await research.find_answer(1, 1, question, question, payment_date, None, case)
    return outcome, used.get()
