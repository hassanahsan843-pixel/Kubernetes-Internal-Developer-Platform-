"""Correlation IDs, JSON logs and security headers."""

import asyncio
import json
import logging
import re
import sys
import time
import uuid
from contextvars import ContextVar

from opentelemetry import trace
from prometheus_client import Histogram

from app.core.config import get_settings

correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")
_VALID = re.compile(r"[A-Za-z0-9-]{8,64}")
_HEADERS = {
    b"x-content-type-options": b"nosniff",
    b"x-frame-options": b"DENY",
    b"referrer-policy": b"no-referrer",
    b"cache-control": b"no-store",
}
log = logging.getLogger("http")
tracer = trace.get_tracer("idp")
REQUESTS = Histogram(
    "idp_http_request_duration_seconds", "Platform API requests", ["method", "route", "code"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2.5, 5, 10),
)  # fmt: skip
_QUIET = {"/healthz", "/readyz", "/metrics"}
_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "correlation_id": correlation_id.get(),
        } | getattr(record, "fields", {})
        span = trace.get_current_span().get_span_context()
        if span.is_valid:
            entry["trace_id"] = trace.format_trace_id(span.trace_id)
            entry["span_id"] = trace.format_span_id(span.span_id)
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def configure_logging() -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    # httpx logs full URLs, and a login code would appear in one.
    logging.getLogger("httpx").setLevel(logging.WARNING)


class RequestContext:
    def __init__(self, app):
        self.app = app
        # A request takes a connection first and a thread afterwards. If more came in than there
        # are connections, those that wait for one would hold all threads, and those that have
        # one could not go on. So the others wait here, where they hold nothing.
        self.turns = asyncio.Semaphore(get_settings().database_connections)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        given = dict(scope["headers"]).get(b"x-correlation-id", b"").decode("latin-1")
        current = given if _VALID.fullmatch(given) else str(uuid.uuid7())
        correlation_id.set(current)
        started, status = time.perf_counter(), 500

        async def send_with_headers(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                present = {name.lower() for name, _ in message["headers"]}
                extra = [(k, v) for k, v in _HEADERS.items() if k not in present]
                message["headers"] = [
                    *message["headers"], *extra, (b"x-correlation-id", current.encode())
                ]  # fmt: skip
            await send(message)

        if scope["path"] in _QUIET:
            return await self.app(scope, receive, send_with_headers)
        # A caller can invent methods. Each one would otherwise become a new series.
        method = scope["method"] if scope["method"] in _METHODS else "OTHER"
        with tracer.start_as_current_span(method, kind=trace.SpanKind.SERVER) as span:
            try:
                async with self.turns:
                    await self.app(scope, receive, send_with_headers)
            finally:
                seconds = time.perf_counter() - started
                # The path only. Query strings can carry login codes.
                fields = {
                    "method": scope["method"],
                    "path": scope["path"],
                    "status": status,
                    "ms": round(seconds * 1000, 1),
                }
                log.info("request", extra={"fields": fields})
                route = _route(scope)
                span.update_name(f"{method} {route}")
                span.set_attributes({"http.request.method": method, "http.route": route,
                                     "http.response.status_code": status,
                                     "correlation.id": current})  # fmt: skip
                if status >= 500:
                    span.set_status(trace.StatusCode.ERROR)
                REQUESTS.labels(method, route, str(status)).observe(seconds)


def _route(scope) -> str:
    """The pattern, not the address, so there are only as many values as routes."""
    context = scope.get("fastapi", {}).get("effective_route_context")
    return getattr(context, "path", None) or getattr(scope.get("route"), "path", "unmatched")
