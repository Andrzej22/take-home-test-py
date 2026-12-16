"""Fixtures that run the real app, lifespan included, over a mocked transport.

The only substitute is the outbound HTTP transport: `httpx.AsyncClient` is
replaced by a subclass that adds `transport=<MockTransport>` to the kwargs the
production `build_http_client` passes. The test's own caller is built from the
real class captured at import time, before any patching.
"""

import inspect
import socket
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
    MutableMapping,
)
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Protocol

import httpx
import pytest
from fastapi import FastAPI
from openapi_contract import ContractValidator, load_document

from app.config import Settings
from app.main import create_app

PUBLIC_PEER = "8.8.4.4"

_RealAsyncClient = httpx.AsyncClient

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]

Respond = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not open network connections or resolve hosts")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


def _default_respond(request: httpx.Request) -> httpx.Response:
    # The mapping rejects an echoed IP that differs from the requested one, so
    # the answer is derived from the path of the request it replies to.
    ip = request.url.path.removeprefix("/")
    return httpx.Response(
        200,
        json={
            "ip": ip,
            "success": True,
            "type": "IPv6" if ":" in ip else "IPv4",
            "country": "United States",
            "country_code": "US",
            "region": "California",
            "city": "San Jose",
            "latitude": 37.3393939,
            "longitude": -121.8949553,
            "connection": {"asn": 15169, "org": "Org LLC", "isp": "Google LLC"},
            "timezone": {"id": "America/Los_Angeles", "offset": -28800},
        },
    )


class Upstream:
    """The programmable provider: every outbound request lands here."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.clients: list[httpx.AsyncClient] = []
        self.respond: Respond = _default_respond

    async def handle(self, request: httpx.Request) -> httpx.Response:
        # Recorded before answering so a raising or never-answering handler
        # still counts as one request.
        self.requests.append(request)
        result = self.respond(request)
        if inspect.isawaitable(result):
            return await result
        return result


@pytest.fixture
def upstream(monkeypatch: pytest.MonkeyPatch) -> Upstream:
    upstream = Upstream()

    class MockedClient(_RealAsyncClient):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs, transport=httpx.MockTransport(upstream.handle))
            upstream.clients.append(self)

    monkeypatch.setattr(httpx, "AsyncClient", MockedClient)
    return upstream


@pytest.fixture(scope="session")
def contract() -> ContractValidator:
    """One validator for the whole run, so the pairs it accepts accumulate."""
    return ContractValidator(load_document())


AppFactory = Callable[[Settings | None], FastAPI]


@pytest.fixture
def app_factory(upstream: Upstream) -> AppFactory:
    def build(settings: Settings | None = None) -> FastAPI:
        app = create_app(settings)
        assert not app.dependency_overrides
        return app

    return build


@pytest.fixture
def app(app_factory: AppFactory) -> FastAPI:
    return app_factory(None)


class ClientOpener(Protocol):
    def __call__(
        self, app: FastAPI, *, peer: str | None = PUBLIC_PEER
    ) -> AbstractAsyncContextManager[httpx.AsyncClient]: ...


def _without_peer(app: FastAPI) -> Callable[[Scope, Receive, Send], Awaitable[None]]:
    async def asgi(scope: Scope, receive: Receive, send: Send) -> None:
        scope["client"] = None
        await app(scope, receive, send)

    return asgi


@pytest.fixture
def open_client() -> ClientOpener:
    """Enter the app's lifespan, then call it over ASGI from the given peer.

    `ASGITransport` does not run lifespan events, so they are entered here.
    A `None` peer leaves the connection without a client address.
    """

    @asynccontextmanager
    async def opener(
        app: FastAPI, *, peer: str | None = PUBLIC_PEER
    ) -> AsyncIterator[httpx.AsyncClient]:
        target: Any = app if peer is not None else _without_peer(app)
        transport = httpx.ASGITransport(
            app=target,
            # Replaced by None in the scope when there is no peer.
            client=(peer if peer is not None else "127.0.0.1", 5000),
            raise_app_exceptions=False,
        )
        async with (
            app.router.lifespan_context(app),
            _RealAsyncClient(transport=transport, base_url="http://testserver") as http,
        ):
            yield http

    return opener
