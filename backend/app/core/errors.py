"""Every error leaves the API as application/problem+json with a stable code."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException

from app.core.context import correlation_id

log = logging.getLogger(__name__)


class Problem(Exception):
    def __init__(self, status: int, code: str, detail: str):
        super().__init__(detail)
        self.status, self.code, self.detail = status, code, detail


def not_found(what: str) -> Problem:
    return Problem(404, f"{what}_not_found", f"No such {what}, or you cannot access it.")


def _response(status: int, code: str, detail: str, **extra) -> JSONResponse:
    body = {"type": "about:blank", "status": status, "code": code, "detail": detail}
    body |= {"correlation_id": correlation_id.get()} | extra
    return JSONResponse(body, status, media_type="application/problem+json")


def install(app: FastAPI) -> None:
    @app.exception_handler(Problem)
    async def problem(_: Request, error: Problem):
        return _response(error.status, error.code, error.detail)

    @app.exception_handler(HTTPException)
    async def http(_: Request, error: HTTPException):
        return _response(error.status_code, "http_error", str(error.detail))

    @app.exception_handler(RequestValidationError)
    async def validation(_: Request, error: RequestValidationError):
        # Leave out the submitted values: they could contain something sensitive.
        fields = [
            {"field": ".".join(map(str, item["loc"])), "message": item["msg"]}
            for item in error.errors()
        ]
        return _response(422, "invalid_request", "The request is not valid.", errors=fields)

    @app.exception_handler(DataError)
    async def value(_: Request, error: DataError):
        """A value that the database cannot hold, such as a huge number or a NUL character."""
        log.warning("value refused by the database: %s", type(error.orig).__name__)
        return _response(422, "invalid_request", "A value is too large or not allowed.")

    async def database(_: Request, error: Exception):
        log.error("database unavailable: %s", type(error).__name__)
        return _response(503, "database_unavailable", "The platform database is unavailable.")

    for kind in (OperationalError, InterfaceError, PoolTimeout):
        app.add_exception_handler(kind, database)

    @app.exception_handler(Exception)
    async def unexpected(_: Request, error: Exception):
        log.error("unhandled error", exc_info=error)
        return _response(500, "internal_error", "Something went wrong.")
