import ast
import socket
from collections.abc import Awaitable, Callable, Iterator, MutableMapping
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.routing import APIRoute
from openapi_schema_validator import validate

from app.api import geolocation as geolocation_module
from app.api.dependencies import get_geolocation_service
from app.geolocation.errors import (
    GeolocationError,
    GeolocationNotFound,
    InvalidUpstreamResponse,
    ProviderRateLimited,
    ProviderTimeout,
    UpstreamError,
)
from app.geolocation.models import Geolocation, IPAddress
from app.geolocation.service import GeolocationService
from app.main import create_app, load_openapi_schema

PREFIX = "/api/v1/geolocation"
PUBLIC_PEER = "8.8.4.4"

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not open network connections or resolve hosts")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


class RecordingProvider:
    """Counts calls; returns a canned result or raises the configured error."""

    def __init__(
        self,
        *,
        error: BaseException | None = None,
        partial: bool = False,
    ) -> None:
        self.calls: list[IPAddress] = []
        self._error = error
        self._partial = partial

    async def lookup(self, ip: IPAddress) -> Geolocation:
        self.calls.append(ip)
        if self._error is not None:
            raise self._error
        if self._partial:
            return Geolocation(
                ip=ip,
                country=None,
                country_code="US",
                region=None,
                city=None,
                latitude=None,
                longitude=None,
                timezone=None,
                isp=None,
            )
        return Geolocation(
            ip=ip,
            country="United States",
            country_code="US",
            region="California",
            city="Mountain View",
            latitude=37.386,
            longitude=-122.0838,
            timezone="America/Los_Angeles",
            isp="Google LLC",
        )


class SpyService(GeolocationService):
    """Records which use case the route called, with its raw argument."""

    def __init__(self, provider: RecordingProvider) -> None:
        super().__init__(provider)
        self.client_calls: list[str | None] = []
        self.by_ip_calls: list[str] = []

    async def lookup_client(self, client_ip: str | None) -> Geolocation:
        self.client_calls.append(client_ip)
        return await super().lookup_client(client_ip)

    async def lookup_by_ip(self, raw_ip: str) -> Geolocation:
        self.by_ip_calls.append(raw_ip)
        return await super().lookup_by_ip(raw_ip)


def make_app(provider: RecordingProvider) -> tuple[FastAPI, SpyService]:
    app = create_app()
    service = SpyService(provider)
    app.dependency_overrides[get_geolocation_service] = lambda: service
    return app, service


def without_client(app: FastAPI) -> Callable[[Scope, Receive, Send], Awaitable[None]]:
    async def asgi(scope: Scope, receive: Receive, send: Send) -> None:
        scope["client"] = None
        await app(scope, receive, send)

    return asgi


def http_client(
    app: Any, peer: tuple[str, int] = (PUBLIC_PEER, 5000)
) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=peer, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://testserver")


def validate_schema(instance: Any, name: str) -> None:
    # Carrying `components` along lets the schema's own $refs resolve.
    components = load_openapi_schema()["components"]
    validate(
        instance, {"$ref": f"#/components/schemas/{name}", "components": components}
    )


