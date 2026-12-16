"""Application factory serving the canonical OpenAPI contract."""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import yaml
from fastapi import FastAPI

from app.api.geolocation import router as geolocation_router
from app.config import Settings
from app.errors import register_exception_handlers
from app.geolocation.service import GeolocationService
from app.providers.ipwhois.provider import IpWhoisProvider

OPENAPI_PATH = Path(__file__).resolve().parent.parent / "openapi.yaml"


def load_openapi_schema() -> dict[str, Any]:
    """Read the canonical contract; returns a new dict on every call."""
    with OPENAPI_PATH.open(encoding="utf-8") as file:
        schema = yaml.safe_load(file)
    if not isinstance(schema, dict):
        raise ValueError(f"{OPENAPI_PATH} must contain a YAML mapping at its root")
    return schema


class _ContractApp(FastAPI):
    """FastAPI app whose OpenAPI document is the canonical contract."""

    def __init__(
        self,
        schema: dict[str, Any],
        lifespan: Callable[[FastAPI], AbstractAsyncContextManager[None]],
    ) -> None:
        info = schema["info"]
        # ReDoc is off: only Swagger UI (/docs) and /openapi.json are required.
        super().__init__(
            title=info["title"],
            version=info["version"],
            redoc_url=None,
            lifespan=lifespan,
            # Starlette's slash redirect answers 307 without problem+json or
            # no-store; unmatched paths get the route_not_found problem instead.
            redirect_slashes=False,
        )
        self._contract = schema
        self.openapi_schema = schema

    def openapi(self) -> dict[str, Any]:
        # FastAPI regenerates a preassigned schema whenever its routes version
        # changes, so serve the contract explicitly (contract-first, TD-001).
        return self._contract


def build_http_client(settings: Settings) -> httpx.AsyncClient:
    """The one outbound client. Opens no connection until first used.

    No `transport`, `mounts` or `limits`: an explicit transport would silently
    drop `verify` and is where retries live, so none are configured.
    """
    return httpx.AsyncClient(
        timeout=httpx.Timeout(settings.geo_provider_timeout_seconds),
        verify=True,
        follow_redirects=False,
    )


def silence_ip_bearing_loggers() -> None:
    """Keep looked-up and client IPs out of logs (TD-010, INV-9).

    HTTPX logs every request URL and uvicorn's access log records the path and
    peer address, both of which carry an IP. Warnings and errors stay visible.
    """
    for name in ("httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(name).setLevel(logging.WARNING)


def _lifespan(
    settings: Settings,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # The `async with` starts right after creation, so the client is closed
        # even if building the provider or service raises.
        async with build_http_client(settings) as client:
            provider = IpWhoisProvider(
                client, timeout_seconds=settings.geo_provider_timeout_seconds
            )
            app.state.geolocation_service = GeolocationService(provider)
            yield

    return lifespan


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build an independent app whose /openapi.json is the canonical contract."""
    # Loaded here, not in the lifespan, so invalid configuration fails fast.
    settings = settings if settings is not None else Settings()
    silence_ip_bearing_loggers()
    app = _ContractApp(load_openapi_schema(), _lifespan(settings))
    register_exception_handlers(app)
    app.include_router(geolocation_router)
    return app
