"""Application factory serving the canonical OpenAPI contract."""

from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI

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

    def __init__(self, schema: dict[str, Any]) -> None:
        info = schema["info"]
        # ReDoc is off: only Swagger UI (/docs) and /openapi.json are required.
        super().__init__(title=info["title"], version=info["version"], redoc_url=None)
        self._contract = schema
        self.openapi_schema = schema

    def openapi(self) -> dict[str, Any]:
        # FastAPI regenerates a preassigned schema whenever its routes version
        # changes, so serve the contract explicitly (contract-first, TD-001).
        return self._contract


def create_app() -> FastAPI:
    """Build an independent app whose /openapi.json is the canonical contract."""
    return _ContractApp(load_openapi_schema())
