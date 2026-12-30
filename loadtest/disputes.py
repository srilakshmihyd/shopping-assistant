"""Pretend customers with a dispute. Each one goes the whole way: chat, receipt, decision, refund.

    ./loadtest/run.sh disputes 500 20      500 an hour, for 20 minutes

The receipts are real PDF files, so the locked rooms have real work. Only the AI models are stand-ins.
Five kinds of customers:   45%  the receipt shows 4 dollars less   → our code refunds 4 dollars
                           15%  buy something now, and then the same → our code refunds 4 dollars
                           10%  the receipt shows the same total   → rejected
                           10%  don't know the payment             → a person must decide
                           20%  only have a question
Half of them also ask something while they wait, or come back later and ask how it ended.
"""

import asyncio
import os
import random
import signal
import time
from collections import Counter, defaultdict

import httpx

SITE = os.environ.get("SITE", "http://localhost:8000")
PER_HOUR = float(os.environ.get("PER_HOUR", 500))
MINUTES = float(os.environ.get("MINUTES", 10))
FIRST = int(os.environ.get("FIRST_USER", 1))
LONGEST_WAIT = 20 * 60  # for one receipt
YESTERDAY = time.strftime("%m/%d/%Y", time.gmtime(time.time() - 24 * 3600))
TODAY = time.strftime("%m/%d/%Y", time.gmtime())

seconds = defaultdict(list)  # step -> how long
ends = Counter()  # how the disputes ended
problems = Counter()
open_now = 0
most_open = 0


class Wrong(Exception):
    """Something came out that may not happen."""


