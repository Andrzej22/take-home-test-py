import asyncio
import socket
from collections.abc import Iterator
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from openapi_schema_validator import validate
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.errors import register_exception_handlers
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
from app.main import create_app, load_openapi_schema

LEAK = "https://api.example.test/json?key=SECRET-KEY-MARKER"

CATALOG: list[tuple[type[GeolocationError], int, str, str, str]] = [
    (ClientIpUnavailable, 400, "client_ip_unavailable", "Bad Request",
     "The client IP address could not be determined."),
    (GeolocationNotFound, 404, "geolocation_not_found", "Not Found",
     "No geolocation data is available for this IP address."),
    (InvalidIpAddress, 422, "invalid_ip", "Unprocessable Content",
     "The value is not a valid IPv4 or IPv6 address."),
    (NonPublicIpAddress, 422, "non_public_ip", "Unprocessable Content",
     "The IP address is not a globally reachable unicast address."),
    (UpstreamError, 502, "upstream_error", "Bad Gateway",
     "The geolocation data source is unreachable or failed."),
    (InvalidUpstreamResponse, 502, "invalid_upstream_response", "Bad Gateway",
     "The geolocation data source returned an unusable response."),
    (ProviderRateLimited, 503, "provider_rate_limited", "Service Unavailable",
     "The geolocation data source is rate limiting requests. Try again later."),
    (ProviderTimeout, 504, "provider_timeout", "Gateway Timeout",
     "The geolocation data source did not answer in time."),
]  # fmt: skip


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not open network connections or resolve hosts")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


class UnmappedError(GeolocationError):
    pass


class SubclassOfMapped(UpstreamError):
    pass


def raising(exc: BaseException) -> Any:
    async def route() -> None:
        raise exc

    return route


def make_app() -> FastAPI:
    app = create_app()

    async def needs_int(n: int) -> dict[str, int]:
        return {"n": n}

    app.add_api_route("/needs-int", needs_int)
    return app


def client(app: FastAPI, *, raise_app_exceptions: bool = True) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


async def get_raised(
    exc: BaseException, *, raise_app_exceptions: bool = True
) -> httpx.Response:
    app = make_app()
    app.add_api_route("/boom", raising(exc))
    async with client(app, raise_app_exceptions=raise_app_exceptions) as http:
        return await http.get("/boom")


def assert_problem(
    response: httpx.Response, status: int, code: str, title: str | None = None
) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["cache-control"] == "no-store"
    body: dict[str, Any] = response.json()
    assert body["type"] == "about:blank"
    assert body["status"] == status
    assert body["code"] == code
    if title is not None:
        assert body["title"] == title
    validate(body, load_openapi_schema()["components"]["schemas"]["ProblemDetails"])
    return body


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "status", "code", "title", "detail"), CATALOG)
async def test_mapped_error_renders_catalog_entry(
    error: type[GeolocationError], status: int, code: str, title: str, detail: str
) -> None:
    response = await get_raised(error())

    body = assert_problem(response, status, code, title)
    assert body["detail"] == detail
    assert "retry-after" not in response.headers


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "status", "code", "title", "detail"), CATALOG)
async def test_chained_cause_never_leaks(
    error: type[GeolocationError], status: int, code: str, title: str, detail: str
) -> None:
    exc = error()
    exc.__cause__ = RuntimeError(LEAK)

    response = await get_raised(exc)

    assert_problem(response, status, code)
    wire = response.text + str(dict(response.headers))
    assert "SECRET-KEY-MARKER" not in wire
    assert "api.example.test" not in wire


@pytest.mark.asyncio
@pytest.mark.parametrize(("error", "status", "code", "title", "detail"), CATALOG)
async def test_catalog_matches_openapi_response_codes(
    error: type[GeolocationError], status: int, code: str, title: str, detail: str
) -> None:
    components = load_openapi_schema()["components"]["responses"]
    allowed = {
        (
            r["content"]["application/problem+json"]["schema"]["allOf"][1][
                "properties"
            ]["status"]["const"],
            c,
        )
        for r in components.values()
        if "application/problem+json" in r.get("content", {})
        for c in r["content"]["application/problem+json"]["schema"]["allOf"][1][
            "properties"
        ]["code"]["enum"]
    }
    assert (status, code) in allowed


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_after", [0, 1, 120])
async def test_rate_limit_sends_retry_after(retry_after: int) -> None:
    response = await get_raised(ProviderRateLimited(retry_after))

    assert_problem(response, 503, "provider_rate_limited")
    assert response.headers["retry-after"] == str(retry_after)


@pytest.mark.asyncio
async def test_rate_limit_without_retry_after_sends_none() -> None:
    response = await get_raised(ProviderRateLimited())

    assert_problem(response, 503, "provider_rate_limited")
    assert "retry-after" not in response.headers


@pytest.mark.asyncio
async def test_unexpected_exception_is_generic_500() -> None:
    response = await get_raised(
        RuntimeError("secret-token"), raise_app_exceptions=False
    )

    body = assert_problem(response, 500, "internal_error", "Internal Server Error")
    assert body["detail"] == "An unexpected error occurred."
    assert "secret-token" not in response.text
    assert "RuntimeError" not in response.text
    assert "Traceback" not in response.text
    assert "retry-after" not in response.headers


