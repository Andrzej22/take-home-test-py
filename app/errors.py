"""Delivery-layer error handling: every error becomes an RFC 9457 problem (TD-006).

Status, code, title and detail live only in the tables below. `detail` is a fixed
string per code and never derives from exception text, request data or upstream
bodies, so nothing internal or caller-supplied is reflected (INV-5, TD-010).
"""

import http
from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from app.geolocation.errors import (
    ClientIpUnavailable,
    GeolocationError,
    GeolocationNotFound,
    InvalidIpAddress,
    InvalidUpstreamResponse,
    NonPublicIpAddress,
    ProviderRateLimited,
    ProviderTimeout,
    UpstreamError,
)
from app.schemas import ProblemDetails

PROBLEM_MEDIA_TYPE = "application/problem+json"


class _Problem(NamedTuple):
    status: int
    code: str
    title: str
    detail: str


# Titles and details are copied from the openapi.yaml examples, which are the
# source of truth. Keyed by exact type: the error hierarchy is flat on purpose.
_GEOLOCATION_PROBLEMS: Mapping[type, _Problem] = MappingProxyType(
    {
        ClientIpUnavailable: _Problem(
            400,
            "client_ip_unavailable",
            "Bad Request",
            "The client IP address could not be determined.",
        ),
        GeolocationNotFound: _Problem(
            404,
            "geolocation_not_found",
            "Not Found",
            "No geolocation data is available for this IP address.",
        ),
        InvalidIpAddress: _Problem(
            422,
            "invalid_ip",
            "Unprocessable Content",
            "The value is not a valid IPv4 or IPv6 address.",
        ),
        NonPublicIpAddress: _Problem(
            422,
            "non_public_ip",
            "Unprocessable Content",
            "The IP address is not a globally reachable unicast address.",
        ),
        UpstreamError: _Problem(
            502,
            "upstream_error",
            "Bad Gateway",
            "The geolocation data source is unreachable or failed.",
        ),
        InvalidUpstreamResponse: _Problem(
            502,
            "invalid_upstream_response",
            "Bad Gateway",
            "The geolocation data source returned an unusable response.",
        ),
        ProviderRateLimited: _Problem(
            503,
            "provider_rate_limited",
            "Service Unavailable",
            "The geolocation data source is rate limiting requests. Try again later.",
        ),
        ProviderTimeout: _Problem(
            504,
            "provider_timeout",
            "Gateway Timeout",
            "The geolocation data source did not answer in time.",
        ),
    }
)

_INTERNAL_ERROR = _Problem(
    500,
    "internal_error",
    "Internal Server Error",
    "An unexpected error occurred.",
)

# The contract defines no codes for framework errors; these are documented defaults.
_ROUTE_NOT_FOUND = _Problem(
    404, "route_not_found", "Not Found", "The requested resource was not found."
)
_METHOD_NOT_ALLOWED = _Problem(
    405,
    "method_not_allowed",
    "Method Not Allowed",
    "The method is not allowed for this resource.",
)
_INVALID_REQUEST = _Problem(
    422, "invalid_request", "Unprocessable Content", "The request is invalid."
)
_HTTP_ERROR_DETAIL = "The request could not be completed."


def _problem_response(
    problem: _Problem, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    body = ProblemDetails(
        title=problem.title,
        status=problem.status,
        detail=problem.detail,
        code=problem.code,
    )
    return JSONResponse(
        body.model_dump(),
        status_code=problem.status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers={"Cache-Control": "no-store", **(headers or {})},
    )


def _http_exception_problem(exc: HTTPException) -> _Problem:
    if exc.status_code == 404:
        return _ROUTE_NOT_FOUND
    if exc.status_code == 405:
        return _METHOD_NOT_ALLOWED
    # ProblemDetails only accepts 100..599; anything else is a programming error.
    status = exc.status_code if 100 <= exc.status_code <= 599 else 500
    try:
        title = http.HTTPStatus(status).phrase
    except ValueError:
        title = "Error"
    return _Problem(status, "http_error", title, _HTTP_ERROR_DETAIL)


async def _handle_geolocation_error(request: Request, exc: Exception) -> JSONResponse:
    problem = _GEOLOCATION_PROBLEMS.get(type(exc), _INTERNAL_ERROR)
    headers: dict[str, str] = {}
    # `0` is a valid delay, so test for None rather than truthiness.
    if isinstance(exc, ProviderRateLimited) and exc.retry_after is not None:
        headers["Retry-After"] = str(exc.retry_after)
    return _problem_response(problem, headers)


async def _handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    # The default body echoes the offending input, so it is never reused.
    return _problem_response(_INVALID_REQUEST)


async def _handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    problem = _http_exception_problem(exc)
    headers: dict[str, str] = {}
    allow = (exc.headers or {}).get("Allow")
    if problem is _METHOD_NOT_ALLOWED and allow is not None:
        headers["Allow"] = allow
    return _problem_response(problem, headers)


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    # Starlette's ServerErrorMiddleware sends this and then re-raises, so the
    # server still logs the failure. Nothing is logged here (TD-010).
    return _problem_response(_INTERNAL_ERROR)


def register_exception_handlers(app: FastAPI) -> None:
    """Render every error of the app as `application/problem+json`."""
    app.add_exception_handler(GeolocationError, _handle_geolocation_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(HTTPException, _handle_http_exception)
    app.add_exception_handler(Exception, _handle_unexpected)
