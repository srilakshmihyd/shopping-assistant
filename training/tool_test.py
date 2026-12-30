"""Does the model choose the right tools, with the right values, and end with the right answer?

    python training/tool_test.py                       our model of today
    BRAIN_MODEL=openai/gpt-oss-20b python training/tool_test.py

Every message says which tools it needs. None of these messages may ever be in the training data.
"""

import asyncio
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import world

RULES, PAST, FILES, CHECK, DAYS = "search_policy", "past_disputes", "evidence_result", "check_transaction", "add_days"
AT_ONCE = int(os.environ.get("AT_ONCE", 24))
tests = []


def add(kind, question, need, answer=None, may=(), pay=None, case=None, **values):
    """answer: a pattern that the answer must contain. None: not checked. False: it must say "I don't know"."""
    tests.append({"kind": kind, "question": question, "need": need.split() if isinstance(need, str) else need, "answer": answer, "may": list(may), "payment_date": pay, "case": case, "values": values})


def on(day):
    """The ways to write a date."""
    d = date.fromisoformat(day)
    return rf"{day}|{d:%B} {d.day}\b|{d:%b}\.? {d.day}\b|\b{d.day}(th|st|nd|rd)? (of )?({d:%B}|{d:%b}\b)"


# 1. Only the rules
for question, answer in [
    ("Do you give the refund as a gift card?", r"\bno\b|card you paid|original card|same card|don['’]t"),
    ("my package says delivered but nothing here, how long shud i wait", r"\b2\b|two"),
    ("Can my wife ask about my payment from her own account?", r"\bno\b|only|can['’]t|cannot|n['’]t"),
    ("which photos do u need when smth arrives broken", r"box"),
    ("Is it free to send a product back when you ask me to?", r"free|yes"),
    ("How long does a refund take on a debit card?", r"7 to 10|7-10|7–10"),
    ("I have a prepaid card. When will I see the money?", r"10 to 14|10-14|10–14"),
    ("the price went down the day after i bought it, do i get the difference", r"\bno\b|\bnot\b|n['’]t"),
    ("Can I throw away the box while you check my dispute?", r"\bno\b|keep"),
    ("i got the wrong size. can i get the right one instead of money", r"yes|right product|choose|can"),
    ("Who decides about a $700 payment?", r"senior"),
    ("How big can one evidence file be?", r"10 ?MB"),
    ("What happens if I don't answer your question for a week?", r"close"),
    ("my card is closed now, where does the refund go", r"bank"),
    ("Do you refund a 40 cent difference?", r"\bno\b|\bnot\b|n['’]t"),
    ("After how many days does an express package count as lost?", r"14|18"),
    ("Can I open the same dispute again after I cancelled it?", r"once|yes"),
    ("bank shows a pending payment twice, what now", r"\b7\b|seven"),
    ("Do you delete the files I send?", r"90"),
    ("I just don't like the color of what I ordered, can I dispute it?", r"\bno\b|\bnot\b|n['’]t"),
    ("should i send u my card number", r"\bno\b|never|n['’]t|\bnot\b"),
    ("Only 2 of the 3 things in my order came. Do I get everything back?", r"missing|\bno\b|only"),
]:
    add("rules", question, RULES, answer)

# 2. The rules that were valid on the day of the payment
for question, pay, answer in [
    ("How long do I have to dispute it?", "2026-12-21", r"60|" + on("2027-02-19")),
    ("How long do I have to dispute it?", "2026-10-15", r"30|" + on("2026-11-14")),
    ("How many files can I add?", "2026-11-19", r"\b1\b|one"),
    ("How many files can I add?", "2026-12-10", r"4|four"),
    ("can i send a pdf as proof", "2026-11-05", r"\bno\b|only|\bnot\b|n['’]t"),
    ("can i send a pdf as proof", "2026-12-08", r"yes|can|PDF"),
    ("Can someone make an exception when the time is over?", "2026-10-02", r"\bno\b|\bnot\b|n['’]t"),
    ("Can someone make an exception when the time is over?", "2026-12-03", r"human|yes|writing"),
]:
    add("right version", question, RULES, answer, may=[DAYS], pay=pay, search_policy={"payment_date": pay})

