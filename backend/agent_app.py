"""The help agent as its own service: uvicorn agent_app:app

It is the same code as in the backend, but only the chat. So a rush in the chat can't slow down
the shop, and each of them grows by itself. The state is in Postgres (LangGraph's checkpoints),
so any agent pod can answer the next message of any customer.
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

import agent_metrics
import chat
import telemetry
from db import create_tables
from memory import create_checkpoint_tables


@asynccontextmanager
async def lifespan(app):
    create_tables()
    create_checkpoint_tables()
    agent_metrics.start()
    yield


app = FastAPI(lifespan=lifespan)
app.include_router(chat.router)
telemetry.start(app)


@app.get("/api/health")
def health():
    """Google asks this every few seconds to know that we are running."""
    return {}
