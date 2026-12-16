import ast
import asyncio
import contextlib
import gzip
import inspect
import json
import logging
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Any

import httpx
import pytest

import app.providers.ipwhois.provider as provider_module
from app.geolocation.errors import (
    GeolocationError,
    GeolocationNotFound,
    InvalidUpstreamResponse,
    ProviderRateLimited,
    ProviderTimeout,
    UpstreamError,
)
from app.geolocation.models import Geolocation
from app.geolocation.ports import GeolocationProvider
from app.providers.ipwhois.provider import IpWhoisProvider, parse_retry_after

V4 = IPv4Address("8.8.8.8")
V6 = IPv6Address("2001:4860:4860::8888")
SECRET = "sk_live_SECRET-MARKER"
NOW = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)

Handler = Callable[[httpx.Request], Awaitable[httpx.Response]]


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    yield


def payload(ip: str = "8.8.8.8", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "ip": ip,
        "success": True,
        "type": "IPv4",
        "continent": "North America",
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


def ok(data: Any = None) -> httpx.Response:
    return httpx.Response(200, json=payload() if data is None else data)


class Recorder:
    """Builds a client over a MockTransport and records every request."""

    def __init__(self, handler: Handler, **client_options: Any) -> None:
        self.requests: list[httpx.Request] = []

        async def record(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return await handler(request)

        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(record), **client_options
        )


def responding(response: httpx.Response) -> Handler:
    async def handler(request: httpx.Request) -> httpx.Response:
        return response

    return handler


def raising(make: Callable[[httpx.Request], Exception]) -> Handler:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise make(request)

    return handler


async def lookup_error(
    handler: Handler, ip: IPv4Address | IPv6Address = V4
) -> tuple[GeolocationError, Recorder]:
    recorder = Recorder(handler)
    with pytest.raises(GeolocationError) as info:
        await IpWhoisProvider(recorder.client).lookup(ip)
    return info.value, recorder


# AC-1


def test_provider_satisfies_the_port() -> None:
    # The assignment is the conformance check under `mypy --strict`.
    provider: GeolocationProvider = IpWhoisProvider(httpx.AsyncClient())

    assert inspect.iscoroutinefunction(provider.lookup)


# AC-2, AC-3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("ip", "url"),
    [
        (V4, "https://ipwho.is/8.8.8.8"),
        (V6, "https://ipwho.is/2001:4860:4860::8888"),
        (
            IPv6Address("2001:4860:4860:0:0:0:0:8888"),
            "https://ipwho.is/2001:4860:4860::8888",
        ),
        (
            IPv6Address("2001:4860:4860::8888".upper()),
            "https://ipwho.is/2001:4860:4860::8888",
        ),
    ],
)
async def test_one_get_request_to_the_normalized_address(
    ip: IPv4Address | IPv6Address, url: str
) -> None:
    recorder = Recorder(responding(ok(payload(str(ip)))))

    result = await IpWhoisProvider(recorder.client).lookup(ip)

    assert isinstance(result, Geolocation)
    assert result.ip == ip
    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.method == "GET"
    assert str(request.url) == url
    assert request.url.scheme == "https"
    assert request.url.host == "ipwho.is"
    assert request.url.query == b""
    assert request.url.fragment == ""
    assert "authorization" not in request.headers
    assert set(request.headers) <= {
        "host",
        "accept",
        "accept-encoding",
        "connection",
        "user-agent",
    }


@pytest.mark.asyncio
async def test_successful_body_is_mapped() -> None:
    recorder = Recorder(responding(ok()))

    result = await IpWhoisProvider(recorder.client).lookup(V4)

    assert result == Geolocation(
        ip=V4,
        country="United States",
        country_code="US",
        region="California",
        city="San Jose",
        latitude=37.3393939,
        longitude=-121.8949553,
        timezone="America/Los_Angeles",
        isp="Google LLC",
    )


