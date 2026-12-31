"""Calls to AI models. The rest of the code doesn't need to know where a model runs.

vLLM understands the same kind of request as OpenRouter. So later, when we run
the models ourselves, we only change the settings BRAIN_URL and QWEN_URL.

READER and BRAIN are two jobs. For OpenRouter both are the big GPT-OSS 120b. Our own GPT-OSS 20b is trained
only for the job of BRAIN. As READER it understood 34 of 40 messages, and the 120b understood all 40.
"""

import asyncio
import random
import time

import httpx

import agent_metrics
from config import get_setting
from web import web_client

MODELS = {
    "READER": "openai/gpt-oss-120b",  # understands the customer's message, and fills in a form (agent.py)
    "BRAIN": "openai/gpt-oss-120b",  # chooses the tools and works out the answer (research.py)
    "QWEN": "qwen/qwen3-vl-8b-instruct",  # looks at pictures
    "EMBED": "qwen/qwen3-embedding-8b",  # turns text into numbers, to search by meaning
    "RERANK": "qwen/qwen3-reranker-8b",  # says how well a text answers a question
}


class ModelError(Exception):
    """The model gave no useful answer. The customer can try again."""


class NoForm(ModelError):
    """The model did answer, but with normal words and not in our form. The words are the text of this error."""


def message_of(response):
    return (response.json().get("choices") or [{}])[0].get("message") or {}


def is_empty(response):
    return response.status_code == 200 and not (message_of(response).get("content") or message_of(response).get("tool_calls"))


def is_provider_problem(response):
    """The request is fine, but one company couldn't handle it. The next try often goes to another one."""
    return response.status_code == 400 and "provider_name" in response.text


async def post(which, path, body, waits=(1, 3, 9)):
    """Every call to a model goes through here, and is counted."""
    start = time.perf_counter()
    result = "failed"
    try:
        response = await try_to_post(which, path, body, waits)
        result = "ok"
        agent_metrics.count_usage(which, response.json().get("usage") or {})
        return response
    finally:
        agent_metrics.MODEL_CALLS.labels(which, result).inc()
        agent_metrics.MODEL_SECONDS.labels(which).observe(time.perf_counter() - start)


OPENROUTER = "https://openrouter.ai/api/v1"


def address(which):
    return get_setting(f"{which}_URL", OPENROUTER)


def key(which):
    """Our own GPU server has its own password (BRAIN_KEY, QWEN_KEY). The OpenRouter key goes only to OpenRouter."""
    return get_setting("OPENROUTER_API_KEY" if address(which) == OPENROUTER else f"{which}_KEY")


async def try_to_post(which, path, body, waits):
    """If it fails for a moment, we wait and try again."""
    async with web_client(timeout=60) as client:
        for wait in (*waits, None):
            try:
                response = await client.post(
                    address(which) + path,
                    headers={"Authorization": f"Bearer {key(which)}"} if key(which) else {},
                    json={"model": get_setting(f"{which}_MODEL", MODELS[which]), **body},
                )
            except httpx.TransportError:  # no connection, or no answer in time
                if wait is None:
                    raise
            else:
                busy = response.status_code in (408, 429) or response.status_code >= 500
                # Or it only thought and said nothing, or the company behind OpenRouter failed.
                strange = is_provider_problem(response) or (path == "/chat/completions" and is_empty(response))
                if wait is None or not (busy or strange):
                    response.raise_for_status()
                    return response
            agent_metrics.MODEL_RETRIES.labels(which).inc()
            # The random part stops everybody from coming back at the same moment.
            await asyncio.sleep(wait + random.random())


async def send(which, body):
    return message_of(await post(which, "/chat/completions", {"temperature": 0, **body}))


async def ask(which, messages, max_tokens=4000):
    """Returns the part of the model's answer between { and }, as text."""
    try:
        answer = (await send(which, {"messages": messages, "max_tokens": max_tokens}))["content"]
        if "{" not in answer:
            raise NoForm(answer)
        # Models like to put ```json around their answer.
        return answer[answer.index("{") : answer.rindex("}") + 1]
    except NoForm:
        raise
    except Exception as error:
        raise ModelError(f"{which} did not answer: {type(error).__name__}") from error


async def ask_with_tools(which, messages, tools, max_tokens=4000):
    """Returns the model's message: either with "tool_calls", or with its answer in "content"."""
    try:
        message = await send(which, {"messages": messages, "max_tokens": max_tokens, **({"tools": tools} if tools else {})})
    except Exception as error:
        raise ModelError(f"{which} did not answer: {type(error).__name__} {getattr(getattr(error, 'response', None), 'status_code', '')}") from error
    # Its own thoughts go back to it in the next round, so it doesn't lose the thread.
    # Everybody has another name for them: OpenRouter, vLLM, and NVIDIA Dynamo. The first one that is there goes back.
    thoughts = next((name for name in ("reasoning_details", "reasoning", "reasoning_content") if message.get(name)), None)
    return {"role": "assistant", **{name: message[name] for name in ("content", "tool_calls", thoughts) if message.get(name)}}


DIMENSIONS = 1024  # numbers per text. This model can give 4096, but the first 1024 say almost as much


async def embed(texts):
    """One list of numbers per text. Texts with a similar meaning get similar numbers."""
    try:
        response = await post("EMBED", "/embeddings", {"input": texts}, waits=(0.5, 2))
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
        response = await post("RERANK", "/rerank", {"query": question, "documents": texts}, waits=(0.5, 2))
        scores = {row["index"]: row["relevance_score"] for row in response.json()["results"]}
        return [scores[number] for number in range(len(texts))]
    except Exception as error:
        raise ModelError(f"RERANK did not answer: {type(error).__name__}") from error
