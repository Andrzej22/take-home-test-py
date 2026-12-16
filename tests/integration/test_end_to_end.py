"""HTTP -> router -> real service -> real provider -> lifespan client -> transport.

Only the outbound transport is mocked (see `conftest.py`), so each scenario
also proves what the provider was, or was not, asked.
"""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager
from http import HTTPStatus
from typing import Any, ClassVar, Protocol

import httpx
import pytest
from fastapi import FastAPI
from openapi_contract import ContractValidator, missing_pairs

from app.config import Settings

PREFIX = "/api/v1/geolocation"
PUBLIC_PEER = "8.8.4.4"
LEAK = "https://ipwho.is/8.8.8.8?key=SECRET-MARKER"
ENDPOINTS = ["by_ip", "me"]

Responder = Callable[[httpx.Request], httpx.Response]


class UpstreamLike(Protocol):
    requests: list[httpx.Request]
    clients: list[httpx.AsyncClient]
    respond: Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


class ClientOpener(Protocol):
    def __call__(
        self, app: FastAPI, *, peer: str | None = ...
    ) -> AbstractAsyncContextManager[httpx.AsyncClient]: ...


class Fetch(Protocol):
    async def __call__(
        self, endpoint: str, ip: str | None, *, settings: Settings | None = ...
    ) -> httpx.Response: ...


@pytest.fixture
def fetch(
    app_factory: Callable[[Settings | None], FastAPI], open_client: ClientOpener
) -> Fetch:
    """Call one endpoint; for `/me` the peer is the address itself."""

    async def call(
        endpoint: str, ip: str | None, *, settings: Settings | None = None
    ) -> httpx.Response:
        app = app_factory(settings)
        if endpoint == "me":
            async with open_client(app, peer=ip) as http:
                return await http.get(f"{PREFIX}/me")
        async with open_client(app) as http:
            return await http.get(f"{PREFIX}/{ip}")

    return call


# --- provider payloads and upstream behaviours ---------------------------------


def payload(requested: str, /, **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "ip": requested,
        "success": True,
        "type": "IPv4",
        "country": "United States",
        "country_code": "US",
        "region": "California",
        "city": "San Jose",
        "latitude": 37.3393939,
        "longitude": -121.8949553,
        "connection": {"asn": 15169, "org": "Org LLC", "isp": "Google LLC"},
        "timezone": {"id": "America/Los_Angeles", "offset": -28800},
    }
    data.update(overrides)
    return data


def complete(ip: str, **changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "ip": ip,
        "country": "United States",
        "country_code": "US",
        "region": "California",
        "city": "San Jose",
        "latitude": 37.3393939,
        "longitude": -121.8949553,
        "timezone": "America/Los_Angeles",
        "isp": "Google LLC",
    }
    document.update(changes)
    return document


def requested_ip(request: httpx.Request) -> str:
    return request.url.path.removeprefix("/")


def answer(**overrides: Any) -> Responder:
    """200 with the complete payload for the requested address, then overrides."""

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload(requested_ip(request), **overrides))

    return respond


def reply(status: int, **options: Any) -> Responder:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, **options)

    return respond


def raises(exception: type[Exception]) -> Responder:
    def respond(request: httpx.Request) -> httpx.Response:
        raise exception(LEAK)

    return respond


