"""The desk of the human agents: cases that a person must decide.

Who is a human agent? The accounts in the secret setting AGENT_EMAILS, separated by commas.
An agent sees the clean pictures from the locked room, never the original files.
"""

import json
import time

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

import cases
import uploads
from accounts import require_user
from checklist import KINDS, LARGE
from config import get_setting
from db import database, reading
from notify import notify
from purchases import get_items, purchase_name

router = APIRouter(prefix="/api/cases")
DAY = 24 * 3600


def is_agent(user):
    return user["email"].lower() in {email.strip().lower() for email in get_setting("AGENT_EMAILS", "").split(",") if email.strip()}


def require_agent(user=Depends(require_user)):
    if not is_agent(user):
        raise HTTPException(403, "This page is only for human agents.")
    return user


@router.get("")
def list_cases(agent=Depends(require_agent)):
    """The waiting ones, the oldest first, and what was decided lately."""
    query = "SELECT disputes.*, purchases.total FROM disputes JOIN purchases ON purchases.id = purchase_id WHERE "
    with reading() as db:
        waiting = db.execute(query + "disputes.status = 'waiting' ORDER BY decided_at LIMIT 100").fetchall()
        decided = db.execute(query + "decided_by LIKE '%%@%%' AND disputes.status <> 'waiting' ORDER BY decided_at DESC LIMIT 20").fetchall()
        names = get_items(db, [row["purchase_id"] for row in waiting + decided])
    show = lambda row: {
        "id": row["id"],
        "products": [item["name"] for item in names[row["purchase_id"]]],
        "total": row["total"] / 100,
        "kind": KINDS.get(row["kind"], "not known"),
        "because": row["needs_person"],
        "status": row["status"],
        "since": row["decided_at"] * 1000,
        "mine": row["user_id"] == agent["id"],
    }
    return {"waiting": [show(row) for row in waiting], "decided": [show(row) for row in decided]}


def find_case(db, dispute_id, lock=False):
    dispute = db.execute(f"SELECT * FROM disputes WHERE id = %s {'FOR UPDATE' if lock else ''}", (dispute_id,)).fetchone()
    # Agents see only cases that came to a person. All others are none of their business.
    if not dispute or not (dispute["status"] == "waiting" or "@" in (dispute["decided_by"] or "")):
        raise HTTPException(404, "There is no such case.")
    return dispute


def files_of(db, dispute_id):
    rows = db.execute("SELECT files, result FROM uploads WHERE dispute_id = %s AND status = 'done' ORDER BY id", (dispute_id,)).fetchall()
    return [(file, result) for row in rows for file, result in zip(json.loads(row["files"]), json.loads(row["result"] or "null") or [])]


@router.get("/{dispute_id}")
def show_case(dispute_id: int, agent=Depends(require_agent)):
    with reading() as db:
        dispute = find_case(db, dispute_id)
        purchase = db.execute("SELECT * FROM purchases WHERE id = %s", (dispute["purchase_id"],)).fetchone()
        items = get_items(db, [purchase["id"]])[purchase["id"]]
        events = db.execute("SELECT status, message, time * 1000 AS time FROM delivery_events WHERE purchase_id = %s ORDER BY number", (purchase["id"],)).fetchall()
        messages = db.execute(
            'SELECT sender AS "from", text FROM chat_messages WHERE chat_id = %s ORDER BY id DESC LIMIT 40', (dispute["chat_id"],)
        ).fetchall()
        recent = db.execute(
            "SELECT COUNT(*) AS n FROM disputes WHERE user_id = %s AND opened_at > %s", (dispute["user_id"], time.time() - 90 * DAY)
        ).fetchone()["n"]
        files = files_of(db, dispute_id)
    picture = 0
    shown = []
    for file, result in files:
        pictures = list(range(picture, picture + len(result.get("clean", []))))
        picture += len(pictures)
        shown.append(
            {
                "name": file["name"],
                "facts": result.get("facts"),
                "rejected": result.get("rejected"),
                "suspicious": result.get("suspicious_text") or [],
                "pictures": pictures,
            }
        )
    return {
        "id": dispute["id"],
        "status": dispute["status"],
        "kind": KINDS.get(dispute["kind"], "not known"),
        "problem": dispute["problem"],
        "because": dispute["needs_person"],
        "senior": purchase["total"] >= LARGE,
        "mine": dispute["user_id"] == agent["id"],
        "decided": {"by": dispute["decided_by"], "reason": dispute["reason"], "refund": dispute["refund_cents"] / 100} if dispute["status"] != "waiting" else None,
        "payment": {
            "order": purchase["id"],
            "date": purchase["updated_at"] * 1000,
            "total": purchase["total"] / 100,
            "left": (purchase["total"] - purchase["refunded"]) / 100,
            "items": [{"name": i["name"], "store": i["store"], "quantity": i["quantity"], "price": i["price"] / 100} for i in items],
            "delivery": events,
        },
        "customer": {"number": dispute["user_id"], "disputes": recent},
        "files": shown,
        "messages": messages[::-1],
    }


@router.get("/{dispute_id}/pictures/{number}")
def show_picture(dispute_id: int, number: int, agent=Depends(require_agent)):
    with reading() as db:
        find_case(db, dispute_id)
        places = [place for _, result in files_of(db, dispute_id) for place in result.get("clean", [])]
    if not 0 <= number < len(places):
        raise HTTPException(404, "There is no such picture.")
    return Response(
        uploads.download(places[number]),
        media_type="image/jpeg",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "Content-Security-Policy": "default-src 'none'"},
    )


class Decision(BaseModel):
    approve: bool
    refund: float = Field(0, ge=0, le=1_000_000)  # dollars
    reason: str = Field(min_length=5, max_length=300)  # the customer reads it


@router.post("/{dispute_id}/decide")
def decide(dispute_id: int, decision: Decision, agent=Depends(require_agent)):
    cents = round(decision.refund * 100) if decision.approve else 0
    reason = " ".join(decision.reason.split())
    with database() as db:
        dispute = find_case(db, dispute_id, lock=True)
        if dispute["user_id"] == agent["id"]:
            raise HTTPException(403, "You can't decide about your own dispute. Another agent must do it.")
        if dispute["status"] != "waiting":
            raise HTTPException(409, "This case was decided already.")
        purchase = db.execute("SELECT total, refunded, status FROM purchases WHERE id = %s", (dispute["purchase_id"],)).fetchone()
        left = purchase["total"] - purchase["refunded"] if purchase["status"] == "paid" else 0
        if decision.approve and not 0 < cents <= left:
            raise HTTPException(400, f"The refund must be between $0.01 and ${left / 100:,.2f}.")
        cases.save(db, dispute, "approved" if decision.approve else "rejected", agent["email"], reason, cents)
        if decision.approve:
            text = f"A human agent approved your dispute: {reason}\nWe refund ${cents / 100:,.2f}."
        elif dispute["needs_person"] == "appeal":
            text = f"A human agent looked at your appeal and rejected it: {reason}\nThis decision is final."
        else:
            text = (
                f"A human agent rejected your dispute: {reason}\n"
                "If you have something new to show, you can appeal once, within 14 days. Just tell me about this payment again."
            )
        cases.say(db, dispute["chat_id"], text)
        notify(db, dispute["user_id"], "payment", f"Your dispute was decided: {purchase_name(db, dispute['purchase_id'])}", "Purchases")
    return {}
