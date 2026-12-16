# IP Geolocation Service

A small, read-only FastAPI microservice that returns approximate geolocation data for an IP address.
The API contract is [`openapi.yaml`](openapi.yaml) (OpenAPI 3.1); the running app serves it unchanged.

## Current limitation

`GET /api/v1/geolocation/me` and `GET /api/v1/geolocation/{ip}` are documented in the contract but **not
implemented yet**. Calling them currently returns 404. Only the documentation routes exist.

## Requirements

- Python 3.15.3 (pinned in `.python-version`)
- [`uv`](https://docs.astral.sh/uv/) with Python 3.15 support (developed with uv 0.11.16)

## Setup

```bash
uv sync --locked
```

## Run

```bash
uv run --locked uvicorn app.main:create_app --factory
```

Add `--reload` during development if you want auto-reload.

Access logs are disabled by design: the `uvicorn.access`, `httpx` and `httpcore` loggers are limited to warnings so that looked-up and client IP addresses never reach the logs.

- Swagger UI: http://127.0.0.1:8000/docs
- OpenAPI JSON: http://127.0.0.1:8000/openapi.json

## Quality checks

```bash
uv lock --check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked python -m pytest
uv run --locked openapi-spec-validator openapi.yaml
```

`pytest` also prints a branch-coverage report (no minimum threshold).
