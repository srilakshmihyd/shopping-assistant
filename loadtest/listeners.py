"""The open pages of the pretend customers. k6 does the clicking, and this does the listening.

Like our real website: one open connection for each customer, and when the
server says "news", the page fetches its data again.
"""

import asyncio
import os
import time

import httpx

SITE = os.environ["SITE"]
USERS = int(os.environ["USERS"])
ARRIVE = float(os.environ.get("ARRIVE", 60))  # they arrive during the first minute, like in users.js
SECONDS = float(os.environ.get("SECONDS", 250))

counts = {"open": 0, "most open": 0, "news": 0, "page updates that failed": 0, "lost connections": 0}


async def one_page(client, user, end):
    await asyncio.sleep(ARRIVE * user / USERS)
    cookies = {"Cookie": f"session=load-{user % 2000 + 1}"}
    while time.time() < end:
        try:
            async with client.stream("GET", f"{SITE}/api/events", headers=cookies) as line:
                line.raise_for_status()
                counts["open"] += 1
                counts["most open"] = max(counts["most open"], counts["open"])
                try:
                    async for text in line.aiter_lines():
                        if text == "data: news":
                            counts["news"] += 1
                            page = await client.get(f"{SITE}/api/state", headers=cookies)
                            counts["page updates that failed"] += page.status_code != 200
                finally:
                    counts["open"] -= 1
        except httpx.HTTPError:
            counts["lost connections"] += 1
            await asyncio.sleep(3)  # like the browser


async def main():
    end = time.time() + SECONDS
    timeout = httpx.Timeout(30, read=60)
    async with httpx.AsyncClient(timeout=timeout, limits=httpx.Limits(max_connections=None)) as client:
        pages = [asyncio.create_task(one_page(client, user, end)) for user in range(USERS)]
        await asyncio.sleep(SECONDS)
        for page in pages:
            page.cancel()
        await asyncio.gather(*pages, return_exceptions=True)
    del counts["open"]
    print("OPEN PAGES:", ", ".join(f"{name}: {number}" for name, number in counts.items()))


asyncio.run(main())
