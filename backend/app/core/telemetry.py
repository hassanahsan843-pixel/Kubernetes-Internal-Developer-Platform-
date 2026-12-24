"""Traces, logs and metrics of the platform itself.

A trace follows a request into the background job that it started. A job that starts the
next job begins a new trace with a link back, so watching a release for minutes does not
become one endless trace.
"""

import logging
from contextlib import contextmanager
from contextvars import ContextVar

from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.logs import SeverityNumber
from opentelemetry.sdk.logs import LoggerProvider
from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import Counter

from app.core.config import get_settings
from app.core.context import correlation_id, tracer

CARRIED = "_trace"  # the argument in which a job carries its origin
JOBS = Counter("idp_jobs_total", "Background jobs", ["task", "result"])
_in_job: ContextVar[bool] = ContextVar("in_job", default=False)
_SEVERITY = {
    "DEBUG": SeverityNumber.DEBUG, "INFO": SeverityNumber.INFO, "WARNING": SeverityNumber.WARN,
    "ERROR": SeverityNumber.ERROR, "CRITICAL": SeverityNumber.FATAL,
}  # fmt: skip


class _Ship(logging.Handler):
    """Sends the same line that is printed. The collector removes secrets from it."""

    def __init__(self, provider: LoggerProvider, formatter: logging.Formatter):
        super().__init__()
        self.logger = provider.get_logger("idp")
        self.setFormatter(formatter)

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(("opentelemetry", "urllib3")):
            return  # a failed delivery must not produce more to deliver
        try:
            self.logger.emit(
                timestamp=int(record.created * 1e9), body=self.format(record),
                severity_text=record.levelname,
                severity_number=_SEVERITY.get(record.levelname, SeverityNumber.INFO),
            )  # fmt: skip
        except Exception:
            self.handleError(record)


def start(name: str) -> None:
    """Called once by each process. Without an address, trace IDs still appear in the logs."""
    settings = get_settings()
    resource = Resource.create({"service.name": name})
    traces = TracerProvider(resource=resource)
    if settings.telemetry_url:
        # The gateway finds the collector by this name.
        options = {"headers": {"Host": settings.telemetry_host}, "timeout": 3}
        traces.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(f"{settings.telemetry_url}/v1/traces", **options))
        )
        logs = LoggerProvider(resource=resource)
        logs.add_log_record_processor(
            BatchLogRecordProcessor(OTLPLogExporter(f"{settings.telemetry_url}/v1/logs", **options))
        )
        root = logging.getLogger()
        root.addHandler(_Ship(logs, root.handlers[0].formatter))
        # While the cluster is away, every batch would be reported as lost.
        logging.getLogger("opentelemetry").setLevel(logging.CRITICAL)
    trace.set_tracer_provider(traces)


def origin() -> dict[str, str | bool]:
    """What a new job must know about the request or job that created it."""
    carried: dict[str, str | bool] = {"correlation_id": correlation_id.get()}
    propagate.inject(carried)
    carried["link"] = _in_job.get()
    return carried


@contextmanager
def job_span(task: str, carried: dict | None):
    carried = carried or {}
    correlation_id.set(carried.get("correlation_id", ""))
    _in_job.set(True)
    parent, links = propagate.extract(carried), []
    if carried.get("link"):
        before = trace.get_current_span(parent).get_span_context()
        links = [trace.Link(before)] if before.is_valid else []
        parent = None
    with tracer.start_as_current_span(
        f"job {task}", context=parent, links=links, kind=trace.SpanKind.CONSUMER
    ) as span:
        yield span


async def around_job(call_next, context, worker):
    """Runs around every job. Jobs that only look around on a timer make no trace."""
    task, arguments = context.job.task_name, context.job.task_kwargs
    carried = arguments.pop(CARRIED, None)
    result = "error"
    try:
        if "timestamp" in arguments:
            _in_job.set(True)
            done = await call_next()
        else:
            with job_span(task, carried):
                done = await call_next()
        result = "success"
        return done
    finally:
        JOBS.labels(task, result).inc()
