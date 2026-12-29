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
    "EMBED": "qwen/qwen3-embedding-8b",  # turns text into numbers, to search by meaning
    "RERANK": "qwen/qwen3-reranker-8b",  # says how well a text answers a question
}


class ModelError(Exception):
    """The model gave no useful answer. The customer can try again."""


def is_empty(response):
    return response.status_code == 200 and not (response.json().get("choices") or [{}])[0].get("message", {}).get("content")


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
                if wait is None or not (response.status_code in (429, 502, 503) or is_empty(response)):
                    break
                # Too busy, or it only thought and said nothing. The random part stops everybody
                # from coming back at the same moment.
                await asyncio.sleep(wait + random.random())
        response.raise_for_status()
        answer = response.json()["choices"][0]["message"]["content"]
        # Models like to put ```json around their answer.
        return answer[answer.index("{") : answer.rindex("}") + 1]
    except Exception as error:
        raise ModelError(f"{which} did not answer: {type(error).__name__}") from error


DIMENSIONS = 1024  # numbers per text. This model can give 4096, but the first 1024 say almost as much


async def embed(texts):
    """One list of numbers per text. Texts with a similar meaning get similar numbers."""
    try:
        async with web_client(timeout=60) as client:
            response = await client.post(
                get_setting("EMBED_URL", "https://openrouter.ai/api/v1") + "/embeddings",
                headers={"Authorization": f"Bearer {get_setting('OPENROUTER_API_KEY', '')}"},
                json={"model": get_setting("EMBED_MODEL", MODELS["EMBED"]), "input": texts},
            )
        response.raise_for_status()
        rows = sorted(response.json()["data"], key=lambda row: row["index"])
        assert len(rows) == len(texts)
        return [shorten(row["embedding"]) for row in rows]
    except Exception as error:
        raise ModelError(f"EMBED did not answer: {type(error).__name__}") from error


def shorten(numbers):
    numbers = numbers[:DIMENSIONS]
    length = sum(n * n for n in numbers) ** 0.5
    return [n / length for n in numbers]


async def rerank(question, texts):
    """One score per text, from 0 (doesn't answer the question) to 1 (answers it)."""
    try:
        async with web_client(timeout=20) as client:
            for wait in (1, 3, None):
                response = await client.post(
                    get_setting("RERANK_URL", "https://openrouter.ai/api/v1") + "/rerank",
                    headers={"Authorization": f"Bearer {get_setting('OPENROUTER_API_KEY', '')}"},
                    json={"model": get_setting("RERANK_MODEL", MODELS["RERANK"]), "query": question, "documents": texts},
                )
                if wait is None or response.status_code not in (429, 502, 503):
                    break
                await asyncio.sleep(wait + random.random())
        response.raise_for_status()
        scores = {row["index"]: row["relevance_score"] for row in response.json()["results"]}
        return [scores[number] for number in range(len(texts))]
    except Exception as error:
        raise ModelError(f"RERANK did not answer: {type(error).__name__}") from error