@pytest.mark.asyncio
async def test_ipv6_body_is_mapped() -> None:
    recorder = Recorder(responding(ok(payload("2001:4860:4860::8888"))))

    result = await IpWhoisProvider(recorder.client).lookup(V6)

    assert result.ip == V6


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            httpx.Response(
                200, json={"success": False, "message": SECRET, "ip": "8.8.8.8"}
            ),
            UpstreamError,
        ),
        (httpx.Response(200, content=b"<html>not json"), InvalidUpstreamResponse),
        (ok(payload("1.1.1.1")), InvalidUpstreamResponse),
        (
            ok(payload(country=None, country_code=None)),
            GeolocationNotFound,
        ),
    ],
)
async def test_200_delegates_to_the_mapping(
    response: httpx.Response, expected: type[GeolocationError]
) -> None:
    error, _ = await lookup_error(responding(response))

    assert type(error) is expected
    assert SECRET not in f"{error!s}{error!r}"


# AC-4


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (httpx.ConnectTimeout, ProviderTimeout),
        (httpx.ReadTimeout, ProviderTimeout),
        (httpx.WriteTimeout, ProviderTimeout),
        (httpx.PoolTimeout, ProviderTimeout),
        (httpx.ConnectError, UpstreamError),
        (httpx.ReadError, UpstreamError),
        (httpx.RemoteProtocolError, UpstreamError),
        (httpx.TooManyRedirects, UpstreamError),
    ],
)
async def test_transport_failures(
    make: Callable[..., httpx.HTTPError], expected: type[GeolocationError]
) -> None:
    original: list[httpx.HTTPError] = []

    def build(request: httpx.Request) -> Exception:
        original.append(make(f"boom {request.url} {SECRET}", request=request))
        return original[0]

    error, recorder = await lookup_error(raising(build))

    assert type(error) is expected
    assert error.__cause__ is original[0]
    assert len(recorder.requests) == 1
    text = f"{error!s}{error!r}"
    assert SECRET not in text
    assert "8.8.8.8" not in text


# AC-5


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (429, ProviderRateLimited),
        *[
            (status, UpstreamError)
            for status in (500, 502, 503, 504, 400, 401, 403, 404, 301, 302, 304)
        ],
        (201, InvalidUpstreamResponse),
        (204, InvalidUpstreamResponse),
        (206, InvalidUpstreamResponse),
    ],
)
async def test_status_handling(status: int, expected: type[GeolocationError]) -> None:
    response = httpx.Response(status, json=payload())

    error, recorder = await lookup_error(responding(response))

    assert type(error) is expected
    assert error.__cause__ is None
    assert len(recorder.requests) == 1


# AC-6


@pytest.mark.asyncio
async def test_invalid_gzip_is_an_invalid_response() -> None:
    # A stream defers decoding to the client, as with a real network body.
    response = httpx.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=httpx.ByteStream(b"not gzip at all"),
    )

    error, _ = await lookup_error(responding(response))

    assert type(error) is InvalidUpstreamResponse
    assert isinstance(error.__cause__, httpx.DecodingError)


@pytest.mark.asyncio
async def test_valid_gzip_body_succeeds() -> None:
    response = httpx.Response(
        200,
        headers={"Content-Encoding": "gzip"},
        stream=httpx.ByteStream(gzip.compress(json.dumps(payload()).encode())),
    )
    recorder = Recorder(responding(response))

    result = await IpWhoisProvider(recorder.client).lookup(V4)

    assert result.country_code == "US"


# AC-7


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("header", "check"),
    [
        ("30", lambda value: value == 30),
        ("0", lambda value: value == 0),
        (None, lambda value: value is None),
        ("abc", lambda value: value is None),
        (
            "Fri, 01 Jan 2100 00:00:00 GMT",
            lambda value: value is not None and value > 0,
        ),
        ("Fri, 01 Jan 2016 00:00:00 GMT", lambda value: value == 0),
    ],
)
async def test_retry_after_through_the_provider(
    header: str | None, check: Callable[[int | None], bool]
) -> None:
    headers = {} if header is None else {"Retry-After": header}
    response = httpx.Response(429, headers=headers, json={"message": SECRET})

    error, _ = await lookup_error(responding(response))

    assert type(error) is ProviderRateLimited
    assert isinstance(error, ProviderRateLimited)
    assert check(error.retry_after)
    assert SECRET not in f"{error!s}{error!r}"


