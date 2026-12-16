import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI
from openapi_spec_validator import validate

from app import main
from app.main import create_app, load_openapi_schema


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    yield


@pytest.fixture
def app() -> FastAPI:
    return create_app()


@pytest.fixture
def client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    )


def test_create_app_returns_independent_instances() -> None:
    first, second = create_app(), create_app()

    assert first is not second
    assert first.openapi_schema is not second.openapi_schema

    assert first.openapi_schema is not None
    first.openapi_schema["info"]["title"] = "mutated"
    assert second.openapi_schema is not None
    assert second.openapi_schema["info"]["title"] != "mutated"
    assert load_openapi_schema()["info"]["title"] != "mutated"


def test_load_openapi_schema_returns_new_dict_each_call() -> None:
    assert load_openapi_schema() is not load_openapi_schema()


def test_app_metadata_comes_from_contract(app: FastAPI) -> None:
    info = load_openapi_schema()["info"]

    assert app.title == info["title"]
    assert app.version == info["version"]


def test_on_disk_contract_is_valid_openapi() -> None:
    validate(yaml.safe_load(main.OPENAPI_PATH.read_text(encoding="utf-8")))


@pytest.mark.asyncio
async def test_openapi_json_is_the_canonical_contract(
    client: httpx.AsyncClient,
) -> None:
    async with client:
        response = await client.get("/openapi.json")

    assert response.status_code == 200
    assert response.json() == load_openapi_schema()


@pytest.mark.asyncio
async def test_docs_serves_swagger_ui(client: httpx.AsyncClient) -> None:
    async with client:
        response = await client.get("/docs")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "/openapi.json" in response.text
    assert "swagger-ui" in response.text


def test_only_documentation_routes_exist(app: FastAPI) -> None:
    # The geolocation router is included lazily and has no path of its own.
    paths = {getattr(route, "path", None) for route in app.routes} - {None}

    assert paths == {
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
    }


@pytest.mark.asyncio
async def test_disabled_redoc_returns_404(client: httpx.AsyncClient) -> None:
    async with client:
        response = await client.get("/redoc")

    assert response.status_code == 404


def test_load_openapi_schema_missing_file_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(main, "OPENAPI_PATH", tmp_path / "missing.yaml")

    with pytest.raises(FileNotFoundError):
        load_openapi_schema()


def test_load_openapi_schema_malformed_yaml_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    spec = tmp_path / "openapi.yaml"
    spec.write_text("key: [unclosed\n", encoding="utf-8")
    monkeypatch.setattr(main, "OPENAPI_PATH", spec)

    with pytest.raises(yaml.YAMLError):
        load_openapi_schema()


@pytest.mark.parametrize("content", ["- a\n- b\n", "just a string\n", ""])
def test_load_openapi_schema_non_mapping_root_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str
) -> None:
    spec = tmp_path / "openapi.yaml"
    spec.write_text(content, encoding="utf-8")
    monkeypatch.setattr(main, "OPENAPI_PATH", spec)

    with pytest.raises(ValueError, match="mapping"):
        load_openapi_schema()


def test_no_network_guard_blocks_connections() -> None:
    with pytest.raises(AssertionError), socket.socket() as sock:
        sock.connect(("127.0.0.1", 9))
