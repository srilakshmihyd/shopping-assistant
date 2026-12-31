"""Numbers about the agent, for the dashboard "Agent" (k8s/agent-dashboard.yaml).

The tokens and calls also tell us what we would need to run the models ourselves.
The agent, the receipts, the tools and the worker count here. Prometheus adds them up.
"""

from prometheus_client import Counter, Gauge, Histogram, start_http_server

from config import get_setting

SECONDS = (0.1, 0.25, 0.5, 1, 1.5, 2, 3, 4, 6, 8, 10, 15, 20, 30, 45, 60, 90, 120, 180, 300)

ANSWERS = Counter("agent_answers", "Messages of customers, and how they ended", ["way", "result"])
ANSWER_SECONDS = Histogram("agent_answer_seconds", "How long a customer waits for an answer", buckets=SECONDS)
MODEL_CALLS = Counter("agent_model_calls", "Calls to a model", ["model", "result"])
MODEL_SECONDS = Histogram("agent_model_seconds", "How long one call to a model takes, with all tries", ["model"], buckets=SECONDS)
MODEL_RETRIES = Counter("agent_model_retries", "Tries that failed for a moment", ["model"])
TOKENS = Counter("agent_tokens", "Tokens: in is what the model reads, out is what it writes", ["model", "direction"])
DOLLARS = Counter("agent_dollars", "What the calls cost", ["model"])
TOOLS = Counter("agent_tool_calls", "Tools that the model chose", ["tool", "result"])
ROUNDS = Histogram("agent_rounds", "Rounds of thinking for one question", buckets=(1, 2, 3, 4, 5, 6, 7))
DECISIONS = Counter("agent_decisions", "Decisions about disputes", ["result", "by"])
RECEIPTS = Counter("agent_receipts", "Uploaded files", ["result"])
CHATS = Gauge("agent_chats_in_progress", "Messages that are being answered right now")  # KEDA looks at it
UPLOADS_WAITING = Gauge("agent_uploads_waiting", "Uploads that wait, or are being checked")  # KEDA looks at it
UPLOADS_IN_HAND = Gauge("agent_uploads_in_hand", "Uploads that this pod is checking")
RECEIPT_SECONDS = Histogram("agent_receipt_seconds", "How long an upload is checked", buckets=SECONDS)

# Prometheus sees only changes. So the important lines must start at 0, or it misses the first one.
for result in ("answered", "dont_know", "refused", "error", "too_slow"):
    ANSWERS.labels("research", result)
for result in ("approved", "rejected", "waiting"):
    for by in ("checklist", "person"):
        DECISIONS.labels(result, by)
for name in ("READER", "BRAIN", "QWEN", "EMBED", "RERANK"):
    MODEL_RETRIES.labels(name)
    for result in ("ok", "failed"):
        MODEL_CALLS.labels(name, result)
for result in ("read", "suspicious", "malware", "rejected", "failed"):
    RECEIPTS.labels(result)


def count_usage(model, usage):
    """What the model's answer says about its size and price."""
    TOKENS.labels(model, "in").inc(usage.get("prompt_tokens") or usage.get("total_tokens") or 0)
    TOKENS.labels(model, "out").inc(usage.get("completion_tokens") or 0)
    DOLLARS.labels(model).inc(usage.get("cost") or 0)


def start():
    """For programs that are not the backend (it has its own, see metrics.py)."""
    port = get_setting("METRICS_PORT")
    if port:
        start_http_server(int(port))
