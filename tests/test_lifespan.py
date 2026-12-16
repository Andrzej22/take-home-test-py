from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Iterator
from typing import Annotated, Any, ClassVar

import httpx
import pytest
from fastapi import Depends, FastAPI
from pydantic import ValidationError

from app import main
from app.api.dependencies import get_geolocation_service
from app.config import Settings
from app.geolocation.models import Geolocation
from app.geolocation.service import GeolocationService
from app.main import (
    build_http_client,
    create_app,
    load_openapi_schema,
    silence_ip_bearing_loggers,
)
from app.providers.ipwhois.provider import IpWhoisProvider

_SILENCED = ("httpx", "httpcore", "uvicorn.access")


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not open network connections or resolve hosts")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    yield


@pytest.fixture(autouse=True)
def restore_logger_levels() -> Iterator[None]:
    names = (*_SILENCED, "app", "uvicorn.error")
    saved = {name: logging.getLogger(name).level for name in names}
    yield
    for name, level in saved.items():
        logging.getLogger(name).setLevel(level)


_RealAsyncClient = httpx.AsyncClient


class RecordingClient(_RealAsyncClient):
    instances: ClassVar[list[RecordingClient]] = []
    kwargs_seen: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        type(self).instances.append(self)
        type(self).kwargs_seen.append(kwargs)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> type[RecordingClient]:
    RecordingClient.instances = []
    RecordingClient.kwargs_seen = []
    monkeypatch.setattr(httpx, "AsyncClient", RecordingClient)
    return RecordingClient


def add_probe(app: FastAPI) -> None:
    async def probe(
        service: Annotated[GeolocationService, Depends(get_geolocation_service)],
    ) -> dict[str, int]:
        return {"id": id(service)}

    app.add_api_route("/probe", probe)


def asgi_client(app: FastAPI) -> httpx.AsyncClient:
    return _RealAsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    )


def provider_of(service: GeolocationService) -> IpWhoisProvider:
    provider = service._provider
    assert isinstance(provider, IpWhoisProvider)
    return provider


def client_of(service: GeolocationService) -> httpx.AsyncClient:
    return provider_of(service)._client


@pytest.mark.asyncio
async def test_lifespan_publishes_service_with_live_client(
    recorder: type[RecordingClient],
) -> None:
    app = create_app()
    assert not hasattr(app.state, "geolocation_service")

    async with app.router.lifespan_context(app):
        service = app.state.geolocation_service
        assert isinstance(service, GeolocationService)
        client = client_of(service)
        assert isinstance(client, httpx.AsyncClient)
        assert client is recorder.instances[0]
        assert not client.is_closed
        assert len(recorder.instances) == 1

    assert client.is_closed


@pytest.mark.asyncio
async def test_provider_receives_settings_timeout() -> None:
    app = create_app(Settings(geo_provider_timeout_seconds=2.5))

    async with app.router.lifespan_context(app):
        provider = provider_of(app.state.geolocation_service)
        assert provider._timeout_seconds == 2.5


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds", [5.0, 2.5])
async def test_build_http_client_configuration(
    recorder: type[RecordingClient], seconds: float
) -> None:
    settings = Settings(geo_provider_timeout_seconds=seconds)

    async with build_http_client(settings) as client:
        assert client.timeout == httpx.Timeout(seconds)
        assert client.follow_redirects is False

    (kwargs,) = recorder.kwargs_seen
    assert kwargs.get("verify", True) is True
    for forbidden in ("transport", "mounts", "limits", "base_url", "headers"):
        assert forbidden not in kwargs


@pytest.mark.asyncio
async def test_requests_share_one_service_and_client(
    recorder: type[RecordingClient],
) -> None:
    app = create_app()
    add_probe(app)

    async with app.router.lifespan_context(app):
        async with asgi_client(app) as http:
            ids = {(await http.get("/probe")).json()["id"] for _ in range(3)}
        service = app.state.geolocation_service

    assert ids == {id(service)}
    assert len(recorder.instances) == 1
    assert client_of(service) is recorder.instances[0]


@pytest.mark.asyncio
async def test_apps_are_independent(recorder: type[RecordingClient]) -> None:
    first, second = create_app(), create_app()

    async with first.router.lifespan_context(first):
        async with second.router.lifespan_context(second):
            one = first.state.geolocation_service
            two = second.state.geolocation_service
            assert one is not two
            assert client_of(one) is not client_of(two)
        assert client_of(two).is_closed
        assert not client_of(one).is_closed
    assert client_of(one).is_closed


@pytest.mark.asyncio
async def test_concurrent_apps_get_distinct_clients(
    recorder: type[RecordingClient],
) -> None:
    async def run(app: FastAPI) -> GeolocationService:
        async with app.router.lifespan_context(app):
            await asyncio.sleep(0)
            service: GeolocationService = app.state.geolocation_service
            await asyncio.sleep(0)
            return service

    services = await asyncio.gather(run(create_app()), run(create_app()))

    assert services[0] is not services[1]
    assert client_of(services[0]) is not client_of(services[1])
    assert all(client_of(service).is_closed for service in services)


