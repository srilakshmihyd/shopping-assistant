"""A pretend SerpApi. As slow as the real one, but free and without limits."""

import asyncio
import random

from fastapi import FastAPI

app = FastAPI()


@app.get("/search")
async def search(engine: str, k: str = "", q: str = ""):
    words = k or q
    amazon = engine == "amazon"
    # Our trace showed 2.5 seconds for Amazon and 2 for Google.
    await asyncio.sleep(random.uniform(2.2, 2.6) if amazon else random.uniform(1.8, 2.2))
    items = [
        {
            "asin": f"{words}-{i}",
            "product_id": f"{words}-{i}",
            "title": f"Pretend {words} {i}",
            "link": "https://example.com/product",
            "product_link": "https://example.com/product",
            "source": "Pretend store",
            "extracted_price": 20.0 + i * 5,
        }
        for i in range(8)
    ]
    return {"organic_results" if amazon else "shopping_results": items}
