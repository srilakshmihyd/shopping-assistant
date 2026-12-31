"""How many customers can one GPU help at the same time? Runs on the GPU pod, next to vLLM.

    serve/bin/python load.py examples.jsonl trained 1,8,24,64,128 [seconds for each]

It sends real steps of our agent: our instructions, the tools, and the conversation so far.
"8 at once" means 8 customers. Each one sends the next question as soon as the answer is there.

Usually the steps come in a mixed order. With ORDER=chat every customer has whole conversations, step after step.
METRICS=http://127.0.0.1:8081,http://127.0.0.1:8082 when the numbers of vLLM are somewhere else (Dynamo).
"""

import asyncio
import itertools
import json
import os
import random
import re
import sys
import time

import aiohttp

URL = os.environ.get("URL", "http://127.0.0.1:8000")
METRICS = os.environ.get("METRICS", URL).split(",")
numbers_of_chats = itertools.count(random.randrange(10**9))


def requests(path, model):
    lines = open(path).read().splitlines()
    tools = json.loads(lines[0])["tools"]
    chats = []
    for line in lines[1:]:
        found = []
        messages = json.loads(line)["messages"]
        # In real life it is the same day for everybody. vLLM then remembers the beginning, and doesn't read it again.
        messages[0]["content"] = re.sub(r"Today is [^.]*\.", "Today is Wednesday, 2026-12-30.", messages[0]["content"])
        for n, message in enumerate(messages):
            if message["role"] == "assistant":
                found.append({"model": model, "messages": messages[:n], "tools": tools, "temperature": 0, "max_tokens": 4000, "stream": True, "stream_options": {"include_usage": True}})
        chats.append(found)
    random.Random(7).shuffle(chats)
    if os.environ.get("ORDER") == "chat":
        return chats
    steps = [[step] for chat in chats for step in chat]
    random.Random(7).shuffle(steps)
    return steps


def as_new(chat):
    """The same conversation, but from a new customer. Otherwise vLLM would remember it from the last test."""
    number = f"(chat {next(numbers_of_chats)}) "
    return [{**step, "messages": [step["messages"][0], {**step["messages"][1], "content": number + step["messages"][1]["content"]}, *step["messages"][2:]]} for step in chat]


async def one(session, body):
    start = time.monotonic()
    first, usage = None, {}
    async with session.post(URL + "/v1/chat/completions", json=body) as response:
        response.raise_for_status()
        async for line in response.content:
            if line.startswith(b"data: {"):
                part = json.loads(line[6:])
                usage = part.get("usage") or usage
                delta = (part.get("choices") or [{}])[0].get("delta") or {}
                if first is None and any(delta.get(name) for name in ("content", "reasoning", "reasoning_content", "tool_calls")):
                    first = time.monotonic() - start
    return {"first": first, "all": time.monotonic() - start, "in": usage["prompt_tokens"], "out": usage["completion_tokens"]}


async def numbers(session):
    """What vLLM says about itself."""
    text = ""
    for address in METRICS:
        async with session.get(address + "/metrics") as response:
            text += await response.text() + "\n"
    total = lambda name: sum(float(value) for value in re.findall(rf"^vllm:{name}(?:{{.*}})? (\S+)$", text, re.M))
    return {name: total(name) for name in ("kv_cache_usage_perc", "num_requests_waiting", "prefix_cache_queries_total", "prefix_cache_hits_total", "num_preemptions_total", "spec_decode_num_drafts_total", "spec_decode_num_draft_tokens_total", "spec_decode_num_accepted_tokens_total")}


async def level(session, chats, at_once, seconds):
    end = time.monotonic() + seconds
    done, failed, seen = [], [], []

    async def customer():
        while time.monotonic() < end:
            try:
                for body in as_new(next(chats)):
                    done.append(await one(session, body))
            except Exception as error:
                failed.append(repr(error)[:150])
                await asyncio.sleep(0.5)

    async def watch():
        while True:
            seen.append(await numbers(session))
            await asyncio.sleep(1)

    before, start = await numbers(session), time.monotonic()
    watching = asyncio.create_task(watch())
    await asyncio.gather(*[customer() for _ in range(at_once)])
    took = time.monotonic() - start
    watching.cancel()
    after = await numbers(session)

    def at(name, share):
        values = sorted(row[name] for row in done if row[name] is not None)
        return values[int(share * (len(values) - 1))]

    grew = lambda name: after[name] - before[name]
    print(
        f"{at_once:4} at once | {len(done) / took:5.1f} answers/s | {sum(row['out'] for row in done) / took:6.0f} tokens/s"
        f" | first word {at('first', 0.5):.2f} s, slowest 5% {at('first', 0.95):.2f} s | whole answer {at('all', 0.5):.2f} s, slowest 5% {at('all', 0.95):.2f} s"
        f" | memory for conversations {max(row['kv_cache_usage_perc'] for row in seen):.1%} | waiting {max(row['num_requests_waiting'] for row in seen):.0f} | thrown out {grew('num_preemptions_total'):.0f}"
        f" | remembered {grew('prefix_cache_hits_total') / max(grew('prefix_cache_queries_total'), 1):.0%} | tokens in {sum(row['in'] for row in done) // len(done)}, out {sum(row['out'] for row in done) // len(done)}"
        + (f" | guessed words that were right {grew('spec_decode_num_accepted_tokens_total') / grew('spec_decode_num_draft_tokens_total'):.0%}, words per round {1 + grew('spec_decode_num_accepted_tokens_total') / grew('spec_decode_num_drafts_total'):.2f}" if grew("spec_decode_num_drafts_total") else "")
        + f" | {len(done)} done, {len(failed)} failed {failed[:1] or ''}",
        flush=True,
    )


async def main():
    chats = itertools.cycle(requests(sys.argv[1], sys.argv[2]))
    seconds = float(sys.argv[4]) if len(sys.argv) > 4 else 20
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=0), timeout=aiohttp.ClientTimeout(total=300)) as session:
        await asyncio.gather(*[one(session, next(chats)[0]) for _ in range(16)])  # warm up
        for at_once in map(int, sys.argv[3].split(",")):
            await level(session, chats, at_once, seconds)


asyncio.run(main())
