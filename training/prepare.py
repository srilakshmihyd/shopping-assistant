"""Chooses the examples for the training: only good ones, none like a test question, in the form that vLLM uses.

    python training/prepare.py all.jsonl training/examples.jsonl
"""

import asyncio
import json
import random
import sys
from collections import Counter
from pathlib import Path

import tool_test
import world

TOO_SIMILAR = 0.90  # 1 = the same meaning


async def numbers(texts):
    groups = [texts[i : i + 100] for i in range(0, len(texts), 100)]
    return [row for rows in await asyncio.gather(*[world.model.embed(group) for group in groups]) for row in rows]


def clean(message):
    if message["role"] != "assistant":
        return message
    thoughts = "".join(part.get("text") or "" for part in message.get("reasoning_details", []))
    calls = [{"id": c["id"], "type": "function", "function": {"name": c["function"]["name"], "arguments": c["function"]["arguments"]}} for c in message["tool_calls"]]
    return {"role": "assistant", "reasoning": thoughts, "tool_calls": calls}


async def main(source, target):
    examples = [json.loads(line) for line in Path(source).read_text().splitlines()]
    good = [e for e in examples if not e["bad"] and all(len(m.get("tool_calls") or []) == 1 for m in e["messages"] if m["role"] == "assistant")]
    print(f"{len(examples)} made, {len(good)} good")
    tests = [t["question"] for t in tool_test.tests] + [json.loads(line)["question"] for line in (world.HERE.parent / "policies/gold.jsonl").read_text().splitlines()]
    mine, theirs = await asyncio.gather(numbers([e["question"] for e in good]), numbers(tests))
    kept, seen, out = [], set(), []
    for e, a in zip(good, mine):
        closest = max(range(len(tests)), key=lambda i: sum(x * y for x, y in zip(a, theirs[i])))
        likeness = sum(x * y for x, y in zip(a, theirs[closest]))
        words = " ".join(e["question"].lower().split())
        if likeness >= TOO_SIMILAR:
            out.append((round(likeness, 2), e["question"], tests[closest]))
        elif words not in seen:
            seen.add(words)
            kept.append(e)
    print(f"{len(out)} too similar to a test question, {len(good) - len(out) - len(kept)} double, {len(kept)} kept")
    for row in sorted(out, reverse=True)[:3] + sorted(out)[:5]:
        print("  ", row)
    random.Random(1).shuffle(kept)
    tools = [*await world.list_tools(1, 1), world.research.GIVE_ANSWER]
    # Every tenth example is not for training. It shows whether the model learns, or only memorizes.
    rows = [{"kind": e["kind"], "part": "check" if n % 10 == 0 else "train", "today": e["today"], "messages": [clean(m) for m in e["messages"]]} for n, e in enumerate(kept)]
    Path(target).write_text(json.dumps({"tools": tools}) + "\n" + "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows))
    print(Counter(row["part"] for row in rows), Counter(row["kind"] for row in rows))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