async def never_answers(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(3600)
    raise AssertionError("the overall deadline must cancel the wait")


# --- evidence -----------------------------------------------------------------


# RFC 9110 renamed 422 to "Unprocessable Content"; CPython 3.15 follows it, the
# contract (and the service) keep the original phrase.
RENAMED_PHRASES = {422: ("Unprocessable Entity",)}


class Contract:
    """The session's contract validator, reachable from the plain assert helpers."""

    validator: ClassVar[ContractValidator]


@pytest.fixture(autouse=True)
def bind_contract(contract: ContractValidator) -> Iterator[None]:
    Contract.validator = contract
    yield


KEYS = {
    "ip",
    "country",
    "country_code",
    "region",
    "city",
    "latitude",
    "longitude",
    "timezone",
    "isp",
}


def assert_one_lookup(upstream: UpstreamLike, ip: str) -> None:
    (request,) = upstream.requests
    assert request.method == "GET"
    assert str(request.url) == f"https://ipwho.is/{ip}"
    assert request.url.query == b""
    assert request.content == b""


def assert_success(
    response: httpx.Response, upstream: UpstreamLike, expected: dict[str, Any]
) -> None:
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers.get_list("cache-control") == ["no-store"]
    body: dict[str, Any] = response.json()
    assert set(body) == KEYS
    Contract.validator.validate(response)
    assert body == expected
    assert_one_lookup(upstream, expected["ip"])


def assert_problem(
    response: httpx.Response,
    status: int,
    code: str,
    retry_after: str | None = None,
    allow: str | None = None,
) -> None:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers.get_list("cache-control") == ["no-store"]
    body: dict[str, Any] = response.json()
    assert body["code"] == code
    assert body["status"] == response.status_code
    assert body["title"] in {
        HTTPStatus(status).phrase,
        *RENAMED_PHRASES.get(status, ()),
    }
    Contract.validator.validate(response)
    assert response.headers.get("retry-after") == retry_after
    assert response.headers.get("allow") == allow
    visible = (response.text + str(dict(response.headers))).lower()
    for forbidden in ("secret-marker", "ipwho.is", "traceback", "runtimeerror"):
        assert forbidden not in visible


# --- success ------------------------------------------------------------------

NORMALIZATION = [
    ("8.8.8.8", "8.8.8.8"),
    ("2001:4860:4860::8888", "2001:4860:4860::8888"),
    ("2001:4860:4860:0000:0000:0000:0000:8888", "2001:4860:4860::8888"),
    ("2A00:1450:4001:0:0:0:0:1", "2a00:1450:4001::1"),
    ("::ffff:8.8.8.8", "8.8.8.8"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize(("raw", "normalized"), NORMALIZATION)
async def test_complete_result_uses_the_normalized_address(
    upstream: UpstreamLike, fetch: Fetch, endpoint: str, raw: str, normalized: str
) -> None:
    response = await fetch(endpoint, raw)

    assert_success(response, upstream, complete(normalized))


PARTIAL = [
    ("country-only", {"country_code": None}, {"country_code": None}),
    (
        "country-code-only",
        {"country": None, "country_code": "us"},
        {"country": None},
    ),
    (
        "null-coordinates",
        {"latitude": None, "longitude": None},
        {"latitude": None, "longitude": None},
    ),
    # An incomplete pair is dropped, never half-reported.
    ("latitude-only", {"longitude": None}, {"latitude": None, "longitude": None}),
    ("longitude-only", {"latitude": None}, {"latitude": None, "longitude": None}),
    (
        "null-text",
        {"region": None, "city": "  ", "timezone": None, "connection": None},
        {"region": None, "city": None, "timezone": None, "isp": None},
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize(
    ("upstream_fields", "changes"),
    [pytest.param(fields, changes, id=name) for name, fields, changes in PARTIAL],
)
async def test_partial_result_keeps_unknown_fields_null(
    upstream: UpstreamLike,
    fetch: Fetch,
    endpoint: str,
    upstream_fields: dict[str, Any],
    changes: dict[str, Any],
) -> None:
    upstream.respond = answer(**upstream_fields)

    response = await fetch(endpoint, "8.8.8.8")

    assert_success(response, upstream, complete("8.8.8.8", **changes))


@pytest.mark.asyncio
async def test_me_looks_up_the_peer_not_a_forwarded_address(
    upstream: UpstreamLike, app: FastAPI, open_client: ClientOpener
) -> None:
    spoofed = {"X-Forwarded-For": "1.1.1.1", "Forwarded": "for=9.9.9.9"}

    async with open_client(app, peer=PUBLIC_PEER) as http:
        response = await http.get(f"{PREFIX}/me", headers=spoofed)

    assert_success(response, upstream, complete(PUBLIC_PEER))


# --- rejected before any outbound request ---------------------------------------

INVALID = [
    "not-an-ip",
    "example.com",
    "256.1.1.1",
    "2001:4860:4860::8888%25eth0",
    "8.8.8.0/24",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", INVALID)
async def test_invalid_values_never_reach_the_provider(
    upstream: UpstreamLike, fetch: Fetch, value: str
) -> None:
    response = await fetch("by_ip", value)

    assert_problem(response, 422, "invalid_ip")
    assert upstream.requests == []


NON_PUBLIC = [
    "10.0.0.1",
    "192.168.1.1",
    "127.0.0.1",
    "169.254.1.1",
    "224.0.0.1",
    "0.0.0.0",
    "192.0.2.1",
    "::1",
    "fe80::1",
    "ff02::1",
    "::",
    "2001:db8::1",
    "::ffff:10.0.0.1",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("value", NON_PUBLIC)
async def test_non_public_addresses_never_reach_the_provider(
    upstream: UpstreamLike, fetch: Fetch, endpoint: str, value: str
) -> None:
    response = await fetch(endpoint, value)

    assert_problem(response, 422, "non_public_ip")
    assert upstream.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("peer", [None, "not-an-ip", "example.com"])
async def test_me_without_a_usable_peer_never_reaches_the_provider(
    upstream: UpstreamLike, fetch: Fetch, peer: str | None
) -> None:
    response = await fetch("me", peer)

    assert_problem(response, 400, "client_ip_unavailable")
    assert upstream.requests == []


# --- provider failures: one request, documented problem -------------------------


def case(label: str, respond: Responder, status: int, code: str) -> Any:
    return pytest.param(respond, status, code, id=label)


FAILURES = [
    case(
        "no-country",
        answer(country=None, country_code=None),
        404,
        "geolocation_not_found",
    ),
    *(
        case(f"http-{status}", reply(status), 502, "upstream_error")
        for status in (500, 502, 503, 404, 403)
    ),
    case(
        "success-false",
        answer(success=False, message="SECRET-MARKER"),
        502,
        "upstream_error",
    ),
    case("http-204", reply(204), 502, "invalid_upstream_response"),
    case("connect-error", raises(httpx.ConnectError), 502, "upstream_error"),
    case("read-error", raises(httpx.ReadError), 502, "upstream_error"),
    case(
        "remote-protocol-error",
        raises(httpx.RemoteProtocolError),
        502,
        "upstream_error",
    ),
    case(
        "not-json",
        reply(200, content=b"<html>SECRET-MARKER</html>"),
        502,
        "invalid_upstream_response",
    ),
    case(
        "json-not-an-object",
        reply(200, json=["SECRET-MARKER"]),
        502,
        "invalid_upstream_response",
    ),
    case(
        "wrong-types",
        answer(latitude="37.3", longitude="-121.8"),
        502,
        "invalid_upstream_response",
    ),
    case(
        "requested-ip-mismatch",
        answer(ip="1.1.1.1"),
        502,
        "invalid_upstream_response",
    ),
    case(
        "invalid-gzip",
        reply(200, content=b"not gzip", headers={"Content-Encoding": "gzip"}),
        502,
        "invalid_upstream_response",
    ),
    case("connect-timeout", raises(httpx.ConnectTimeout), 504, "provider_timeout"),
    case("read-timeout", raises(httpx.ReadTimeout), 504, "provider_timeout"),
    case("pool-timeout", raises(httpx.PoolTimeout), 504, "provider_timeout"),
    case("unexpected-exception", raises(RuntimeError), 500, "internal_error"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize(("respond", "status", "code"), FAILURES)
async def test_provider_failures_map_to_the_documented_problem(
    upstream: UpstreamLike,
    fetch: Fetch,
    endpoint: str,
    respond: Responder,
    status: int,
    code: str,
) -> None:
    upstream.respond = respond

    response = await fetch(endpoint, "8.8.8.8")

    assert_problem(response, status, code)
    assert_one_lookup(upstream, "8.8.8.8")


RATE_LIMITS = [("30", "30"), ("0", "0"), (None, None)] + [
    (value, None) for value in ("abc", "-5", "1.5", "")
]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize(("sent", "expected"), RATE_LIMITS)
async def test_rate_limit_forwards_only_a_valid_retry_after(
    upstream: UpstreamLike,
    fetch: Fetch,
    endpoint: str,
    sent: str | None,
    expected: str | None,
) -> None:
    headers = {} if sent is None else {"Retry-After": sent}
    upstream.respond = reply(429, headers=headers)

    response = await fetch(endpoint, "8.8.8.8")

    assert_problem(response, 503, "provider_rate_limited", retry_after=expected)
    assert_one_lookup(upstream, "8.8.8.8")


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ENDPOINTS)
async def test_overall_deadline_is_a_provider_timeout(
    upstream: UpstreamLike, fetch: Fetch, endpoint: str
) -> None:
    upstream.respond = never_answers

    response = await fetch(
        endpoint, "8.8.8.8", settings=Settings(geo_provider_timeout_seconds=0.05)
    )

    assert_problem(response, 504, "provider_timeout")
    assert_one_lookup(upstream, "8.8.8.8")


# --- framework errors: documented, and never reach the provider ---------------

NOT_ALLOWED = ["POST", "PUT", "PATCH", "DELETE"]
UNMATCHED = ["/nowhere", PREFIX]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [f"{PREFIX}/me", f"{PREFIX}/8.8.8.8"])
@pytest.mark.parametrize("method", NOT_ALLOWED)
async def test_unsupported_methods_are_a_documented_405(
    upstream: UpstreamLike,
    app: FastAPI,
    open_client: ClientOpener,
    method: str,
    path: str,
) -> None:
    async with open_client(app) as http:
        response = await http.request(method, path)

    assert_problem(response, 405, "method_not_allowed", allow="GET")
    assert upstream.requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", UNMATCHED)
async def test_unmatched_paths_are_a_documented_404(
    upstream: UpstreamLike, app: FastAPI, open_client: ClientOpener, path: str
) -> None:
    async with open_client(app) as http:
        response = await http.get(path)

    assert_problem(response, 404, "route_not_found")
    assert upstream.requests == []


# --- lifecycle ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_one_shared_client_is_open_during_the_lifespan_only(
    upstream: UpstreamLike, app: FastAPI, open_client: ClientOpener
) -> None:
    assert not hasattr(app.state, "geolocation_service")
    assert upstream.clients == []

    async with open_client(app) as http:
        assert hasattr(app.state, "geolocation_service")
        (client,) = upstream.clients
        assert not client.is_closed
        for path in ("8.8.8.8", "2001:4860:4860::8888", "me"):
            assert (await http.get(f"{PREFIX}/{path}")).status_code == 200
        assert upstream.clients == [client]
        assert not client.is_closed

    assert client.is_closed
    assert len(upstream.requests) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(("respond", "status", "code"), FAILURES)
async def test_the_shared_client_is_closed_after_failed_requests(
    upstream: UpstreamLike,
    app: FastAPI,
    open_client: ClientOpener,
    respond: Responder,
    status: int,
    code: str,
) -> None:
    upstream.respond = respond

    async with open_client(app) as http:
        (client,) = upstream.clients
        for _ in range(2):
            assert_problem(await http.get(f"{PREFIX}/8.8.8.8"), status, code)
        assert upstream.clients == [client]
        assert not client.is_closed

    assert client.is_closed
    assert len(upstream.requests) == 2


# --- completeness of the documented matrix --------------------------------------


def whole_module_selected(request: pytest.FixtureRequest) -> bool:
    """False when `-k`, `-m`, `--deselect` or a node id left scenarios out."""
    option = request.config.option
    if (
        option.keyword
        or option.markexpr
        or option.deselect
        or any("::" in arg for arg in request.config.args)
    ):
        return False
    selected = {
        item.originalname
        for item in request.session.items
        if isinstance(item, pytest.Function) and item.module is request.module
    }
    defined = {name for name in vars(request.module) if name.startswith("test_")}
    return defined <= selected


def test_every_documented_response_was_validated_end_to_end(
    request: pytest.FixtureRequest, contract: ContractValidator
) -> None:
    # Last in the module: it reads what the scenarios above recorded.
    if not whole_module_selected(request):
        pytest.skip("completeness needs every scenario of this module to have run")

    assert missing_pairs(contract.documented(), contract.recorded) == frozenset()
