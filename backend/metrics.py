"""Numbers for our dashboard: how many requests, how long they take, how many fail.

Prometheus collects them every 15 seconds from port 9100, which is only
reachable inside the cluster. Grafana draws them (see k8s/monitoring.yaml).
"""

import time

from prometheus_client import Gauge, Histogram, start_http_server

import events
import jobs
from config import get_setting
from db import get_pool

REQUESTS = Histogram(
    "shop_request_seconds",
    "How long requests take",
    ["method", "path", "status"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.35, 0.5, 0.75, 1, 1.5, 2, 2.5, 3, 5, 10, 30),
)
OPEN_PAGES = Gauge("shop_open_pages", "Pages that are listening for news")
JOBS = Gauge("shop_jobs_waiting", "Jobs in the line, waiting or being done")
JOBS_FAILED = Gauge("shop_jobs_failed", "Jobs that failed 5 times")
WAITING = Gauge("shop_database_waiting", "Requests waiting for a free database connection")

NOT_COUNTED = ("/api/health", "/api/events")  # asked by Google, and open for hours


class Measure:
    """Wraps the whole backend and times every request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] in NOT_COUNTED:
            return await self.app(scope, receive, send)
        status = 500  # if it crashes before answering

        async def send_and_look(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        started = time.perf_counter()
        try:
            await self.app(scope, receive, send_and_look)
        finally:
            route = scope.get("route")
            # "/api/cart/{product_id}" and not one line for each product
            path = getattr(route, "path", "unknown")
            REQUESTS.labels(scope["method"], path, status).observe(time.perf_counter() - started)


def start():
    OPEN_PAGES.set_function(lambda: sum(len(pages) for pages in list(events.open_pages.values())))
    WAITING.set_function(lambda: get_pool().get_stats().get("requests_waiting", 0))
    JOBS.set_function(lambda: jobs.how_many(jobs.line()))
    JOBS_FAILED.set_function(lambda: jobs.how_many(f"failed-{jobs.line()}"))
    port = get_setting("METRICS_PORT")
    if port:
        start_http_server(int(port))
