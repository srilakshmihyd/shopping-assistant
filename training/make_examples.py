"""Makes the training examples: a big model (GPT-OSS 120b) solves invented cases, our code keeps the good ones.

    python training/make_examples.py 1400 training/examples.jsonl 2.00      (never spends more than $2.00)

1. Our code invents a customer and a case, so it knows which tools and which answer are right.
2. The big model writes the message like a real customer, and then solves it.
3. Our code checks the tools, the values and the answer. The big model checks that nothing is invented.
   A solution that fails is thrown away.
"""

import asyncio
import json
import random
import re
import sys
from collections import Counter
from contextvars import ContextVar
from datetime import date, timedelta
from pathlib import Path

import tool_test
import world
from tool_test import CHECK, DAYS, FILES, PAST, RULES, on

SHOPS = {
    "Walmart": ["Toaster", "Bath towels", "Storage box"], "Costco": ["Air fryer", "Office chair"], "Apple": ["Phone case", "USB-C charger"],
    "Sephora": ["Face cream", "Perfume"], "Home Depot": ["Cordless drill", "Garden hose"], "Zara": ["Wool coat", "Blue jeans"],
    "Lego": ["Castle set"], "GameStop": ["Game controller"], "Wayfair": ["Coffee table", "Floor rug"], "Petco": ["Dog bed", "Cat tree"],
    "Adidas": ["Football boots", "Track pants"], "Barnes & Noble": ["Cookbook", "Puzzle"], "Dyson": ["Hair dryer"], "Macy's": ["Leather handbag", "Bed sheets"],
}
PROBLEMS = ["It arrived broken", "I got the wrong size", "The package never arrived", "I was charged twice", "One part was missing", "The total on my receipt is lower"]
STYLES = [
    "all lowercase, two typos, no greeting, no question mark", "very short, like a text message to a friend: u, ur, pls", "annoyed, first a short complaint, then the question", "English is not their first language: small grammar mistakes",
    "one plain sentence, no greeting", "in a hurry, words are missing", "polite and complete", "starts in the middle, as if we already know them", "a bit too long, with one detail that doesn't matter", "worried, two short sentences", "written on a phone, wrong autocorrect in one word",
]
NOT_OURS = ["loyalty points", "gift wrapping", "jobs at the shop", "student discounts", "store opening hours", "phone repair", "price matching with other shops", "shipping to another country", "paying in installments", "the weather"]
OVER = re.compile(r"passed|expired|\bover\b|ended|no longer|too late|already|\bwas\b|past the|\bclosed\b|not possible anymore", re.I)  # the answer says that the time is over
hint = ContextVar("hint", default="")
trace = ContextVar("trace")

spent = [0.0]
world.research.MOST_SECONDS = 120  # nobody is waiting for the answer here
real_ask = world.model.ask_with_tools
real_count = world.model.agent_metrics.count_usage


def count_usage(which, usage):
    spent[0] += usage.get("cost") or 0
    real_count(which, usage)


world.model.agent_metrics.count_usage = count_usage


async def ask_and_remember(which, messages, tools, max_tokens=4000):
    """The hint helps only the teacher. It is not in the example that we keep."""
    first = {**messages[0], "content": messages[0]["content"] + hint.get()}
    answer = await real_ask(which, [first, *messages[1:]], tools, max_tokens)
    trace.get()[:] = [*messages, answer]
    return answer


world.model.ask_with_tools = ask_and_remember


def invent_customer(r, now):
    ago = lambda days: (now - timedelta(days=days)).isoformat()
    price = lambda: round(r.choice([r.uniform(8, 99), r.uniform(8, 99), r.uniform(100, 499), r.uniform(500, 900)]), 2)
    payments, disputes = [], []
    for number, shop in enumerate(r.sample(list(SHOPS), r.randint(4, 6)), r.randint(20, 900)):
        days = r.randint(2, 75)
        payments.append(world.payment(number, ago(days), price(), "paid", r.choice(SHOPS[shop]), shop))
        if len(disputes) < 3 and days > 6 and r.random() < 0.6:
            status = r.choice(["waiting", "refunded", "rejected"])
            opened = r.randint(3, days - 2)
            payments[-1]["status"] = "refunded" if status == "refunded" else "paid"
            item = payments[-1]["items"][0]
            disputes.append({
                "order": number, "products": [item["name"]], "merchant": shop, "amount": payments[-1]["amount"], "problem": r.choice(PROBLEMS), "opened": ago(opened),
                "status": status, "closed": None if status == "waiting" else ago(r.randint(0, opened - 1)), "a_person_decides": status != "refunded" and r.random() < 0.6})
    bill = r.choice(payments)
    facts = {"merchant": bill["items"][0]["merchant"], "date": bill["date"], "total": round(bill["amount"] - r.choice([0, 0, 5, 12.5]), 2), "items": []}
    files = [{"name": r.choice(["receipt.jpg", "IMG_2041.png", "bill.pdf"]), "facts": facts, "rejected": None, "a_person_must_look": False}]
    if r.random() < 0.4:
        files.append({"name": "photo2.jpg", "facts": None, "rejected": r.choice(["The file is bigger than 10 MB.", "The picture is too blurry to read."]), "a_person_must_look": False})
    return {"payments": payments, "disputes": disputes, "older": None, "uploads": [{"status": "done", "files": files}]}


