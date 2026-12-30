"""The agent's tools, offered in the standard way (MCP). This is its own program: python tools_server.py

Any AI program that speaks MCP can ask "which tools do you have?" and use them.
It needs a pass (see tools_client.py). The customer's id is in the signed pass and is never
something that the model fills in. So no message, however clever, can open another customer's data.

These tools only look things up. Nothing here changes anything or moves money.
"""

import asyncio
import json
from datetime import date, timedelta
from typing import Annotated

import jwt
import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.responses import JSONResponse

import agent_metrics
import agent_tools
import memory
import policy_search
from config import get_setting
from db import reading


class Passes:
    async def verify_token(self, token):
        try:
            claims = jwt.decode(token, get_setting("TOOLS_KEY"), algorithms=["HS256"], audience="tools", options={"require": ["exp", "sub", "chat"]})
            return AccessToken(
                token=token, client_id="help-agent", scopes=[], expires_at=claims["exp"], subject=str(int(claims["sub"])), claims={"chat": int(claims["chat"])}
            )
        except (jwt.InvalidTokenError, ValueError, TypeError):
            return None  # the caller gets "401 Unauthorized"


def customer():
    return int(get_access_token().subject)


def chat():
    return get_access_token().claims["chat"]


ADDRESS = get_setting("TOOLS_URL", "http://127.0.0.1:8002/mcp")
server = MCPServer(
    "shop-tools",
    instructions="Look up facts for the customer in the help chat of a shop.",
    log_level="WARNING",  # not a line for every call
    token_verifier=Passes(),
    # "Passes" checks itself that a pass is meant for this server.
    auth=AuthSettings(issuer_url="http://backend", resource_server_url=ADDRESS, validate_token_resource=False),
)

Day = Annotated[str, Field(description="like 2026-12-20", pattern=r"^\d{4}-\d{2}-\d{2}$")]


@server.tool()
async def check_transaction(
    merchant: Annotated[str, Field(max_length=100)], date: Day, amount: Annotated[float, Field(description="in dollars, with tax", gt=0)]
) -> dict:
    """Find this customer's payment. Needs the merchant, the date (up to 3 days off) and the exact amount.
    Use it only when you know all three. No matches means: we have no such payment."""
    return await agent_tools.check_transaction(customer(), merchant, date, amount)


@server.tool()
async def search_policy(
    question: Annotated[str, Field(description="one complete English question", max_length=500)],
    payment_date: Annotated[str | None, Field(description="the day of the payment, like 2026-12-20. Null: the rules of today")] = None,
) -> dict:
    """Search the shop's rules about disputes, refunds, deliveries and evidence. Rules change, so give the date of the payment if you know it.
    Search again with other words, or once for each part, if the first rules don't answer everything."""
    rules = await policy_search.search_policy(question, payment_date)
    return {"rules": [{name: rule[name] for name in ("id", "chapter", "section", "rule", "source")} for rule in rules]}


@server.tool()
async def past_disputes(question: Annotated[str, Field(description="which dispute, like: the broken lamp", max_length=500)]) -> dict:
    """Find this customer's own disputes, open and closed: what the problem was, and how it ended. The best match comes first.
    Customers describe products loosely: "the clothes one" can be a jacket, "the light" a lamp. Choose the dispute that fits their words.
    Of disputes older than 90 days there is only a short summary. If they ask for more details of those, say that we no longer have them."""
    found = await memory.past_disputes(customer(), question)
    return {
        "older_than_90_days": await asyncio.to_thread(memory.summary_of, customer()),
        "disputes": [
            {
                "order": row["purchase_id"],
                "products": [item["name"] for item in row["items"]],
                "merchant": row["items"][0]["store"] if row["items"] else None,
                "amount": row["total"] / 100,
                "problem": row["problem"],
                "opened": day_of(row["opened_at"]),
                "status": "refunded" if row["payment_status"] == "refunded" else row["status"],
                "closed": day_of(row["closed_at"]),
                "a_person_decides": bool(row["needs_person"]),
            }
            for row in found
        ]
    }


@server.tool()
async def evidence_result() -> dict:
    """What we read in the receipts that the customer uploaded in this chat. A receipt can still be in the checking."""
    return {"uploads": await asyncio.to_thread(find_evidence, customer(), chat())}


def find_evidence(user_id, chat_id):
    with reading() as db:
        rows = db.execute(
            "SELECT files, status, result FROM uploads WHERE user_id = %s AND chat_id = %s ORDER BY id DESC LIMIT 5", (user_id, chat_id)
        ).fetchall()
    uploads = []
    for row in rows:
        results = json.loads(row["result"] or "null") or []
        files = []
        for file, result in zip(json.loads(row["files"]), results or [{}] * 4):
            # Suspicious text stays here. The model only hears that a person must look.
            facts = None if result.get("suspicious") else result.get("facts")
            files.append({"name": file["name"], "facts": facts, "rejected": result.get("rejected"), "a_person_must_look": bool(result.get("suspicious"))})
        uploads.append({"status": row["status"], "files": files})
    return uploads


@server.tool()
async def add_days(day: Day, days: Annotated[int, Field(ge=-3650, le=3650)]) -> dict:
    """Calculate a date, for example the last day of a time limit. Always use this. Never calculate dates yourself."""
    result = date.fromisoformat(day) + timedelta(days=days)
    return {"date": result.isoformat(), "days_from_today": (result - date.today()).days}


def day_of(moment):
    return date.fromtimestamp(moment).isoformat() if moment else None


@server.custom_route("/health", methods=["GET"])
async def health(request):
    return JSONResponse({})


def app():
    return server.streamable_http_app(
        stateless_http=True,  # every call stands alone, so any pod can answer it
        json_response=True,
        transport_security=TransportSecuritySettings(allowed_hosts=["tools:8002", "127.0.0.1:*"]),
    )


if __name__ == "__main__":
    if len(get_setting("TOOLS_KEY", "")) < 32:
        raise SystemExit("TOOLS_KEY is missing or too short.")
    agent_metrics.start()
    uvicorn.run(app(), host="0.0.0.0", port=8002, log_level="warning")
