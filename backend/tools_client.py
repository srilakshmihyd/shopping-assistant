"""How the agent reaches its tools (tools_server.py), with MCP.

Every connection shows a pass: signed by us, for one customer and one chat, valid for 2 minutes.
"""

import asyncio
import json
import time

import httpx2
import jwt
from mcp import Client

from config import get_setting

VALID = 120  # seconds


class ToolsError(Exception):
    """The tool server didn't answer. The customer can try again."""


class Pass(httpx2.Auth):
    def __init__(self, user_id, chat_id):
        claims = {"sub": str(user_id), "chat": chat_id, "aud": "tools", "exp": int(time.time()) + VALID}
        self.token = jwt.encode(claims, get_setting("TOOLS_KEY"), algorithm="HS256")

    def auth_flow(self, request):
        request.headers["Authorization"] = f"Bearer {self.token}"
        yield request


def connect(user_id, chat_id):
    return Client(get_setting("TOOLS_URL", "http://127.0.0.1:8002/mcp"), auth=Pass(user_id, chat_id), read_timeout_seconds=40)


async def list_tools(user_id, chat_id):
    """The tools in the form that GPT-OSS (and OpenAI) understands."""
    try:
        async with connect(user_id, chat_id) as client:
            tools = (await client.list_tools()).tools
    except Exception as error:
        raise ToolsError(f"No list of tools: {type(error).__name__}") from error
    return [{"type": "function", "function": {"name": tool.name, "description": tool.description, "parameters": tool.input_schema}} for tool in tools]


async def use_tools(user_id, chat_id, calls):
    """calls is [(name, values), ...]. They run at the same time. A wrong use gives {"error": ...}, so the model can correct itself."""
    try:
        async with connect(user_id, chat_id) as client:
            return await asyncio.gather(*[use(client, name, values) for name, values in calls])
    except Exception as error:
        raise ToolsError(f"The tools failed: {type(error).__name__}") from error


async def use(client, name, values):
    result = await client.call_tool(name, values)
    if result.is_error:
        return {"error": " ".join(getattr(part, "text", "") for part in result.content)[:300]}
    return result.structured_content or json.loads(result.content[0].text)