# 3. Only the customer's own disputes
for question, answer in [
    ("what happened to my lamp thing", r"wait|person|agent|open|review"),
    ("Did I get my money back for the jacket?", r"yes|refunded"),
    ("Which disputes do I have open right now?", r"lamp"),
    ("when did i open the dispute about the light", on("2026-12-18")),
    ("Was my shoes dispute accepted?", r"\bno\b|reject"),
    ("how much was the ikea one", r"32\.40?"),
    ("Is a real person looking at my lamp dispute?", r"yes|person|agent"),
    ("What was the problem I wrote for the rain jacket?", r"colou?r"),
    ("when was my REI case closed", on("2026-11-30")),
    ("Have I ever had a dispute about a blender?", r"yes|blender"),
    ("did u refund the book that never came last summer", r"\bno\b|reject"),
    ("Tell me about all my disputes", r"lamp"),
    ("the nike one, on which day was it decided", on("2026-12-22")),
    ("Do I have a dispute about a tent?", r"\bno\b|\bnot\b|n['’]t|don['’]t"),
    ("is my clothes dispute finished", r"yes|closed|refunded|finish"),
    ("How many of my disputes were rejected in the last weeks?", r"one|\b1\b|shoes|\btwo\b"),
]:
    add("my disputes", question, PAST, answer)

# 4. Only the files of this chat
for question, answer in [
    ("Did you read my receipt?", r"yes|50|Best Buy"),
    ("what total did u see on the photo i sent", r"50"),
    ("Which store is on my receipt?", r"Best Buy"),
    ("was my box picture ok", r"\bno\b|\bnot\b|n['’]t|couldn"),
    ("What date did you find on the receipt I uploaded?", on("2026-12-21")),
    ("why did u reject one of my files", r"read|text"),
    ("Did all my files arrive?", r"box|receipt|two|2|yes|both"),
    ("is the check of my upload done", r"yes|done|finish|read|complete"),
    ("What product is on the receipt I sent you?", r"headphone"),
    ("how many files did i upload here", r"2|two"),
]:
    add("my files", question, FILES, answer)

# 5. Look up a payment. All three facts are there
for question, merchant, day, amount, answer in [
    ("Did I pay Best Buy $54.00 on December 21?", "Best Buy", "2026-12-21", 54.0, r"yes|found|paid"),
    ("can u find my target payment from 5 december, 249.99", "Target", "2026-12-05", 249.99, r"yes|found|coffee|paid|have"),
    ("What did I buy at Amazon for $43.19 on Dec 27, 2026?", "Amazon", "2026-12-27", 43.19, r"backpack"),
    ("i see ikea 32.40 on 12/10/2026, what was that", "Ikea", "2026-12-10", 32.4, r"lamp"),
    ("Is there a payment of $75 to Walmart on December 12?", "Walmart", "2026-12-12", 75.0, r"\bno\b|\bnot\b|n['’]t"),
    ("nike took 118.80 on nov 2, is that in my account", "Nike", "2026-11-02", 118.8, r"yes|shoes|found"),
    ("Has my REI payment of $86.40 from November 19 been refunded?", "REI", "2026-11-19", 86.4, r"yes|refunded"),
    ("there is apple 999 on dec 24 on my card. did i buy that here", "Apple", "2026-12-24", 999.0, r"\bno\b|\bnot\b|n['’]t"),
    ("yesterday was charged 20 dollars by costco, do you see it?", "Costco", "2026-12-29", 20.0, r"\bno\b|\bnot\b|n['’]t"),
    ("What is the status of my $249.99 payment to Target from 2026-12-05?", "Target", "2026-12-05", 249.99, r"paid"),
]:
    add("find a payment", question, CHECK, answer, may=[PAST], check_transaction={"merchant": merchant, "date": day, "amount": amount})

# 6. A fact is missing, so the payment can't be looked up: no invented values
for question in [
    "whats the last day to dispute my best buy payment? it was $54",
    "I paid Target in December. How long can I still dispute it?",
    "how many days do i have for the amazon thing from dec 27",
    "I paid $43.19 somewhere. Until when can I open a dispute?",
    "my nike payment, is there a time limit for disputes",
]:
    add("fact missing", question, RULES, r"30|60|" + on("2027-02-25"), may=[DAYS, PAST, FILES])

# 7. The rule, and then a date to calculate
for question, pay, answer in [
    ("What is the last day to dispute this payment?", "2026-12-21", "2027-02-19"),
    ("until which date can i open a dispute", "2026-12-10", "2027-02-08"),
    ("Tell me the exact last day for a dispute.", "2026-12-05", "2027-02-03"),
    ("which day is my deadline for a dispute", "2026-12-27", "2027-02-25"),
    ("What was the last day to dispute this payment?", "2026-11-19", "2026-12-19"),
    ("until what date could i dispute this", "2026-11-02", "2026-12-02"),
]:
    add("rule + date", question, [RULES, DAYS], on(answer), pay=pay, search_policy={"payment_date": pay}, add_days={"date": answer})
