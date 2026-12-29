"""Calls to AI models. The rest of the code doesn't need to know where a model runs.

vLLM understands the same kind of request as OpenRouter. So later, when we run
the models ourselves, we only change the settings BRAIN_URL and QWEN_URL.
"""

import asyncio
import random

from config import get_setting
from web import web_client

MODELS = {
    "BRAIN": "openai/gpt-oss-120b",  # understands the customer
    "QWEN": "qwen/qwen3-vl-8b-instruct",  # looks at pictures
}


class ModelError(Exception):
    """The model gave no useful answer. The customer can try again."""


async def ask(which, messages, max_tokens=4000):
    """Returns the part of the model's answer between { and }, as text."""
    try:
        async with web_client(timeout=60) as client:
            for wait in (1, 3, 9, None):
                response = await client.post(
                    get_setting(f"{which}_URL", "https://openrouter.ai/api/v1") + "/chat/completions",
                    headers={"Authorization": f"Bearer {get_setting('OPENROUTER_API_KEY', '')}"},
                    json={
                        "model": get_setting(f"{which}_MODEL", MODELS[which]),
                        "messages": messages,
                        "temperature": 0,
                        "max_tokens": max_tokens,
                    },
                )
                if wait is None or response.status_code not in (429, 502, 503):
                    break
                # Too busy. The random part stops everybody from coming back at the same moment.
                await asyncio.sleep(wait + random.random())
        response.raise_for_status()
        answer = response.json()["choices"][0]["message"]["content"]
        # Models like to put ```json around their answer.
        return answer[answer.index("{") : answer.rindex("}") + 1]
    except Exception as error:
        raise ModelError(f"{which} did not answer: {type(error).__name__}") from error