def plus(day, days):
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def limit(payment_day):
    return 60 if payment_day >= "2026-12-01" else 30


def invent_case(r, kind, who, now):
    """What the customer wants to know, the facts to mention, and what is right. None: this customer doesn't fit."""
    p = r.choice(who["payments"])
    shop, product = p["items"][0]["merchant"], p["items"][0]["name"]
    named = {CHECK: {"merchant": shop, "date": p["date"], "amount": p["amount"]}}
    facts = f"the payment: {shop}, ${p['amount']:.2f}, {date.fromisoformat(p['date']):%B %d, %Y} (all three must be in the message)"
    pick = lambda *status: next((d for d in r.sample(who["disputes"], len(who["disputes"])) if not status or d["status"] in status), None)
    if kind == "payment + rule + date":
        last = plus(p["date"], limit(p["date"]))
        return dict(wants="the last day on which this payment can be disputed", facts=facts, need=[CHECK, RULES, DAYS], may=[PAST], answer=on(last), values={**named, DAYS: {"date": last}, RULES: {"payment_date": p["date"]}},
                    hint="First look the payment up with check_transaction, because the customer named merchant, date and amount.")
    if kind == "payment is not there":
        other = r.choice([s for s in SHOPS if s not in {x["items"][0]["merchant"] for x in who["payments"]}])
        day, amount = (now - timedelta(days=r.randint(1, 40))).isoformat(), round(r.uniform(9, 300), 2)
        return dict(wants="whether this payment was made in this shop", facts=f"the payment: {other}, ${amount:.2f}, {date.fromisoformat(day):%B %d, %Y} (all three must be in the message)", need=[CHECK], may=[], values={CHECK: {"merchant": other, "date": day, "amount": amount}},
                    answer=r"\bno\b|\bnot\b|n['’]t", hint="No matches is a clear answer too: say that we have no such payment (customer_data is true).")
    if kind == "payment + rule":
        amount = p["amount"]
        return dict(wants="who will decide if they dispute this payment", facts=facts, need=[CHECK, RULES], may=[PAST], values={**named, RULES: {"payment_date": p["date"]}}, answer=r"senior" if amount >= 500 else r"human|person|agent" if amount >= 100 else r"assistant|\bI\b|automatic",
                    hint="First look the payment up with check_transaction, because the customer named merchant, date and amount. Then search once for: who decides about a dispute, by the amount of the payment.")
    if kind == "my dispute":
        d = pick()
        if not d:
            return None
        wants, answer = r.choice([("how this dispute ended, or whether it is still open", {"waiting": r"wait|open|review|progress|person|agent", "refunded": "refund", "rejected": "reject"}[d["status"]]), ("on which day they opened this dispute", on(d["opened"])), ("how much money this dispute is about", re.escape(f"{d['amount']:g}"))])
        return dict(wants=wants, facts=f"the dispute, only by the product ({d['products'][0]}) or a loose word for it", need=[PAST], may=[], values={}, answer=answer, hint="Only the customer's disputes are needed here, not the rules.")
    if kind == "my dispute + rule + date":
        d = pick("rejected")
        if not d:
            return None
        last = plus(d["closed"], 14)
        return dict(wants="the last day on which they can appeal this rejected dispute", facts=f"the product of the dispute: {d['products'][0]} (they don't say on which day it was rejected)", need=[PAST, RULES, DAYS], may=[], values={DAYS: {"date": last}}, answer=on(last),
                    hint="Look up the dispute first, to know the day of the decision.")
    if kind == "my files":
        f = who["uploads"][0]["files"]
        choices = [("which total was read on the receipt they uploaded", re.escape(f"{f[0]['facts']['total']:g}")), ("which store was read on the receipt they uploaded", re.escape(f[0]["facts"]["merchant"])), ("how many files they uploaded in this chat", r"\b(1|one)\b" if len(f) == 1 else r"\b(2|two)\b")]
        if len(f) > 1:
            choices.append(("why one of their files was not accepted", r"10 ?MB|big|large" if "MB" in f[1]["rejected"] else r"blur"))
        wants, answer = r.choice(choices)
        return dict(wants=wants, facts="nothing else", need=[FILES], may=[], values={}, answer=answer, hint="Only the uploaded files are needed here, not the rules.")
    if kind == "rule":
        rule = r.choice([x for x in world.all_rules() if not x["valid_to"] and len(x["whole_section"]) > 90 and x["section"] not in ("Glossary", "Example cases", "Tone", "Quality review", "Record of the case", "Purpose", "Scope", "Roles", "Limits and refund times", "Delivery times")])
        return dict(wants=f"something that this rule answers (choose one detail; never mention that there is a rule):\n{rule['section']}: {rule['whole_section'][:1200]}", facts="no names, dates or amounts of a payment", need=[RULES], may=[DAYS], values={}, answer=r"\w", section=rule["section"], hint="")
    if kind == "rule + date":
        what, days = r.choice([("they got a damaged product and want to know the last day to tell the shop. They say on which day it was delivered", 14), ("the shop asked them to send the product back, and they want to know the last day to send it. They say on which day the shop asked", 10)])
        day = (now - timedelta(days=r.randint(0, 6))).isoformat()
        return dict(wants=what, facts=f"that day: {date.fromisoformat(day):%B %d}", need=[RULES, DAYS], may=[], values={DAYS: {"date": plus(day, days)}}, answer=on(plus(day, days)), hint="")
    if kind == "known already":
        d = pick()
        if not d:
            return None
        wants, answer = r.choice([("on which day this was opened", on(d["opened"])), ("which store this is about", re.escape(d["merchant"])), ("which problem they reported", r"\w")])
        case = json.dumps({"product": d["products"][0], **{k: d[k] for k in ("merchant", "amount", "problem", "opened", "status")}})
        return dict(wants=wants, facts="nothing: they say 'this one' or 'this case'", need=[], may=[], values={}, answer=answer, case=case, hint="The dispute of this chat already tells the answer.")
    if kind == "payment is there":
        return dict(wants="what they bought with this payment", facts=facts, need=[CHECK], may=[PAST], values=named, answer=re.escape(product.split()[-1]), hint="Only the payment is needed here, not the rules.")
    if kind == "a fact is missing":
        some = r.choice([f"{shop} and ${p['amount']:.2f}", f"only the store: {shop}", f"only the amount: ${p['amount']:.2f}"])
        return dict(wants="how long they can still dispute a payment", facts=f"{some}. They forget to say the date of the payment", need=[RULES], may=[DAYS, PAST, FILES], values={}, answer=r"30|60", hint="Never invent a missing date. Without it you can't look the payment up.")
    if kind == "payment of the chat":
        new = limit(p["date"]) == 60
        last = plus(p["date"], limit(p["date"]))
        wants, answer, need, values = r.choice([
            ("the last day on which they can dispute it", on(last), [RULES, DAYS], {DAYS: {"date": last}}), ("the last day on which they can dispute it", on(last), [RULES, DAYS], {DAYS: {"date": last}}),
            ("how many files they can send as evidence", r"4|four" if new else r"\b1\b|one", [RULES], {}), ("whether a PDF is fine as evidence", r"yes|can" if new else r"\bno\b|only|\bnot\b|n['’]t", [RULES], {})])
        return dict(wants=wants, facts="nothing: they say 'it' or 'this payment'", need=need, may=[DAYS], values={RULES: {"payment_date": p["date"]}, **values}, answer=answer, payment_date=p["date"], hint="Search the rules with the date of the payment.")
    if kind == "two questions":
        d = pick()
        if not d:
            return None
        rule, answer = r.choice([("how long a refund takes on a prepaid card", r"10 to 14|10[-–]14"), ("how long a refund takes on a debit card", r"7 to 10|7[-–]10"), ("for how long we keep uploaded files", "90")])
        return dict(wants=f"two things: whether their dispute about the {d['products'][0]} is still open, and {rule}", facts="only the product", need=[PAST, RULES], may=[], values={}, answer=answer, hint="")
    if kind == "not in the rules":
        return dict(wants=f"something about: {r.choice(NOT_OURS)}", facts="nothing else", need=[], may=[RULES], values={}, answer=False, hint="")