def assert_problem(response: httpx.Response, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers.get_list("cache-control") == ["no-store"]
    body: dict[str, Any] = response.json()
    assert body["code"] == code
    validate_schema(body, "ProblemDetails")
    return body


def assert_geolocation(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert response.headers.get_list("cache-control") == ["no-store"]
    body: dict[str, Any] = response.json()
    assert set(body) == {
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
    validate_schema(body, "Geolocation")
    return body


@pytest.mark.asyncio
async def test_lookup_by_ip_returns_the_full_document() -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app) as http:
        response = await http.get(f"{PREFIX}/8.8.8.8")

    body = assert_geolocation(response)
    assert body["ip"] == "8.8.8.8"
    assert body["country"] == "United States"
    assert body["latitude"] == 37.386
    assert [str(ip) for ip in provider.calls] == ["8.8.8.8"]


@pytest.mark.asyncio
async def test_me_returns_the_same_shape_for_the_peer_address() -> None:
    provider = RecordingProvider()
    app, service = make_app(provider)

    async with http_client(app) as http:
        by_ip = await http.get(f"{PREFIX}/{PUBLIC_PEER}")
        me = await http.get(f"{PREFIX}/me")

    assert assert_geolocation(me) == assert_geolocation(by_ip)
    assert service.client_calls == [PUBLIC_PEER]
    assert service.by_ip_calls == [PUBLIC_PEER]


@pytest.mark.asyncio
async def test_me_is_never_parsed_as_an_address() -> None:
    app, service = make_app(RecordingProvider())

    async with http_client(app) as http:
        await http.get(f"{PREFIX}/me")

    assert service.by_ip_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raw", "normalized"),
    [
        ("2001:4860:4860:0000:0000:0000:0000:8888", "2001:4860:4860::8888"),
        ("2A00:1450:4001:0:0:0:0:1", "2a00:1450:4001::1"),
        ("8.8.8.8", "8.8.8.8"),
    ],
)
async def test_ip_is_normalized_for_the_response_and_the_provider(
    raw: str, normalized: str
) -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app) as http:
        response = await http.get(f"{PREFIX}/{raw}")

    assert assert_geolocation(response)["ip"] == normalized
    assert [str(ip) for ip in provider.calls] == [normalized]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [f"{PREFIX}/8.8.8.8", f"{PREFIX}/me"])
async def test_partial_result_keeps_unknown_fields_as_null(path: str) -> None:
    app, _ = make_app(RecordingProvider(partial=True))

    async with http_client(app) as http:
        body = assert_geolocation(await http.get(path))

    assert body["country"] is None
    assert body["country_code"] == "US"
    assert body["latitude"] is None
    assert body["longitude"] is None
    assert body["isp"] is None


@pytest.mark.asyncio
async def test_me_without_a_peer_is_client_ip_unavailable() -> None:
    provider = RecordingProvider()
    app, service = make_app(provider)

    async with http_client(without_client(app)) as http:
        response = await http.get(f"{PREFIX}/me")

    assert_problem(response, 400, "client_ip_unavailable")
    assert service.client_calls == [None]
    assert provider.calls == []


@pytest.mark.asyncio
async def test_me_with_a_non_ip_peer_is_client_ip_unavailable() -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app, ("not-an-ip", 1)) as http:
        response = await http.get(f"{PREFIX}/me")

    assert_problem(response, 400, "client_ip_unavailable")
    assert provider.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        "not-an-ip",
        "example.com",
        "256.1.1.1",
        "2001:4860:4860::8888%25eth0",
        "8.8.8.0/24",
        "8.8.8.8/",
        "me/",
        "",
    ],
)
async def test_invalid_values_are_rejected_without_a_provider_call(
    value: str,
) -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app) as http:
        response = await http.get(f"{PREFIX}/{value}")

    assert_problem(response, 422, "invalid_ip")
    assert provider.calls == []


NON_PUBLIC = [
    "10.0.0.1",
    "192.168.1.1",
    "127.0.0.1",
    "169.254.1.1",
    "224.0.0.1",
    "0.0.0.0",
    "::1",
    "fe80::1",
    "ff02::1",
    "::",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("value", NON_PUBLIC)
async def test_non_public_values_are_rejected_without_a_provider_call(
    value: str,
) -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app) as http:
        response = await http.get(f"{PREFIX}/{value}")

    assert_problem(response, 422, "non_public_ip")
    assert provider.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("peer", NON_PUBLIC)
async def test_me_with_a_non_public_peer_is_rejected(peer: str) -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app, (peer, 1)) as http:
        response = await http.get(f"{PREFIX}/me")

    assert_problem(response, 422, "non_public_ip")
    assert provider.calls == []