@pytest.mark.asyncio
async def test_unexpected_exception_is_reraised_for_the_server_to_log() -> None:
    with pytest.raises(RuntimeError, match="secret-token"):
        await get_raised(RuntimeError("secret-token"))


@pytest.mark.asyncio
async def test_unmapped_geolocation_error_is_internal_error() -> None:
    response = await get_raised(UnmappedError(), raise_app_exceptions=False)

    assert_problem(response, 500, "internal_error")


@pytest.mark.asyncio
async def test_subclass_of_mapped_type_is_not_treated_as_mapped() -> None:
    response = await get_raised(SubclassOfMapped(), raise_app_exceptions=False)

    assert_problem(response, 500, "internal_error")


@pytest.mark.asyncio
async def test_cancellation_is_not_converted() -> None:
    with pytest.raises(asyncio.CancelledError):
        await get_raised(asyncio.CancelledError())


def test_exactly_four_handlers_are_registered() -> None:
    app = FastAPI()
    before = dict(app.exception_handlers)

    register_exception_handlers(app)

    added = {
        key
        for key, handler in app.exception_handlers.items()
        if before.get(key) is not handler
    }
    assert added == {
        GeolocationError,
        RequestValidationError,
        StarletteHTTPException,
        Exception,
    }
    assert BaseException not in app.exception_handlers
    assert make_app().debug is False
    for key in added:
        assert key in make_app().exception_handlers


@pytest.mark.asyncio
async def test_unknown_route_is_route_not_found() -> None:
    async with client(make_app()) as http:
        response = await http.get("/no/such/route")

    assert_problem(response, 404, "route_not_found", "Not Found")


@pytest.mark.asyncio
async def test_unsupported_method_is_405_with_allow() -> None:
    async with client(make_app()) as http:
        response = await http.post("/needs-int")

    assert_problem(response, 405, "method_not_allowed", "Method Not Allowed")
    assert response.headers["allow"] == "GET"


@pytest.mark.asyncio
async def test_http_exception_keeps_status_but_not_detail_or_headers() -> None:
    response = await get_raised(
        HTTPException(status_code=409, detail="secret", headers={"X-Leak": "1"})
    )

    body = assert_problem(response, 409, "http_error", "Conflict")
    assert body["detail"] == "The request could not be completed."
    assert "secret" not in response.text
    assert "x-leak" not in response.headers


@pytest.mark.asyncio
async def test_non_405_exception_does_not_forward_allow() -> None:
    response = await get_raised(
        HTTPException(status_code=400, headers={"Allow": "GET"})
    )

    assert_problem(response, 400, "http_error")
    assert "allow" not in response.headers


@pytest.mark.asyncio
async def test_http_exception_with_unknown_status_phrase() -> None:
    response = await get_raised(HTTPException(status_code=599, detail="x"))

    assert_problem(response, 599, "http_error", "Error")


@pytest.mark.asyncio
async def test_http_exception_with_out_of_range_status_still_valid_problem() -> None:
    response = await get_raised(HTTPException(status_code=999, detail="x"))

    assert_problem(response, 500, "http_error", "Internal Server Error")


@pytest.mark.asyncio
async def test_validation_error_does_not_echo_input() -> None:
    async with client(make_app()) as http:
        response = await http.get("/needs-int", params={"n": "8.8.8.8"})

    body = assert_problem(response, 422, "invalid_request", "Unprocessable Content")
    assert body["detail"] == "The request is invalid."
    assert "8.8.8.8" not in response.text


@pytest.mark.asyncio
async def test_openapi_json_is_still_the_contract() -> None:
    app = make_app()
    async with client(app) as http:
        response = await http.get("/openapi.json")

    assert response.json() == load_openapi_schema()


def test_description_lists_framework_codes() -> None:
    description = load_openapi_schema()["info"]["description"]
    for code in (
        "route_not_found",
        "method_not_allowed",
        "invalid_request",
        "http_error",
    ):
        assert code in description


PROBLEM_EXAMPLES = {
    name: example["value"]
    for name, example in load_openapi_schema()["components"]["examples"].items()
    if "code" in example["value"]
}


async def runtime_problem(code: str) -> httpx.Response:
    """Trigger `code` the way the service does in production, via the real handlers."""
    by_code = {entry[2]: entry[0] for entry in CATALOG}
    if code in by_code:
        return await get_raised(by_code[code]())
    if code == "internal_error":
        return await get_raised(RuntimeError("x"), raise_app_exceptions=False)
    async with client(make_app()) as http:
        if code == "route_not_found":
            return await http.get("/no/such/route")
        assert code == "method_not_allowed", f"no runtime trigger for {code}"
        return await http.post("/needs-int")


@pytest.mark.asyncio
@pytest.mark.parametrize("example", PROBLEM_EXAMPLES.values(), ids=PROBLEM_EXAMPLES)
async def test_problem_examples_equal_runtime_responses(
    example: dict[str, Any],
) -> None:
    assert example["title"] == HTTPStatus(example["status"]).phrase

    response = await runtime_problem(example["code"])

    assert response.status_code == example["status"]
    assert response.json() == example