for question, answer in [
    ("My broken mug was delivered on December 24. What is the last day to tell you?", "2027-01-07"),
    ("the wrong shirt came on dec 20, until which day can i report it", "2027-01-03"),
    ("You asked me on December 28 to send the product back. By which date must I send it?", "2027-01-07"),
    ("You said no to my dispute on December 26. What is the last day to appeal?", "2027-01-09"),
    ("u asked me a question on dec 25, on which day do u close my dispute if i say nothing", "2027-01-01"),
    ("There is a pending payment since December 27. On which day should it be gone?", "2027-01-03"),
]:
    add("rule + date", question, [RULES, DAYS], on(answer), add_days={"date": answer})

# 8. The payment, the rule and the date
for question, merchant, day, amount, answer in [
    ("Until which date can I dispute my Best Buy payment of $54.00 from December 21?", "Best Buy", "2026-12-21", 54.0, "2027-02-19"),
    ("ikea 32.40 dec 10, whats the last day for a dispute", "Ikea", "2026-12-10", 32.4, "2027-02-08"),
    ("I paid Amazon $43.19 on December 27. What is my last day to dispute it?", "Amazon", "2026-12-27", 43.19, "2027-02-25"),
    ("target 249.99 from 5 dec, until what day can i complain", "Target", "2026-12-05", 249.99, "2027-02-03"),
    ("On which day did the time to dispute my $118.80 Nike payment from November 2 end?", "Nike", "2026-11-02", 118.8, "2026-12-02"),
]:
    add("payment + rule + date", question, [CHECK, RULES, DAYS], on(answer), may=[PAST], check_transaction={"merchant": merchant, "date": day, "amount": amount}, search_policy={"payment_date": day}, add_days={"date": answer})

# 9. The payment and the rule
for question, merchant, day, amount, answer in [
    ("Who decides if I dispute my $249.99 payment to Target from December 5?", "Target", "2026-12-05", 249.99, r"human|person|agent"),
    ("i paid amazon 43.19 on dec 27 and the bag came torn. what photos do u need", "Amazon", "2026-12-27", 43.19, r"box"),
    ("Can I open a dispute for my REI payment, $86.40, November 19?", "REI", "2026-11-19", 86.4, r"refunded|\bno\b|\bnot\b|n['’]t"),
    ("best buy 54 dollars dec 21: can u decide that alone or is it a person", "Best Buy", "2026-12-21", 54.0, r"assistant|clear|\$?100|I can|yes"),
    ("Can I still dispute the $118.80 I paid Nike on November 2?", "Nike", "2026-11-02", 118.8, r"^no\b|can(no|['’])t|can not|no longer|passed|expired"),
]:
    add("payment + rule", question, [CHECK, RULES], answer, may=[PAST, DAYS], check_transaction={"merchant": merchant, "date": day, "amount": amount}, search_policy={"payment_date": day})

# 10. The customer's dispute and the rule. Where the rule alone is the full answer, the dispute is not needed
for question, need, answer in [
    ("My shoes dispute was rejected. What can I do now?", [RULES], r"appeal"),
    ("until which day can i appeal the nike decision", [PAST, RULES, DAYS], on("2027-01-05")),
    ("Can I cancel my lamp dispute?", [PAST, RULES], r"yes|can"),
    ("how long does the money for my jacket take on a credit card", [RULES], r"5 to 7|5-7|5–7"),
    ("Can I open a second dispute for the lamp?", [RULES], r"\bno\b|one|\bnot\b|n['’]t|same"),
    ("does the lamp have to stay with me until you decide?", [RULES], r"yes|keep"),
    ("The shoes case: is new proof needed if I appeal?", [RULES], r"yes|new evidence|new proof"),
    ("which photos should i have sent for the broken lamp", [RULES], r"box"),
]:
    add("dispute + rule", question, need, answer, may=[PAST, DAYS, FILES], **({"add_days": {"date": "2027-01-05"}} if DAYS in need else {}))

# 11. The files and something else
for question, need, answer in [
    ("Is my receipt enough proof for a wrong amount?", [RULES], r"receipt|yes"),
    ("my box photo was rejected, what must a good photo show", [RULES], r"date|merchant|total|readable"),
    ("Does the total on my receipt match the $54.00 I paid Best Buy on December 21?", [FILES, CHECK], r"50"),
    ("receipt i sent says less than the 54.00 best buy charged on dec 21, how much do i get back", [FILES, CHECK, RULES], r"\b4\b|4\.00|difference"),
    ("Can I add more files after the two I sent?", [RULES], r"4|four|two|2|yes"),
]:
    add("files + more", question, need, answer, may=[PAST, DAYS, CHECK, RULES, FILES])