# AC-8


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0", 0), ("120", 120), (" 7 ", 7), ("007", 7)],
)
def test_delta_seconds(value: str, expected: int) -> None:
    assert parse_retry_after(value, NOW) == expected


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "-1",
        "+5",
        "1.5",
        "1e3",
        "1_0",
        "5 6",
        "٣",
        "soon",
        "9" * 5000,
        "30, 60",
        "Wed, 31 Feb 2016 00:00:00 GMT",
        "Wed, 16 Dec 2026 12:00:30 +0200",
        "Wed, 16 Dec 2026 12:00:30 UTC",
        "Wed, 16 Dec 2026 12:00:30",
        "Wed, 16 Dec 2026 25:00:30 GMT",
        "Wed 16 Dec 2026 12:00:30 GMT",
        "Wed, 16 Dec 2026 12:00:30 GMT, Wed, 16 Dec 2026 12:00:30 GMT",
    ],
)
def test_invalid_retry_after_is_none(value: str | None) -> None:
    assert parse_retry_after(value, NOW) is None


@pytest.mark.parametrize(
    ("future", "past"),
    [
        ("Wed, 16 Dec 2026 12:00:30 GMT", "Wed, 16 Dec 2026 11:59:30 GMT"),
        ("Wednesday, 16-Dec-26 12:00:30 GMT", "Wednesday, 16-Dec-26 11:59:30 GMT"),
        ("Wed Dec 16 12:00:30 2026", "Wed Dec 16 11:59:30 2026"),
    ],
    ids=["imf-fixdate", "rfc850", "asctime"],
)
def test_http_dates(future: str, past: str) -> None:
    assert parse_retry_after(future, NOW) == 30
    assert parse_retry_after(past, NOW) == 0


def test_asctime_with_single_digit_day() -> None:
    assert (
        parse_retry_after(
            "Wed Dec  2 12:00:30 2026", datetime(2026, 12, 2, 12, tzinfo=UTC)
        )
        == 30
    )


def test_http_date_is_rounded_up() -> None:
    now = datetime(2026, 12, 16, 11, 59, 59, 500000, tzinfo=UTC)

    assert parse_retry_after("Wed, 16 Dec 2026 12:00:00 GMT", now) == 1


def test_rfc850_two_digit_year_far_ahead_is_the_past() -> None:
    assert parse_retry_after("Sunday, 06-Nov-94 08:49:37 GMT", NOW) == 0


# AC-9


@pytest.mark.asyncio
async def test_redirect_is_not_followed_even_if_the_client_follows() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/"})

    recorder = Recorder(handler, follow_redirects=True)

    with pytest.raises(UpstreamError):
        await IpWhoisProvider(recorder.client).lookup(V4)

    assert len(recorder.requests) == 1


@pytest.mark.asyncio
async def test_failures_are_not_retried() -> None:
    error, recorder = await lookup_error(responding(httpx.Response(503)))

    assert type(error) is UpstreamError
    assert len(recorder.requests) == 1


# AC-10


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [None, 2.5])
async def test_timeout_is_explicit_on_every_request(timeout: float | None) -> None:
    # The client's own, longer timeout must not win.
    recorder = Recorder(responding(ok()), timeout=60.0)
    provider = (
        IpWhoisProvider(recorder.client)
        if timeout is None
        else IpWhoisProvider(recorder.client, timeout_seconds=timeout)
    )
    expected = 5.0 if timeout is None else timeout

    await provider.lookup(V4)

    assert recorder.requests[0].extensions["timeout"] == {
        "connect": expected,
        "read": expected,
        "write": expected,
        "pool": expected,
    }


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_invalid_timeout_is_rejected(timeout: float) -> None:
    with pytest.raises(ValueError, match="timeout_seconds"):
        IpWhoisProvider(httpx.AsyncClient(), timeout_seconds=timeout)


# AC-11


@pytest.mark.asyncio
async def test_injected_client_is_left_open_and_usable() -> None:
    recorder = Recorder(responding(ok()))
    provider = IpWhoisProvider(recorder.client)

    for _ in range(3):
        await provider.lookup(V4)

    assert recorder.client.is_closed is False
    assert (await recorder.client.get("https://example.test/")).status_code == 200


def _provider_tree() -> ast.Module:
    return ast.parse(Path(provider_module.__file__).read_text(encoding="utf-8"))