FAILURES: list[tuple[GeolocationError, int, str]] = [
    (GeolocationNotFound(), 404, "geolocation_not_found"),
    (UpstreamError(), 502, "upstream_error"),
    (InvalidUpstreamResponse(), 502, "invalid_upstream_response"),
    (ProviderRateLimited(), 503, "provider_rate_limited"),
    (ProviderRateLimited(30), 503, "provider_rate_limited"),
    (ProviderTimeout(), 504, "provider_timeout"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [f"{PREFIX}/8.8.8.8", f"{PREFIX}/me"])
@pytest.mark.parametrize(("error", "status", "code"), FAILURES)
async def test_provider_failures_map_to_the_documented_problem(
    path: str, error: GeolocationError, status: int, code: str
) -> None:
    error.__cause__ = RuntimeError("https://provider.test/json?key=SECRET-MARKER")
    app, _ = make_app(RecordingProvider(error=error))

    async with http_client(app) as http:
        response = await http.get(path)

    assert_problem(response, status, code)
    assert "SECRET-MARKER" not in response.text + str(dict(response.headers))
    expected = (
        str(error.retry_after)
        if isinstance(error, ProviderRateLimited) and error.retry_after is not None
        else None
    )
    assert response.headers.get("retry-after") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [f"{PREFIX}/8.8.8.8", f"{PREFIX}/me"])
async def test_unexpected_failure_is_a_generic_500(path: str) -> None:
    app, _ = make_app(RecordingProvider(error=RuntimeError("secret-token")))

    async with http_client(app) as http:
        response = await http.get(path)

    assert_problem(response, 500, "internal_error")
    assert "secret-token" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [f"{PREFIX}/me/", PREFIX, f"{PREFIX}/me/x/"])
async def test_trailing_slash_is_never_redirected(path: str) -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app) as http:
        response = await http.get(path)

    assert not 300 <= response.status_code < 400
    assert response.headers.get_list("cache-control") == ["no-store"]
    assert response.headers["content-type"] == "application/problem+json"
    assert provider.calls == []


@pytest.mark.asyncio
async def test_unknown_route_is_a_problem() -> None:
    app, _ = make_app(RecordingProvider())

    async with http_client(app) as http:
        response = await http.get("/nowhere")

    assert_problem(response, 404, "route_not_found")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [f"{PREFIX}/me", f"{PREFIX}/8.8.8.8"])
async def test_wrong_method_is_a_problem_with_allow(path: str) -> None:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(app) as http:
        response = await http.post(path)

    assert_problem(response, 405, "method_not_allowed")
    assert "GET" in response.headers["allow"]
    assert provider.calls == []


@pytest.mark.asyncio
async def test_forwarding_headers_do_not_change_the_peer_address() -> None:
    provider = RecordingProvider()
    app, service = make_app(provider)
    spoofed = {
        "X-Forwarded-For": "1.1.1.1",
        "Forwarded": "for=9.9.9.9",
        "X-Real-IP": "1.0.0.1",
    }

    async with http_client(app) as http:
        response = await http.get(f"{PREFIX}/me", headers=spoofed)

    assert assert_geolocation(response)["ip"] == PUBLIC_PEER
    assert service.client_calls == [PUBLIC_PEER]
    assert [str(ip) for ip in provider.calls] == [PUBLIC_PEER]


def uvicorn_app(app: FastAPI, **options: Any) -> Any:
    # log_config=None keeps uvicorn from reconfiguring the logging of the suite.
    config = uvicorn.Config(app, log_config=None, **options)
    config.load()
    return config.loaded_app


async def me_through_uvicorn(
    *, peer: str, forwarded: str, **options: Any
) -> tuple[httpx.Response, RecordingProvider]:
    provider = RecordingProvider()
    app, _ = make_app(provider)

    async with http_client(uvicorn_app(app, **options), (peer, 1)) as http:
        response = await http.get(
            f"{PREFIX}/me", headers={"X-Forwarded-For": forwarded}
        )
    return response, provider