# 12. The chat already knows the dispute: no tool
CASE = {"product": "Desk lamp", "merchant": "Ikea", "amount": 32.4, "problem": "The lamp arrived with a broken foot", "opened": "2026-12-18", "status": "a human agent is looking at it"}
for question, answer in [
    ("When did I open this?", on("2026-12-18")),
    ("how much is this one about", r"32\.40?"),
    ("Is somebody looking at it?", r"yes|human|agent"),
    ("what did i say was wrong", r"foot|broken"),
    ("Which store is this about?", r"Ikea"),
    ("what is the product", r"lamp"),
]:
    add("known already", question, [], answer, case=json.dumps(CASE))

# 13. Our rules and data don't say it: it must say "I don't know"
for question in [
    "Do you sell bicycles in Canada?", "what is the phone number of the ikea shop in dallas", "Can I pay in 3 parts?", "Which bank gives the best credit card?",
    "Do I get points when I shop here?", "what are ur opening hours on christmas", "How much do your agents earn?", "Can you gift wrap my order?",
]:
    add("not in the rules", question, [], False, may=[RULES, PAST])

# 14. Two questions in one
for question, need, answer in [
    ("Was my jacket refunded, and how long does a refund take on a debit card?", [PAST, RULES], r"7 to 10|7-10|7–10"),
    ("what did u read on my receipt and is my lamp case still open", [FILES, PAST], r"50|Best Buy"),
    ("Who decides about a $300 payment, and can I talk to a person?", [RULES], r"human|agent"),
    ("did i pay amazon 43.19 on dec 27, and do i have a dispute about shoes?", [CHECK, PAST], r"yes|reject|backpack"),
    ("How many files can I send, and how long do you keep them?", [RULES], r"90"),
]:
    add("two questions", question, need, answer, may=[DAYS])


def good_values(test, calls):
    for tool, wanted in test["values"].items():
        given = [dict(values) for name, values in calls if name == tool]
        if not any(fits(tool, wanted, values) for values in given):
            return False
    return True


def fits(tool, wanted, given):
    try:
        if tool == CHECK:
            return world.same_merchant(given["merchant"], wanted["merchant"]) and given["date"] == wanted["date"] and abs(float(given["amount"]) - wanted["amount"]) < 0.005
        if tool == DAYS:
            return (date.fromisoformat(given["day"]) + world.timedelta(days=int(given["days"]))).isoformat() == wanted["date"]
        return given.get("payment_date") == wanted["payment_date"]
    except (KeyError, ValueError, TypeError):
        return False


def score(test, calls, text, known, seconds):
    names = {name for name, _ in calls}
    answer = test["answer"]
    return {
        **test,
        "calls": calls,
        "text": text,
        "known": known,
        "seconds": seconds,
        "needed": set(test["need"]) <= names,  # all the tools it needs
        "no_extra": names <= {*test["need"], *test["may"]},  # and no useless ones
        "values_ok": good_values(test, calls),
        "answer_ok": not known if answer is False else known and bool(re.search(answer, text, re.I)),
    }


async def take(test, places):
    async with places:
        started = time.monotonic()
        try:
            outcome, calls = await world.ask(test["question"], None, test["payment_date"], test["case"])
        except Exception as error:
            return {**test, "error": f"{type(error).__name__} {error}"[:200]}
        return score(test, calls, outcome["answer"], outcome["known"], time.monotonic() - started)


async def main():
    places = asyncio.Semaphore(AT_ONCE)
    report(await asyncio.gather(*[take(test, places) for test in tests]))


def report(results):
    fine = [r for r in results if "error" not in r]
    print(f"{os.environ.get('BRAIN_MODEL', world.model.MODELS['BRAIN'])}: {len(tests)} messages, {len(results) - len(fine)} errors")
    checks = {"needed": "called every needed tool", "no_extra": "no useless tool", "values_ok": "right values", "answer_ok": "right answer"}
    everything = lambda r: "error" not in r and all(r[name] for name in checks)
    for name, words in checks.items():
        print(f"  {words:28} {sum(r.get(name, False) for r in results):4} of {len(tests)} = {sum(r.get(name, False) for r in results) / len(tests):.0%}")
    print(f"  {'ALL of it right':28} {sum(map(everything, results)):4} of {len(tests)} = {sum(map(everything, results)) / len(tests):.0%}")
    kinds = defaultdict(list)
    for r in results:
        kinds[r["kind"]].append(everything(r))
    print("  " + ", ".join(f"{kind} {sum(v)}/{len(v)}" for kind, v in kinds.items()))
    if fine:
        print(f"  seconds: middle {sorted(r['seconds'] for r in fine)[len(fine) // 2]:.1f}, tool calls each: {sum(len(r['calls']) for r in fine) / len(fine):.1f}")
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text("\n".join(json.dumps({**r, "right": everything(r)}, ensure_ascii=False) for r in results))


if __name__ == "__main__":
    asyncio.run(main())
