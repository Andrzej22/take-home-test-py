import asyncio
from collections.abc import Callable, Coroutine
from ipaddress import IPv4Address, IPv6Address

import pytest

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
from app.geolocation.models import Geolocation, IPAddress
from app.geolocation.ports import GeolocationProvider
from app.geolocation.service import GeolocationService

Lookup = Callable[[GeolocationService, str], Coroutine[object, object, Geolocation]]


async def by_ip(service: GeolocationService, value: str) -> Geolocation:
    return await service.lookup_by_ip(value)


async def client(service: GeolocationService, value: str) -> Geolocation:
    return await service.lookup_client(value)


both_use_cases = pytest.mark.parametrize(
    "lookup", [by_ip, client], ids=["by_ip", "client"]
)


def make_geolocation(ip: IPAddress) -> Geolocation:
    return Geolocation(
        ip=ip,
        country="United States",
        country_code="US",
        region=None,
        city=None,
        latitude=None,
        longitude=None,
        timezone=None,
        isp=None,
    )


class RecordingProvider:
    def __init__(self, error: BaseException | None = None) -> None:
        self.received: list[IPAddress] = []
        self.results: list[Geolocation] = []
        self.error = error

    @property
    def call_count(self) -> int:
        return len(self.received)

    async def lookup(self, ip: IPAddress) -> Geolocation:
        self.received.append(ip)
        if self.error is not None:
            raise self.error
        result = make_geolocation(ip)
        self.results.append(result)
        return result


def make_service(provider: GeolocationProvider) -> GeolocationService:
    return GeolocationService(provider)


@both_use_cases
@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["8.8.8.8", "2001:4860:4860::8888"])
async def test_returns_the_providers_object_and_calls_it_once(
    lookup: Lookup, text: str
) -> None:
    provider = RecordingProvider()

    result = await lookup(make_service(provider), text)

    assert provider.call_count == 1
    assert result is provider.results[0]


@both_use_cases
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("8.8.8.8", IPv4Address("8.8.8.8")),
        ("2001:4860:4860:0:0:0:0:8888", IPv6Address("2001:4860:4860::8888")),
        ("2001:4860:4860::ABCD", IPv6Address("2001:4860:4860::abcd")),
        ("::ffff:8.8.8.8", IPv4Address("8.8.8.8")),
    ],
)
async def test_provider_receives_the_normalized_typed_address(
    lookup: Lookup, text: str, expected: IPAddress
) -> None:
    provider = RecordingProvider()

    await lookup(make_service(provider), text)

    assert provider.received == [expected]
    assert type(provider.received[0]) is type(expected)


MALFORMED = [
    "",
    " ",
    "  8.8.8.8  ",
    "example.com",
    "8.8.8.0/24",
    "8.8.8.8:80",
    "[2001:4860:4860::8888]:80",
    "fe80::1%eth0",
    "2001:4860:4860::8888%eth0",
    "256.1.1.1",
    "garbage",
]

INELIGIBLE = [
    "10.0.0.1",
    "127.0.0.1",
    "::1",
    "169.254.1.1",
    "fe80::1",
    "0.0.0.0",
    "::",
    "224.0.0.1",
    "ff02::1",
    "192.0.2.1",
    "2001:db8::1",
    "100.64.0.1",
    "fec0::1",
    "::ffff:10.0.0.1",
    "::ffff:127.0.0.1",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("text", MALFORMED)
async def test_lookup_by_ip_rejects_malformed_input(text: str) -> None:
    provider = RecordingProvider()

    with pytest.raises(InvalidIpAddress) as caught:
        await make_service(provider).lookup_by_ip(text)

    assert type(caught.value) is InvalidIpAddress
    assert provider.call_count == 0


@both_use_cases
@pytest.mark.asyncio
@pytest.mark.parametrize("text", INELIGIBLE)
async def test_ineligible_addresses_are_rejected_without_a_provider_call(
    lookup: Lookup, text: str
) -> None:
    provider = RecordingProvider()

    with pytest.raises(NonPublicIpAddress) as caught:
        await lookup(make_service(provider), text)

    assert type(caught.value) is NonPublicIpAddress
    assert provider.call_count == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("text", MALFORMED)
async def test_lookup_client_reports_unparseable_address_as_unavailable(
    text: str,
) -> None:
    provider = RecordingProvider()

    with pytest.raises(ClientIpUnavailable) as caught:
        await make_service(provider).lookup_client(text)

    assert type(caught.value) is ClientIpUnavailable
    assert isinstance(caught.value.__cause__, InvalidIpAddress)
    assert provider.call_count == 0


@pytest.mark.asyncio
async def test_lookup_client_without_an_address_is_unavailable() -> None:
    provider = RecordingProvider()

    with pytest.raises(ClientIpUnavailable) as caught:
        await make_service(provider).lookup_client(None)

    assert type(caught.value) is ClientIpUnavailable
    assert provider.call_count == 0


@pytest.mark.asyncio
async def test_unavailable_message_does_not_echo_the_input() -> None:
    with pytest.raises(ClientIpUnavailable) as caught:
        await make_service(RecordingProvider()).lookup_client("secret-host.example")

    assert "secret-host" not in str(caught.value)


PROVIDER_ERRORS: list[GeolocationError] = [
    GeolocationNotFound(),
    UpstreamError(),
    InvalidUpstreamResponse(),
    ProviderRateLimited(30),
    ProviderRateLimited(),
    ProviderTimeout(),
]


@both_use_cases
@pytest.mark.asyncio
@pytest.mark.parametrize("expected", PROVIDER_ERRORS, ids=lambda e: type(e).__name__)
async def test_provider_errors_propagate_as_the_same_object(
    lookup: Lookup, expected: GeolocationError
) -> None:
    provider = RecordingProvider(error=expected)

    with pytest.raises(GeolocationError) as caught:
        await lookup(make_service(provider), "8.8.8.8")

    assert caught.value is expected
    assert provider.call_count == 1


@both_use_cases
@pytest.mark.asyncio
async def test_rate_limit_keeps_retry_after(lookup: Lookup) -> None:
    provider = RecordingProvider(error=ProviderRateLimited(30))

    with pytest.raises(ProviderRateLimited) as caught:
        await lookup(make_service(provider), "8.8.8.8")

    assert caught.value.retry_after == 30


@both_use_cases
@pytest.mark.asyncio
async def test_unexpected_provider_exception_propagates_unchanged(
    lookup: Lookup,
) -> None:
    expected = RuntimeError("boom")

    with pytest.raises(RuntimeError) as caught:
        await lookup(make_service(RecordingProvider(error=expected)), "8.8.8.8")

    assert caught.value is expected


class SuspendedProvider:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def lookup(self, ip: IPAddress) -> Geolocation:
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        raise AssertionError("unreachable")


@both_use_cases
@pytest.mark.asyncio
async def test_cancellation_reaches_the_provider_and_is_not_swallowed(
    lookup: Lookup,
) -> None:
    provider = SuspendedProvider()
    task = asyncio.create_task(lookup(make_service(provider), "8.8.8.8"))
    await provider.started.wait()

    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert provider.cancelled
