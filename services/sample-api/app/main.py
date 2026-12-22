"""Sample service: a small catalog API with health probes, metrics and JSON logs."""

import json
import logging
import os
import sys
import time

from fastapi import FastAPI, Path, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest

from app.pricing import price

VERSION = os.environ.get("APP_VERSION", "dev")

REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "code"])
LATENCY = Histogram("http_request_duration_seconds", "HTTP request duration", ["method", "route"])


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": self.formatTime(record),
            "level": record.levelname,
            "service": "sample-api",
            "version": VERSION,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry)


handler = logging.StreamHandler(sys.stdout)
handler.setFormatter(JsonFormatter())
logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)

app = FastAPI(title="sample-api", version=VERSION)


@app.middleware("http")
async def measure(request: Request, call_next):
    start = time.perf_counter()
    code = 500  # An unhandled exception reaches the client as a 500.
    try:
        response = await call_next(request)
        code = response.status_code
        response.headers["X-App-Version"] = VERSION
        return response
    finally:
        # Use the route template, not the raw path, to keep label values bounded.
        route = getattr(request.scope.get("route"), "path", "unmatched")
        if route not in {"/metrics", "/livez", "/readyz", "/startupz"}:
            REQUESTS.labels(request.method, route, str(code)).inc()
            LATENCY.labels(request.method, route).observe(time.perf_counter() - start)


@app.get("/livez")
@app.get("/readyz")
@app.get("/startupz")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/metrics", include_in_schema=False)
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/items/{item_id}")
def get_item(item_id: int = Path(ge=0, le=10_000)) -> dict[str, int | str]:
    return {"id": item_id, "price_cents": price(item_id), "currency": "USD"}
