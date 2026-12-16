"""The contract file is valid OpenAPI 3.1, served as is, and matches the routes."""

from collections.abc import Iterable

import httpx
import pytest
import yaml
from fastapi.routing import APIRoute
from openapi_contract import load_document
from openapi_spec_validator import OpenAPIV31SpecValidator, validate
from starlette.routing import BaseRoute

from app.main import OPENAPI_PATH, create_app

DOCUMENTED_OPERATIONS = {
    ("GET", "/api/v1/geolocation/me", "getClientGeolocation"),
    ("GET", "/api/v1/geolocation/{ip}", "getGeolocationByIp"),
}


def registered_business_routes(
    routes: Iterable[BaseRoute],
) -> set[tuple[str, str, str | None]]:
    """`(METHOD, path, operationId)` of every `APIRoute`, however deeply included.

    Documentation routes are plain `Route`s, so the type filter drops them.
    FastAPI keeps an included router as a single node and flattens it lazily,
    so it is unwrapped here (an include prefix would show up as a mismatch).
    """
    found: set[tuple[str, str, str | None]] = set()
    for route in routes:
        if isinstance(route, APIRoute):
            found.update(
                (method, route.path_format, route.operation_id)
                for method in route.methods or ()
            )
        elif (included := getattr(route, "original_router", None)) is not None:
            found |= registered_business_routes(included.routes)
    return found


def test_the_document_is_valid_openapi_3_1() -> None:
    spec = load_document()

    assert str(spec["openapi"]).startswith("3.1")
    # An explicit class: a downgrade must fail, not be auto-detected.
    validate(spec, cls=OpenAPIV31SpecValidator)


@pytest.mark.asyncio
async def test_the_served_document_equals_the_file() -> None:
    # Parsed here, not through `load_openapi_schema`, so the check is not circular.
    expected = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    transport = httpx.ASGITransport(app=create_app())

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get("/openapi.json")

    assert response.status_code == 200
    assert response.json() == expected


def test_registered_business_routes_equal_the_documented_operations() -> None:
    documented = {
        (method.upper(), path, operation["operationId"])
        for path, item in load_document()["paths"].items()
        for method, operation in item.items()
        if method in {"get", "put", "post", "delete", "patch", "head", "options"}
    }

    assert documented == DOCUMENTED_OPERATIONS
    assert registered_business_routes(create_app().routes) == documented