def test_module_does_not_create_or_close_clients() -> None:
    for node in ast.walk(_provider_tree()):
        if isinstance(node, ast.Call):
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            assert name not in {"AsyncClient", "Client", "aclose", "close"}
            assert all(keyword.arg != "verify" for keyword in node.keywords)
        if isinstance(node, ast.AsyncWith):
            # The request deadline is the only async context manager allowed;
            # the client itself must never be entered (that would close it).
            assert [ast.unparse(item.context_expr) for item in node.items] == [
                "asyncio.timeout(self._timeout_seconds)"
            ]


# AC-12


@pytest.mark.asyncio
async def test_errors_contain_no_provider_text_and_nothing_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.NOTSET)
    leaky = {"message": SECRET, "country": "Narnia", "ip": "8.8.8.8"}
    responses = [
        httpx.Response(200, json={**leaky, "success": False}),
        httpx.Response(200, content=SECRET.encode()),
        httpx.Response(429, headers={"X-Api-Key": SECRET}, json=leaky),
        httpx.Response(500, headers={"X-Api-Key": SECRET}, json=leaky),
        httpx.Response(204, headers={"X-Api-Key": SECRET}),
    ]

    for response in responses:
        error, _ = await lookup_error(responding(response))
        text = f"{error!s}{error!r}"
        for forbidden in (SECRET, "Narnia", "8.8.8.8", "ipwho.is"):
            assert forbidden not in text

    recorder = Recorder(responding(ok()))
    await IpWhoisProvider(recorder.client).lookup(V4)

    # httpx logs request URLs itself; silencing that is the delivery layer's job.
    own = [r for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))]
    assert own == []


# AC-13


def test_module_imports_no_web_framework_or_settings() -> None:
    banned = {"fastapi", "starlette", "pydantic_settings", "app.main"}
    names: set[str] = set()
    for node in ast.walk(_provider_tree()):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)

    assert not {
        name for name in names for b in banned if name == b or name.startswith(f"{b}.")
    }


# THTP-9: overall deadline, cancellation and resource guarantees

DEADLINE = 0.05
GENEROUS = 2.0