KINDS = {  # how many of 100. More of what the small model does badly
    "payment + rule + date": 13, "payment + rule": 11, "payment is not there": 9, "payment is there": 5, "a fact is missing": 6, "my dispute": 13, "my dispute + rule + date": 6,
    "my files": 8, "rule": 10, "rule + date": 6, "payment of the chat": 5, "known already": 3, "not in the rules": 3, "two questions": 2,
}


async def nothing_invented(question, now, case, messages, answer):
    """The second check. Returns "" or what is wrong."""
    results = [m["content"] for m in messages if m["role"] == "tool"]
    text = f"""Check an answer of a shop's help chat. Today is {now}.
Question: {question}
What the assistant knew: {case.get('case') or ''} {'the payment is from ' + case['payment_date'] if case.get('payment_date') else ''}
Results of its tools: {' '.join(results)}
Its answer: {answer}
It is good only if every statement in the answer follows from the results or from what it knew, nothing important is wrong or misleading (also words like "could have" for something that is still possible today), and it answers the question.
Answer only with JSON: {{"good": true or false, "why": "short"}}"""
    verdict = json.loads(await world.model.ask("BRAIN", [{"role": "user", "content": text}]))
    return "" if verdict["good"] is True else f"second check: {verdict.get('why')}"


async def write_question(r, case):
    text = f"""Write one message that a customer sends to the help chat of a shop.
They want to know: {case['wants']}
Facts to mention: {case['facts']}
Style: {r.choice(STYLES)}
The message must ask only that. Don't add other facts or numbers. Answer only with JSON: {{"message": "..."}}"""
    return json.loads(await world.model.ask("BRAIN", [{"role": "user", "content": text}]))["message"]


