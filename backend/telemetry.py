"""A stopwatch for every request: how long did each part take?

The timings go to Google Cloud Trace. It is switched on by TRACE_PROJECT,
which is set in k8s/backend.yaml, so nothing is sent from a laptop.
"""

from opentelemetry import trace
from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from config import get_setting


def start(app):
    project = get_setting("TRACE_PROJECT")
    if project:
        measure(app, CloudTraceSpanExporter(project_id=project))


def measure(app, exporter):
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(exporter))  # sends in the background
    trace.set_tracer_provider(provider)

    # Three stopwatches: our own addresses, other services, and the database.
    FastAPIInstrumentor.instrument_app(app, excluded_urls="api/health,api/events", exclude_spans=["receive", "send"])
    HTTPXClientInstrumentor().instrument(async_request_hook=hide_secrets)
    PsycopgInstrumentor().instrument()


async def hide_secrets(span, request):
    """SerpApi's address contains our key, so never record what follows the "?"."""
    address = str(request.url.copy_with(query=None))
    for name in ("http.url", "url.full"):
        if name in (span.attributes or {}):
            span.set_attribute(name, address)
    engine = request.url.params.get("engine", "")
    span.update_name(f"{request.url.host} {engine or request.url.path}".strip())
