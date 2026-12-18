from __future__ import annotations

import logging
from typing import Any

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from app.settings import Settings

logger = logging.getLogger("ratebudget.otel")

REQUESTS = Counter(
    "ratebudget_requests_total",
    "Gateway requests",
    ["team", "model", "provider", "status"],
)
LATENCY = Histogram(
    "ratebudget_request_duration_seconds",
    "End-to-end request latency",
    ["team", "model", "provider", "stream"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 20, 40, 60),
)
TOKENS = Counter(
    "ratebudget_tokens_total",
    "Tokens processed",
    ["team", "provider", "direction"],
)
COST = Counter(
    "ratebudget_cost_usd_total",
    "Spend in USD",
    ["team", "provider", "model"],
)
RATE_LIMITED = Counter(
    "ratebudget_rate_limited_total",
    "Requests rejected by rate limiter",
    ["team", "reason"],
)
BUDGET_REJECTED = Counter(
    "ratebudget_budget_rejected_total",
    "Requests rejected by budget enforcement",
    ["team"],
)
FAILOVER = Counter(
    "ratebudget_failover_total",
    "Provider failovers",
    ["from_provider", "to_provider"],
)
PROVIDER_ERRORS = Counter(
    "ratebudget_provider_errors_total",
    "Provider call failures",
    ["provider", "kind"],
)
BUDGET_SPENT = Gauge(
    "ratebudget_budget_spent_usd",
    "Month-to-date spend",
    ["team"],
)
BUDGET_CAP = Gauge(
    "ratebudget_budget_cap_usd",
    "Monthly budget cap",
    ["team"],
)
INFLIGHT = Gauge(
    "ratebudget_inflight_requests",
    "In-flight proxied requests",
)


def setup_tracing(settings: Settings) -> None:
    resource = Resource.create({"service.name": settings.otel_service_name})
    provider = TracerProvider(resource=resource)
    exporter_name = settings.otel_traces_exporter.lower()
    if exporter_name == "otlp" and settings.otel_exporter_otlp_endpoint:
        endpoint = settings.otel_exporter_otlp_endpoint.rstrip("/")
        if not endpoint.endswith("/v1/traces"):
            endpoint = f"{endpoint}/v1/traces"
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        logger.info("otel_exporter", extra={"exporter": "otlp", "endpoint": endpoint})
    elif exporter_name == "console":
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
        logger.info("otel_exporter", extra={"exporter": "console"})
    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()


def instrument_app(app: Any) -> None:
    FastAPIInstrumentor.instrument_app(app, excluded_urls="/metrics,/health,/ready")


def tracer():
    return trace.get_tracer("ratebudget")


def metrics_payload() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
