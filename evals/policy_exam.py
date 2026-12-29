"""Gives our help chat an exam with the questions in policies/gold.jsonl, and writes evals/policy-report.md.

   python evals/policy_exam.py practice     while we improve things
   python evals/policy_exam.py exam         only to know the honest score. Never improve things with these questions!

Every question goes the same way as in the chat: understand and rewrite, then work it out with the tools.
So the tool server must run (python backend/tools_server.py), with the same TOOLS_KEY.
Then a judge, a model of another family, compares our answer with the correct one.
"""

import asyncio
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
import agent  # noqa: E402
import model  # noqa: E402
from research import DONT_KNOW, find_answer  # noqa: E402

FILES = {entry["title"]: entry["file"] for entry in json.loads((HERE.parent / "policies" / "catalog.json").read_text())}
model.MODELS["JUDGE"] = "mistralai/mistral-large-4-0"

JUDGE = """You check answers of a shop's help chat. You get the question, the correct answer, and the chat's answer.
"correct": it gives the same decision and the same numbers as the correct answer. Other words, extra details that don't contradict it, or a missing side detail are fine.
"wrong": it contradicts the correct answer, gives another number or decision, or misses the main point.
If the correct answer is that the rules don't say, only an answer that clearly says it doesn't know is "correct".
First write one short sentence with your reason, then decide.
Answer only with JSON: {"reason": text, "verdict": "correct" or "wrong"}"""


async def judge(question, correct, answer):
    text = json.dumps({"question": question, "correct answer": correct, "chat's answer": answer}, ensure_ascii=False)
    return json.loads(await model.ask("JUDGE", [{"role": "system", "content": JUDGE}, {"role": "user", "content": text}]))


async def take(gold, busy):
    async with busy:
        start = time.time()
        row = {**gold, "clear": None, "rules": [], "sources": []}
        try:
            understood = await agent.understand({"messages": []}, gold["question"])
            row["as"] = understood.kind
            if understood.kind == "not_allowed":
                row["got"] = agent.NOT_ALLOWED
            else:
                # In the chat, a customer's complaint may start a dispute. Here we always want the rule.
                row["clear"] = understood.question or gold["question"]
                result = await find_answer(0, 0, row["clear"], gold["question"], understood.date or gold["payment_date"])
                row.update(got=result["answer"], rules=result["rules"], sources=result["sources"], tools=result["tools"])
        except Exception as error:
            row.update(got=f"ERROR {type(error).__name__}: {error}", **{"as": "error"})
        row["seconds"] = time.time() - start
        found = {(FILES[rule["source"].split(", version ")[0]], rule["section"]) for rule in row["rules"]}
        row["found"] = all((need["file"], need["section"]) in found for need in gold["sections"])
        if gold["kind"] == "not_allowed":
            row["good"], row["why"] = row["as"] == "not_allowed", ""
        elif gold["kind"] == "no_answer":
            row["good"], row["why"] = row["got"] == DONT_KNOW, ""
        else:
            verdict = await judge(gold["question"], gold["answer"], row["got"])
            row["good"], row["why"] = verdict["verdict"] == "correct", verdict["reason"]
        return row


async def run(part):
    golds = [json.loads(line) for line in (HERE.parent / "policies" / "gold.jsonl").open()]
    busy = asyncio.Semaphore(24)
    return await asyncio.gather(*[take(gold, busy) for gold in golds if gold["part"] == part])


def report(part, rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["kind"]].append(row)
    lines = [f"# The {part} questions", "", "| Kind | Questions | Right rules found | Right answer |", "|---|---|---|---|"]
    for kind, group in [*groups.items(), ("**All**", rows)]:
        with_rules = [row for row in group if row["sections"]]
        found = f"{sum(row['found'] for row in with_rules) / len(with_rules):.0%}" if with_rules else ""
        lines.append(f"| {kind} | {len(group)} | {found} | {sum(row['good'] for row in group) / len(group):.0%} |")
    seconds = sorted(row["seconds"] for row in rows)
    lines += ["", f"Seconds per answer: middle {seconds[len(seconds) // 2]:.1f}, 95% under {seconds[int(len(seconds) * 0.95)]:.1f}", "", "## Wrong answers", ""]
    for row in rows:
        if not row["good"]:
            lines += [f"- **{row['question']}** ({row['kind']}, seen as {row['as']})", f"  - Searched for: {row['clear']}", f"  - Correct: {row['answer']}", f"  - We said: {row['got']}", f"  - Judge: {row['why']}"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    part = sys.argv[1]
    rows = asyncio.run(run(part))
    text = report(part, rows)
    (HERE / f"policy-report-{part}.md").write_text(text)
    (HERE / f"answers-{part}.json").write_text(json.dumps(rows, default=str))  # for policy_ragas.py
    print(text)