@pytest.mark.asyncio
async def test_uvicorn_with_proxy_headers_disabled_ignores_the_header() -> None:
    response, provider = await me_through_uvicorn(
        peer="10.0.0.5",
        forwarded="1.1.1.1",
        proxy_headers=False,
        forwarded_allow_ips="10.0.0.5",
    )

    assert_problem(response, 422, "non_public_ip")
    assert provider.calls == []


@pytest.mark.asyncio
async def test_uvicorn_trusted_peer_uses_the_right_most_untrusted_entry() -> None:
    response, provider = await me_through_uvicorn(
        peer="10.0.0.5",
        forwarded="9.9.9.9, 1.1.1.1, 10.0.0.6",
        proxy_headers=True,
        forwarded_allow_ips="10.0.0.5,10.0.0.6",
    )

    assert assert_geolocation(response)["ip"] == "1.1.1.1"
    assert [str(ip) for ip in provider.calls] == ["1.1.1.1"]


@pytest.mark.asyncio
async def test_uvicorn_untrusted_peer_ignores_the_header() -> None:
    response, provider = await me_through_uvicorn(
        peer="10.0.0.99",
        forwarded="1.1.1.1",
        proxy_headers=True,
        forwarded_allow_ips="10.0.0.5",
    )

    assert_problem(response, 422, "non_public_ip")
    assert provider.calls == []


@pytest.mark.asyncio
async def test_uvicorn_forwarded_non_ip_is_client_ip_unavailable() -> None:
    response, provider = await me_through_uvicorn(
        peer="10.0.0.5",
        forwarded="unknown",
        proxy_headers=True,
        forwarded_allow_ips="10.0.0.5",
    )

    assert_problem(response, 400, "client_ip_unavailable")
    assert provider.calls == []


def test_route_table_matches_the_contract() -> None:
    # FastAPI includes the router lazily, so read the registered router itself.
    routes = [r for r in geolocation_module.router.routes if isinstance(r, APIRoute)]
    actual = {
        (method, route.path.replace(":path", ""), route.operation_id)
        for route in routes
        for method in (route.methods or set())
    }
    expected = {
        (method.upper(), path, operation["operationId"])
        for path, item in load_openapi_schema()["paths"].items()
        if path.startswith(PREFIX)
        for method, operation in item.items()
    }

    assert actual == expected
    paths = [route.path for route in routes]
    assert paths.index(f"{PREFIX}/me") < paths.index(f"{PREFIX}/{{ip:path}}")


def test_generated_route_responses_cover_the_contract_statuses() -> None:
    contract = load_openapi_schema()["paths"]
    by_path = {
        route.path.replace(":path", ""): route
        for route in geolocation_module.router.routes
        if isinstance(route, APIRoute)
    }

    for path, route in by_path.items():
        # 405 is answered by the framework for a wrong method, not declared per route.
        expected = {int(status) for status in contract[path]["get"]["responses"]} - {
            405
        }
        assert {200, *route.responses} == expected


@pytest.mark.asyncio
async def test_docs_and_contract_are_still_served() -> None:
    app = create_app()

    async with http_client(app) as http:
        docs = await http.get("/docs")
        document = await http.get("/openapi.json")

    assert docs.status_code == 200
    assert document.json() == load_openapi_schema()
    assert {"getClientGeolocation", "getGeolocationByIp"} <= {
        operation["operationId"]
        for item in document.json()["paths"].values()
        for operation in item.values()
    }


def test_router_module_stays_thin() -> None:
    source = Path(geolocation_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module)

    assert not {"httpx", "ipaddress"} & imported
    assert not any(name.startswith("app.providers") for name in imported)
    assert all(
        isinstance(node, ast.AsyncFunctionDef)
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and not node.name.startswith("_")
    )