@pytest.mark.asyncio
async def test_client_is_closed_when_the_lifespan_body_raises(
    recorder: type[RecordingClient],
) -> None:
    app = create_app()

    with pytest.raises(RuntimeError, match="boom"):
        async with app.router.lifespan_context(app):
            raise RuntimeError("boom")

    assert recorder.instances[0].is_closed


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["IpWhoisProvider", "GeolocationService"])
async def test_startup_failure_propagates_and_closes_client(
    monkeypatch: pytest.MonkeyPatch,
    recorder: type[RecordingClient],
    target: str,
) -> None:
    failure = RuntimeError("construction failed")

    def explode(*args: Any, **kwargs: Any) -> None:
        raise failure

    monkeypatch.setattr(main, target, explode)
    app = create_app()

    with pytest.raises(RuntimeError) as raised:
        async with app.router.lifespan_context(app):
            pytest.fail("startup must not complete")

    assert raised.value is failure
    assert recorder.instances[0].is_closed
    assert not hasattr(app.state, "geolocation_service")


@pytest.mark.asyncio
async def test_dependency_override_replaces_service_during_lifespan() -> None:
    app = create_app()
    add_probe(app)
    fake = GeolocationService(provider=_NeverCalledProvider())
    app.dependency_overrides[get_geolocation_service] = lambda: fake

    async with app.router.lifespan_context(app):
        real = app.state.geolocation_service
        async with asgi_client(app) as http:
            body = (await http.get("/probe")).json()
        assert app.state.geolocation_service is real

    assert body == {"id": id(fake)}
    assert id(fake) != id(real)


class _NeverCalledProvider:
    async def lookup(self, ip: Any) -> Geolocation:
        raise AssertionError("provider must not be called")


@pytest.mark.asyncio
async def test_documentation_is_served_with_and_without_lifespan() -> None:
    app = create_app()

    async with asgi_client(app) as http:
        before = await http.get("/openapi.json")
    async with app.router.lifespan_context(app), asgi_client(app) as http:
        during = await http.get("/openapi.json")
        docs = await http.get("/docs")

    assert before.json() == during.json() == load_openapi_schema()
    assert docs.status_code == 200
    assert "swagger-ui" in docs.text
    assert {getattr(route, "path", None) for route in app.routes} - {None} == {
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
    }


def test_create_app_accepts_explicit_settings() -> None:
    assert isinstance(create_app(), FastAPI)
    assert isinstance(create_app(Settings(geo_provider_timeout_seconds=2.5)), FastAPI)


def test_create_app_fails_fast_on_invalid_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEO_PROVIDER_TIMEOUT_SECONDS", "0")

    with pytest.raises(ValidationError):
        create_app()


def test_missing_lifespan_leaves_dependency_attribute_missing() -> None:
    app = create_app()
    request = _FakeRequest(app)

    with pytest.raises(AttributeError):
        get_geolocation_service(request)  # type: ignore[arg-type]


class _FakeRequest:
    def __init__(self, app: FastAPI) -> None:
        self.app = app


async def _request_through_mock_transport(caplog: pytest.LogCaptureFixture) -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={}))
    with caplog.at_level(logging.DEBUG):
        async with httpx.AsyncClient(transport=transport) as client:
            await client.get("https://ipwho.is/8.8.8.8")


@pytest.mark.asyncio
async def test_ip_is_not_logged_after_create_app(
    caplog: pytest.LogCaptureFixture,
) -> None:
    create_app()

    await _request_through_mock_transport(caplog)

    assert not [record for record in caplog.records if "8.8.8.8" in record.getMessage()]


@pytest.mark.asyncio
async def test_capture_would_see_the_ip_without_silencing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    for name in _SILENCED:
        logging.getLogger(name).setLevel(logging.NOTSET)

    await _request_through_mock_transport(caplog)

    assert [record for record in caplog.records if "8.8.8.8" in record.getMessage()]


@pytest.mark.parametrize("repeat", [1, 2])
def test_silenced_loggers_keep_warnings_only(repeat: int) -> None:
    for _ in range(repeat):
        create_app()

    for name in _SILENCED:
        logger = logging.getLogger(name)
        assert not logger.isEnabledFor(logging.INFO)
        assert not logger.isEnabledFor(logging.DEBUG)
        assert logger.isEnabledFor(logging.WARNING)


def test_silencing_leaves_other_loggers_alone() -> None:
    root_level = logging.getLogger().level
    levels = {name: logging.getLogger(name).level for name in ("app", "uvicorn.error")}

    silence_ip_bearing_loggers()

    assert logging.getLogger().level == root_level
    assert {
        name: logging.getLogger(name).level for name in ("app", "uvicorn.error")
    } == levels
