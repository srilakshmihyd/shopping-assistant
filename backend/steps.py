"""What the agent is doing right now, for the customer who waits: "Looking up your payment…"

Deep inside the agent, a step calls show("..."). The chat (chat.py) listens and sends it to the page.
Nobody has to pass anything along: every question has its own listener. Only our own texts are shown here,
never a word of the model. The model's answer is shown when our code has checked it.
"""

import asyncio
from contextvars import ContextVar

listener = ContextVar("listener", default=None)

# The agent's tools, in the words of the customer
OF_TOOLS = {
    "check_transaction": "🔍 Looking up your payment…",
    "search_policy": "📖 Reading our rules…",
    "past_disputes": "🗂️ Looking at your disputes…",
    "evidence_result": "🧾 Looking at your files…",
    "add_days": "📅 Calculating the date…",
}


def listen():
    """Call this first. Everything that is started afterwards shows its steps in this queue."""
    queue = asyncio.Queue()
    listener.set(queue)
    return queue


def show(text):
    if text and (queue := listener.get()):
        queue.put_nowait(text)
