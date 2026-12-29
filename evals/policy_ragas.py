"""Scores the answers of the last exam with RAGAS (run policy_exam.py first).

   python evals/policy_ragas.py exam

faithfulness       does every statement of the answer come from the rules we found?
answer relevancy   does the answer fit the question?
context precision  are the useful rules at the top?
context recall     did we find everything that the correct answer needs?
"""

import asyncio
import json
import sys
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent / "backend"))
from openai import AsyncOpenAI  # noqa: E402
from ragas.embeddings import OpenAIEmbeddings  # noqa: E402
from ragas.llms import llm_factory  # noqa: E402
from ragas.metrics.collections import AnswerRelevancy, ContextPrecision, ContextRecall, Faithfulness  # noqa: E402

from config import get_setting  # noqa: E402
from policy_answer import DONT_KNOW  # noqa: E402

client = AsyncOpenAI(base_url="https://openrouter.ai/api/v1", api_key=get_setting("OPENROUTER_API_KEY"), max_retries=4, timeout=90)
llm = llm_factory("deepseek/deepseek-v4.1-flash-1214", client=client, max_tokens=6000)  # fast, and not from the family of GPT-OSS
embeddings = OpenAIEmbeddings(client=client, model="qwen/qwen3-embedding-8b")

METRICS = {
    "faithfulness": (Faithfulness(llm=llm), ("user_input", "response", "retrieved_contexts")),
    "answer relevancy": (AnswerRelevancy(llm=llm, embeddings=embeddings), ("user_input", "response")),
    "context precision": (ContextPrecision(llm=llm), ("user_input", "reference", "retrieved_contexts")),
    "context recall": (ContextRecall(llm=llm), ("user_input", "reference", "retrieved_contexts")),
}


async def score(name, row, busy):
    metric, needs = METRICS[name]
    values = {
        "user_input": row["clear"],
        "response": row["got"],
        "reference": row["answer"],
        "retrieved_contexts": [f"{rule['chapter']} > {rule['section']}\n{rule['rule']}" for rule in row["rules"]],
    }
    async with busy:
        try:
            return float((await metric.ascore(**{need: values[need] for need in needs})).value)
        except Exception as error:
            return f"{type(error).__name__}: {str(error)[:120]}"


async def main(part):
    rows = json.loads((HERE / f"answers-{part}.json").read_text())
    # Only questions that we answered from rules. For "I don't know", RAGAS has nothing to check.
    rows = [row for row in rows if row["sections"] and row["rules"] and row["clear"] and row["got"] != DONT_KNOW]
    busy = asyncio.Semaphore(48)
    lines = [f"# RAGAS, {part} questions", "", f"{len(rows)} answers, judged by DeepSeek V4.1 Flash", "", "| Metric | Average | Lowest |", "|---|---|---|"]
    results = await asyncio.gather(*[asyncio.gather(*[score(name, row, busy) for row in rows]) for name in METRICS])
    for name, scores in zip(METRICS, results):
        good = [(value, row["question"]) for value, row in zip(scores, rows) if isinstance(value, float) and value == value]
        lines.append(f"| {name} | {sum(value for value, _ in good) / len(good):.2f} | {min(good)[0]:.2f}: {min(good)[1]} |" if good else f"| {name} | failed: {scores[0]} | |")
        if len(good) < len(scores):
            lines.append(f"| | {len(scores) - len(good)} not scored | {next((s for s in scores if isinstance(s, str)), 'nan')} |")
    text = "\n".join(lines) + "\n"
    (HERE / f"ragas-report-{part}.md").write_text(text)
    print(text)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
