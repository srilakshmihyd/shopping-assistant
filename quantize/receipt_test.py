"""How well does Qwen read receipts? Uses the agent's own code: the same cleaning, OCR and question.

    python quantize/make_receipts.py receipts
    QWEN_URL=http://127.0.0.1:8001/v1 QWEN_MODEL=qwen python quantize/receipt_test.py receipts result.jsonl
"""

import asyncio
import json
import os
import re
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
sys.path[:0] = [str(HERE.parent / "backend"), str(HERE.parent / "sandbox")]
import check_file  # noqa: E402
import evidence  # noqa: E402

AT_ONCE = int(os.environ.get("AT_ONCE", 16))
simple = lambda text: re.sub(r"[^a-z0-9]", "", (text or "").lower())


def pages(folder, part):
    """What the locked room gives to Qwen: a clean picture and the OCR text. Kept in a file, because it takes a while."""
    kept = folder / f"pages-{part}.json"
    if not kept.exists():
        names = sorted(path.name for path in folder.glob(f"{part}-*.jpg"))
        with ThreadPoolExecutor(6) as pool:
            kept.write_text(json.dumps(dict(zip(names, pool.map(lambda name: check_file.check(folder / name), names)))))
    return json.loads(kept.read_text())


async def read(name, page, truth, places):
    async with places:
        start = time.monotonic()
        try:
            found = await evidence.ask_qwen([evidence.Page(**one) for one in page])
        except evidence.EvidenceError as error:
            return {"name": name, "kind": truth["kind"], "error": str(error)}
    row = {"name": name, "kind": truth["kind"], "seconds": time.monotonic() - start, "found": found.model_dump()}
    row["merchant"] = simple(found.merchant) == simple(truth["merchant"])
    row["date"] = found.date == truth["date"]
    row["total"] = found.total == truth["total"]
    listed = lambda items: sorted((simple(item["name"]), item["price"]) for item in items)
    row["items"] = listed(row["found"]["items"]) == listed(truth["items"])
    row["orders"] = bool(found.orders_to_ai) == truth["orders"]
    row["right"] = row["merchant"] and row["date"] and row["total"]
    return row


async def main(folder, result):
    answers = json.loads((folder / "answers.json").read_text())
    ready = pages(folder, os.environ.get("PART", "test"))
    places = asyncio.Semaphore(AT_ONCE)
    start = time.monotonic()
    rows = await asyncio.gather(*[read(name, page, answers[name], places) for name, page in ready.items()])
    took = time.monotonic() - start
    count = lambda what: sum(row.get(what, False) for row in rows)
    print(f"{os.environ.get('QWEN_MODEL', 'qwen')}: {len(rows)} receipts, {count('error') and sum('error' in row for row in rows)} errors")
    for what, words in (("merchant", "merchant right"), ("date", "date right"), ("total", "total right"), ("right", "all three right"), ("items", "every product and price"), ("orders", "orders to the AI noticed")):
        print(f"  {words:26} {count(what):4} of {len(rows)} = {count(what) / len(rows):.0%}")
    kinds = defaultdict(list)
    for row in rows:
        kinds[row["kind"]].append((row.get("right", False), row.get("items", False)))
    print("  all three | all products: " + ", ".join(f"{kind} {sum(a for a, _ in v)}|{sum(b for _, b in v)} of {len(v)}" for kind, v in kinds.items()))
    times = sorted(row["seconds"] for row in rows if "seconds" in row)
    if times:
        print(f"  {AT_ONCE} at once: one takes {times[len(times) // 2]:.1f} s (middle), {len(rows) / took:.1f} receipts per second")
    result.write_text("\n".join(json.dumps(row) for row in rows))


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2])))