def pdf(lines):
    """A small real PDF with these lines."""
    text = "BT /F1 26 Tf 60 720 Td 44 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 5 0 R /Resources << /Font << /F1 4 0 R >> >> >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(text)} >>\nstream\n{text}\nendstream",
    ]
    out, places = "%PDF-1.4\n", []
    for number, content in enumerate(objects, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n{content}\nendobj\n"
    table = "".join(f"{place:010} 00000 n \n" for place in places)
    return (out + f"xref\n0 {len(places) + 1}\n0000000000 65535 f \n{table}trailer << /Size {len(places) + 1} /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF").encode()


class Customer:
    def __init__(self, web, number):
        self.web = web
        self.cookies = {"session": f"load-{number % 3000 + 1}"}
        self.total = 20.80 + 10 * (number // 3000 % 3)  # each customer has 3 payments (seed.py)

    async def call(self, step, method, path, **more):
        """Like a person: when it says "please try again", they do, up to 5 times."""
        start = time.time()
        for attempt in range(5):
            try:
                answer = await self.web.request(method, f"{SITE}/api{path}", cookies=self.cookies, **more)
                if answer.status_code == 200:
                    seconds[step].append(time.time() - start)
                    return answer.json()
                problem = f"{step}: {answer.status_code}"
            except httpx.HTTPError as error:
                problem = f"{step}: {type(error).__name__}"
            problems[problem] += 1
            await asyncio.sleep(3 + random.random() * 4)
        raise Wrong(f"{step} failed 5 times")

    async def say(self, step, text, expect):
        answer = (await self.call(step, "POST", "/chat", json={"text": text}))["messages"][-1]["text"]
        if expect not in answer:
            raise Wrong(f"{step}: expected “{expect}”, got “{answer[:80]}”")

    async def wait_for(self, step, text):
        start = time.time()
        while time.time() - start < LONGEST_WAIT:
            await asyncio.sleep(3)
            try:
                answer = await self.web.get(f"{SITE}/api/chat", cookies=self.cookies)
                messages = [m["text"] for m in answer.json()["messages"]] if answer.status_code == 200 else []
            except (httpx.HTTPError, ValueError):
                continue
            if any(text in message for message in messages):
                seconds[step].append(time.time() - start)
                return
            if any("could not check your files" in message for message in messages):
                raise Wrong("the receipt could not be checked")
        raise Wrong(f"{step}: no answer after {LONGEST_WAIT // 60} minutes")

    async def buy(self):
        """Buys one product, like any customer of the shop, and gives its total."""
        await self.call("buy", "POST", "/purchases", json={"product_id": f"load-{random.randrange(20)}"})
        waiting = [p for p in (await self.call("buy", "GET", "/state"))["purchases"] if p["status"] == "waiting"]
        await self.call("pay", "POST", f"/purchases/{waiting[0]['id']}/pay", json={"card_id": "pm_pretend"})
        return waiting[0]["total"]

    async def go(self):
        kind = random.choices(("less", "buyer", "same", "unknown", "question"), (45, 15, 10, 10, 20))[0]
        day = YESTERDAY
        if kind == "buyer":
            self.total, day = await self.buy(), TODAY
            await asyncio.sleep(random.uniform(1, 4))
        await self.call("new chat", "POST", "/chat/new")
        if kind == "question":
            await self.say("question", "How long do refunds take?", "From our rules")
            return "question answered"
        await self.say("find payment", f"Pretend store, {day}, ${self.total:.2f}", "I found it")
        await asyncio.sleep(random.uniform(1, 4))
        if kind == "unknown":
            await self.say("decision", "I don't know this payment", "human agent")
            return "a person decides"
        await self.say("problem", "My receipt shows a lower total", "receipt")
        total = self.total - (0 if kind == "same" else 4)
        receipt = pdf(["Pretend store", f"Date: {day}", f"TOTAL {total:.2f}"])
        await self.call("upload", "POST", "/chat/files", files=[("files", ("receipt.pdf", receipt, "application/pdf"))])
        if random.random() < 0.5:  # people ask while they wait
            await self.say("question meanwhile", "How long do refunds take?", "From our rules")
        if kind == "same":
            await self.wait_for("receipt checked", "nothing to refund")
            return "rejected"
        await self.wait_for("receipt checked", "We refund the difference of $4.00")
        await self.wait_for("refund sent", "Done: we refunded $4.00")
        if random.random() < 0.5:  # and some come back later, in a new chat
            await self.call("new chat", "POST", "/chat/new")
            await self.say("asks about it later", "What happened with my last dispute?", "Your last dispute is refunded")
        return "bought, then refunded" if kind == "buyer" else "refunded"


async def one(web, number):
    global open_now, most_open
    open_now += 1
    most_open = max(most_open, open_now)
    start = time.time()
    try:
        ends[await Customer(web, number).go()] += 1
        seconds["everything"].append(time.time() - start)
    except Wrong as error:
        ends["WRONG"] += 1
        problems[str(error)] += 1
    except Exception as error:
        ends["WRONG"] += 1
        problems[f"{type(error).__name__}: {str(error)[:80]}"] += 1
    open_now -= 1


async def main():
    number, tasks, start = FIRST - 1, [], time.time()
    enough = asyncio.Event()  # the chaos test can send the customers home earlier
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, enough.set)
    async with httpx.AsyncClient(timeout=90, limits=httpx.Limits(max_connections=500)) as web:
        while time.time() - start < MINUTES * 60 and not enough.is_set():
            tasks.append(asyncio.create_task(one(web, number)))
            number += 1
            if number % 25 == 0:
                print(f"{(time.time() - start) / 60:5.1f} min: {len(tasks)} came, {sum(ends.values())} finished, {open_now} open, {ends['WRONG']} wrong", flush=True)
            # Real customers don't come like a clock.
            await asyncio.sleep(random.expovariate(PER_HOUR / 3600))
        print(f"No more new customers. Waiting for the last {open_now}...", flush=True)
        await asyncio.gather(*tasks)
    report(time.time() - start)


def report(took):
    done = sum(ends.values())
    print(f"\n===== DISPUTES: {done} in {MINUTES:g} minutes ({PER_HOUR:g} an hour), all finished after {took / 60:.1f} minutes. At most {most_open} at once\n")
    for end, count in ends.most_common():
        print(f"  {end:22} {count}")
    print(f"\n  {'seconds':20} {'middle':>8} {'95 of 100':>10} {'slowest':>8}")
    for step in ("buy", "pay", "new chat", "find payment", "problem", "decision", "question", "upload", "question meanwhile", "receipt checked", "refund sent", "asks about it later", "everything"):
        if times := sorted(seconds[step]):
            print(f"  {step:20} {times[len(times) // 2]:8.1f} {times[int(len(times) * 0.95)]:10.1f} {times[-1]:8.1f}")
    print("\n  Problems (customers tried again):" if problems else "\n  No problems.")
    for problem, count in problems.most_common(12):
        print(f"    {count} x {problem}")
    goals = {"every dispute ended right": not ends["WRONG"], "95 of 100 chat answers within 15 s": good("question", 15) and good("find payment", 15),
             "95 of 100 receipts checked within 3 minutes": good("receipt checked", 180)}
    print("\n  Goals:")
    for goal, reached in goals.items():
        print(f"    {'✓' if reached else '✗'} {goal}")
    raise SystemExit(not all(goals.values()))


def good(step, limit):
    times = sorted(seconds[step])
    return not times or times[int(len(times) * 0.95)] <= limit


if __name__ == "__main__":
    asyncio.run(main())
