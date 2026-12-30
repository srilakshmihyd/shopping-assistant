"""The checklist: what happens with a dispute? Only plain code, no AI.

judge() gets the facts of a case and gives one of these:
   approve   our code refunds "cents"
   reject    with the reason for the customer
   person    a human agent decides
   wait      nobody can decide yet, for example the package can still arrive
   need      the customer must tell or send something first

The rules are the same as in our handbook (policies/). When a rule changes there, change it here too.
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

from agent_tools import DAYS_OFF, same_merchant

NEW_RULES = date(2026, 12, 1)  # payments from this day have 60 days, older ones 30
DAMAGE_DAYS = 14  # after the delivery
SMALL = 100_00  # cents. From here on, a person decides
LARGE = 500_00  # and from here on, a senior agent
TINY = 1_00  # smaller differences are not refunded
LOST_DAYS = 21  # standard delivery
HOLIDAY_DAYS = 4  # more, from December 15 to January 5

ASKS_FOR_PERSON = "the customer asks for a person"

WHAT_WENT_WRONG = "Please tell me what went wrong with it."

# The buttons in the chat, and what they mean
PROBLEMS = {
    "My receipt shows a lower total": "wrong_amount",
    "It never arrived": "not_received",
    "It arrived damaged": "damaged",
    "I got the wrong product": "wrong_product",
    "Only a part arrived": "missing_part",
    "I was charged twice": "charged_twice",
    "I don't know this payment": "unknown_payment",
}

KINDS = {
    "wrong_amount": "wrong amount",
    "charged_twice": "charged twice",
    "not_received": "order never arrived",
    "missing_part": "a part of the order is missing",
    "damaged": "damaged product",
    "wrong_product": "wrong product",
    "unknown_payment": "a payment the customer doesn't know",
    "changed_mind": "changed their mind",
    "other": "something else",
}


@dataclass
class Case:
    kind: str | None
    total: int  # cents
    paid: date
    opened: date
    today: date
    merchants: list
    payment_status: str = "paid"
    already_refunded: int = 0
    delivery: str | None = None
    shipped: date | None = None
    delivered: date | None = None
    receipts: list = field(default_factory=list)  # what evidence.py says about each file
    checking: bool = False  # files are still being checked
    person_because: str | None = None  # already known, like "more than 3 disputes in 90 days"


@dataclass
class Outcome:
    result: str
    text: str  # for the customer
    reason: str = ""  # for our records and the human agent
    cents: int = 0


def judge(case):
    if case.payment_status == "refunded":
        return Outcome("reject", "This payment was already refunded, so I close the dispute.", "already refunded")
    if case.person_because == ASKS_FOR_PERSON:
        return person(case, ASKS_FOR_PERSON)
    if case.checking:
        return Outcome("wait", "I'm still checking your files.")
    if not case.kind:
        return Outcome("need", WHAT_WENT_WRONG)

    outcome = RULES.get(case.kind, ask_person)(case)
    if (case.opened - case.paid).days > time_limit(case):
        outcome = Outcome(
            "reject",
            f"Sorry, this payment is from {case.paid}, and a dispute is possible for {time_limit(case)} days after the payment.",
            "too late",
        )
    # From here on, somebody decides. Who? Small and clear cases: this checklist. All others: a person.
    if outcome.result in ("approve", "reject"):
        if case.person_because:
            return person(case, case.person_because)
        if case.total >= SMALL:
            return person(case, f"the payment is ${SMALL // 100} or more; the checklist says {outcome.result}: {outcome.reason}")
        if any(receipt.get("suspicious") for receipt in case.receipts):
            return person(case, "a file contains text that gives orders to the assistant")
    return outcome


def time_limit(case):
    return 60 if case.paid >= NEW_RULES else 30


def person(case, because):
    days = 5 if case.total >= LARGE else 3
    who = "A senior agent" if case.total >= LARGE else "A human agent"
    return Outcome("person", f"{who} will look at your case and answer here within {days} business days.", because)


# One rule for each kind of problem


def ask_person(case):
    return person(case, case.person_because or KINDS.get(case.kind, case.kind))


def changed_mind(case):
    return Outcome("reject", "Sorry, changing your mind is not a reason for a dispute. Please ask the store to take it back.", "changed their mind")


def wrong_amount(case):
    if not case.receipts:
        return Outcome("need", "Please add the receipt with the total, with the 📎 button.")
    if any(receipt.get("suspicious") for receipt in case.receipts):
        return person(case, "a file contains text that gives orders to the assistant")
    clear = [receipt["facts"] for receipt in case.receipts if receipt.get("facts") and fits(receipt["facts"], case)]
    totals = {round(facts["total"] * 100) for facts in clear}
    if len(totals) != 1:
        return person(case, "the receipts show different totals" if totals else "no receipt clearly belongs to this payment")
    too_much = case.total - case.already_refunded - totals.pop()
    if too_much <= 0:
        return Outcome("reject", "Your receipt doesn't show a lower total than we charged, so there is nothing to refund.", "the receipt is not lower")
    if too_much < TINY:
        return Outcome("reject", "Sorry, we don't refund differences of less than 1 dollar.", "less than 1 dollar")
    return Outcome("approve", f"Your receipt shows a lower total. We refund the difference of ${too_much / 100:,.2f}.", "the receipt shows a lower total", too_much)


def fits(facts, case):
    """Merchant, date and total are readable, and it is the receipt of this payment."""
    if not (facts["merchant"] and facts["date"] and facts["total"] is not None):
        return False
    try:
        day = date.fromisoformat(facts["date"])
    except ValueError:
        return False
    return abs((day - case.paid).days) <= DAYS_OFF and any(same_merchant(facts["merchant"], store) for store in case.merchants)


def damaged_or_wrong(case):
    if case.delivered and (case.opened - case.delivered).days > DAMAGE_DAYS:
        return Outcome("reject", f"Sorry, it arrived on {case.delivered}, and we need to hear about damaged or wrong products within {DAMAGE_DAYS} days.", "reported too late")
    if not case.receipts:
        second = "the box" if case.kind == "damaged" else "the shipping label"
        return Outcome("need", f"Please add a photo of the product and a photo of {second}, with the 📎 button. Keep the product and the box.")
    return person(case, "somebody must look at the photos")


def not_received(case):
    if case.delivery in ("lost", "sold_out"):
        return Outcome("wait", "The store told us that this order is lost. Your full refund is already on its way.")
    if case.delivery == "delivered":
        if case.delivered and (case.today - case.delivered).days < 2:
            return Outcome("wait", "The store says it was delivered less than 2 days ago. Please ask your neighbors, and tell me if it is still missing after 2 days.")
        return person(case, "marked as delivered, but the customer doesn't have it")
    if not case.shipped:
        return Outcome("wait", "The store has not shipped it yet. I keep your dispute open.")
    limit = LOST_DAYS + (HOLIDAY_DAYS if is_holiday(case.shipped) or is_holiday(case.today) else 0)
    late = case.shipped + timedelta(days=limit)
    if case.today <= late:
        return Outcome("wait", f"It was shipped on {case.shipped} and can still arrive. It counts as lost after {late}. I keep your dispute open.")
    left = case.total - case.already_refunded
    return Outcome("approve", f"Your package counts as lost now. We refund ${left / 100:,.2f}.", "the package counts as lost", left)


def is_holiday(day):
    return (day.month, day.day) >= (12, 15) or (day.month, day.day) <= (1, 5)


RULES = {
    "wrong_amount": wrong_amount,
    "changed_mind": changed_mind,
    "damaged": damaged_or_wrong,
    "wrong_product": damaged_or_wrong,
    "not_received": not_received,
}