async def make(seed, places, most):
    r = random.Random(seed)
    kind = r.choices(list(KINDS), list(KINDS.values()))[0]
    async with places:
        if spent[0] >= most:
            return None
        now = date(2026, 12, 8) + timedelta(days=r.randint(0, 110))
        world.today.set(now)
        case = None
        while not case:
            who = invent_customer(r, now)
            case = invent_case(r, kind, who, now)
        example = {"kind": kind, "seed": seed, "today": now.isoformat()}
        try:
            question = await write_question(r, case)
            last = case["values"].get(DAYS, {}).get("date", "9999")
            hint.set("\n" + case["hint"] + (" If the last day is before today, say clearly that the time is over." if last < now.isoformat() else ""))
            trace.set([])
            outcome, calls = await world.ask(question, who, case.get("payment_date"), case.get("case"))
        except Exception as error:
            return {**example, "bad": f"error {type(error).__name__}"}
        score = tool_test.score({"need": case["need"], "may": case["may"], "values": case["values"], "answer": case["answer"]}, calls, outcome["answer"], outcome["known"], 0)
        bad = [name for name in ("needed", "no_extra", "values_ok", "answer_ok") if not score[name]]
        if case.get("section") and not any(source.startswith(case["section"]) for source in outcome["sources"]):
            bad.append("other rule")
        if sum(name == RULES for name, _ in calls) > 2:
            bad.append("too many searches")
        last = case["values"].get(DAYS, {}).get("date")
        if last and (last < now.isoformat()) != bool(OVER.search(outcome["answer"])):
            bad.append("over or not over")
        if not bad and outcome["known"]:
            try:
                bad = [x for x in [await nothing_invented(question, now, case, trace.get(), outcome["answer"])] if x]
            except Exception as error:
                bad = [f"error {type(error).__name__}"]
        return {**example, "question": question, "tools": calls, "answer": outcome["answer"], "bad": ", ".join(bad), "messages": trace.get()}


async def main(count, path, most):
    places = asyncio.Semaphore(48)
    results = []
    with open(path, "w") as file:  # every example is saved at once, so nothing is lost if this stops
        for work in asyncio.as_completed([make(seed, places, most) for seed in range(count)]):
            if example := await work:
                results.append(example)
                file.write(json.dumps(example, ensure_ascii=False) + "\n")
                file.flush()
    print(f"made {len(results)}, good {sum(not x['bad'] for x in results)}, cost ${spent[0]:.3f}")
    print(Counter(x["bad"].split(":")[0] for x in results if x["bad"]))
    print("good of each kind:", dict(Counter(x["kind"] for x in results if not x["bad"])))


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]), sys.argv[2], float(sys.argv[3])))