class Blocked:
    """A handler that never answers and records how it was stopped."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("unreachable")


async def assert_client_usable(client: httpx.AsyncClient) -> None:
    assert client.is_closed is False
    assert (await client.get("https://example.test/")).status_code == 200


@pytest.mark.asyncio
async def test_deadline_expiry_is_a_timeout_and_cancels_the_request() -> None:
    blocked = Blocked()
    recorder = Recorder(blocked)
    provider = IpWhoisProvider(recorder.client, timeout_seconds=DEADLINE)

    started = time.monotonic()
    with pytest.raises(ProviderTimeout) as info:
        await provider.lookup(V4)

    assert time.monotonic() - started < GENEROUS
    assert type(info.value.__cause__) is TimeoutError
    assert len(recorder.requests) == 1
    assert blocked.cancelled


@pytest.mark.asyncio
async def test_deadline_does_not_fire_on_a_healthy_lookup() -> None:
    recorder = Recorder(responding(ok()))

    result = await IpWhoisProvider(recorder.client, timeout_seconds=DEADLINE).lookup(V4)

    assert result.country_code == "US"


@pytest.mark.asyncio
async def test_deadline_covers_a_body_that_never_finishes() -> None:
    class Stalled(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield b"{"
            await asyncio.Event().wait()

    response = httpx.Response(200, stream=Stalled())

    error, recorder = await lookup_error_with(responding(response), DEADLINE)

    assert type(error) is ProviderTimeout
    assert len(recorder.requests) == 1


async def lookup_error_with(
    handler: Handler, timeout_seconds: float
) -> tuple[GeolocationError, Recorder]:
    recorder = Recorder(handler)
    provider = IpWhoisProvider(recorder.client, timeout_seconds=timeout_seconds)
    with pytest.raises(GeolocationError) as info:
        await provider.lookup(V4)
    return info.value, recorder


@pytest.mark.asyncio
async def test_httpx_timeout_before_the_deadline_keeps_its_own_cause() -> None:
    original: list[Exception] = []

    def build(request: httpx.Request) -> Exception:
        original.append(httpx.ReadTimeout("slow", request=request))
        return original[0]

    error, _ = await lookup_error_with(raising(build), 30.0)

    assert type(error) is ProviderTimeout
    assert error.__cause__ is original[0]


@pytest.mark.asyncio
async def test_external_cancellation_propagates_unchanged() -> None:
    blocked = Blocked()
    recorder = Recorder(blocked)
    provider = IpWhoisProvider(recorder.client, timeout_seconds=30.0)

    task = asyncio.create_task(provider.lookup(V4))
    await asyncio.wait_for(blocked.started.wait(), GENEROUS)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    assert blocked.cancelled
    assert len(recorder.requests) == 1


@pytest.mark.asyncio
async def test_cancellation_after_a_prior_lookup_on_the_same_provider() -> None:
    gate = Blocked()
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        # Only the second call blocks; the follow-up request must succeed.
        if calls == 2:
            return await gate(request)
        return ok()

    recorder = Recorder(handler)
    provider = IpWhoisProvider(recorder.client, timeout_seconds=30.0)
    await provider.lookup(V4)

    task = asyncio.create_task(provider.lookup(V4))
    await asyncio.wait_for(gate.started.wait(), GENEROUS)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert task.cancelled()
    await assert_client_usable(recorder.client)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    ["success", "upstream", "invalid", "rate-limited", "httpx-timeout", "deadline"],
)
async def test_client_stays_open_after_every_outcome(scenario: str) -> None:
    handlers: dict[str, Handler] = {
        "success": responding(ok()),
        "upstream": responding(httpx.Response(503)),
        "invalid": responding(httpx.Response(200, content=b"not json")),
        "rate-limited": responding(httpx.Response(429)),
        "httpx-timeout": raising(lambda r: httpx.ReadTimeout("slow", request=r)),
        "deadline": Blocked(),
    }
    inner = handlers[scenario]
    serve = False

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200) if serve else await inner(request)

    recorder = Recorder(handler)
    provider = IpWhoisProvider(recorder.client, timeout_seconds=DEADLINE)

    with contextlib.suppress(GeolocationError):
        await provider.lookup(V4)

    serve = True
    await assert_client_usable(recorder.client)


@pytest.mark.asyncio
async def test_client_stays_open_after_a_cancelled_lookup() -> None:
    serve = False
    blocked = Blocked()

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200) if serve else await blocked(request)

    recorder = Recorder(handler)
    task = asyncio.create_task(
        IpWhoisProvider(recorder.client, timeout_seconds=30.0).lookup(V4)
    )
    await asyncio.wait_for(blocked.started.wait(), GENEROUS)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    serve = True
    await assert_client_usable(recorder.client)


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["http-503", "read-timeout", "deadline"])
async def test_exactly_one_request_after_each_failure(scenario: str) -> None:
    handlers: dict[str, Handler] = {
        "http-503": responding(httpx.Response(503)),
        "read-timeout": raising(lambda r: httpx.ReadTimeout("slow", request=r)),
        "deadline": Blocked(),
    }

    _, recorder = await lookup_error_with(handlers[scenario], DEADLINE)

    assert len(recorder.requests) == 1


@pytest.mark.asyncio
async def test_bugs_in_the_transport_are_not_translated() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("bug")

    recorder = Recorder(handler)

    with pytest.raises(RuntimeError, match="bug"):
        await IpWhoisProvider(recorder.client).lookup(V4)


def test_only_the_documented_exceptions_are_caught() -> None:
    caught = [
        ast.unparse(handler.type) if handler.type else "<bare>"
        for node in ast.walk(_provider_tree())
        if isinstance(node, ast.Try)
        for handler in node.handlers
    ]

    assert sorted(caught) == sorted(
        [
            "ValueError",
            "ValueError",
            "(httpx.TimeoutException, TimeoutError)",
            "httpx.DecodingError",
            "httpx.HTTPError",
        ]
    )


@pytest.mark.asyncio
async def test_deadline_error_leaks_nothing_and_logs_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.NOTSET)
    recorder = Recorder(Blocked())
    provider = IpWhoisProvider(recorder.client, timeout_seconds=DEADLINE)

    with pytest.raises(ProviderTimeout) as info:
        await provider.lookup(V4)

    text = f"{info.value!s}{info.value!r}"
    for forbidden in ("8.8.8.8", "ipwho.is"):
        assert forbidden not in text
    own = [r for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))]
    assert own == []
