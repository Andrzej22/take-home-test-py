# IP Geolocation Service

A small, read-only FastAPI microservice that returns approximate geolocation data for an IP address.
The API contract is [`openapi.yaml`](openapi.yaml) (OpenAPI 3.1); the running app serves it unchanged.

## Requirements

- Python 3.15.3 (pinned in `.python-version`)
- [`uv`](https://docs.astral.sh/uv/) with Python 3.15 support (developed with uv 0.11.16)

## Setup

```bash
uv sync --locked
```

## Run

```bash
uv run --locked uvicorn app.main:create_app --factory --no-proxy-headers
```

Add `--reload` during development if you want auto-reload. `--no-proxy-headers` is the direct server mode, see
[Client address and proxies](#client-address-and-proxies).

Access logs are disabled by design: the `uvicorn.access`, `httpx` and `httpcore` loggers are limited to warnings so that looked-up and client IP addresses never reach the logs.

- Swagger UI: http://127.0.0.1:8000/docs
- OpenAPI JSON: http://127.0.0.1:8000/openapi.json

## Configuration

The service reads its settings from environment variables only; no `.env` file is read and no variable is required.
The geolocation provider needs no API key.

| Variable | Default | Meaning |
| --- | --- | --- |
| `GEO_PROVIDER_TIMEOUT_SECONDS` | `5.0` | Seconds allowed for each phase of the provider request and for the whole lookup. Must be finite and greater than 0. |

```bash
GEO_PROVIDER_TIMEOUT_SECONDS=3 uv run --locked uvicorn app.main:create_app --factory --no-proxy-headers
```

## Usage

```bash
# An IPv4 address
curl -i http://127.0.0.1:8000/api/v1/geolocation/8.8.8.8

# An IPv6 address (the response carries it in normalized form)
curl -i http://127.0.0.1:8000/api/v1/geolocation/2001:4860:4860::8888

# The address of the calling client
curl -i http://127.0.0.1:8000/api/v1/geolocation/me
```

Every response, including errors (`application/problem+json`), carries `Cache-Control: no-store`.
Only globally reachable addresses can be looked up. Calling `/me` directly on the same machine resolves to
loopback, so it answers `422 non_public_ip`.

## Client address and proxies

`/me` uses the peer address seen by the ASGI server. The application reads no forwarding header itself; trusting
one is the server's decision, made through uvicorn's proxy-header options.

**Direct server mode** (the service faces clients): run with `--no-proxy-headers`, as in the run command above.
Uvicorn enables proxy headers by default and trusts `127.0.0.1`, so without this flag a local caller could spoof
`X-Forwarded-For`.

**Reverse-proxy mode** (the service is reached through a proxy):

```bash
uv run --locked uvicorn app.main:create_app --factory \
  --proxy-headers --forwarded-allow-ips="10.0.0.5,10.0.1.0/24"
```

The `FORWARDED_ALLOW_IPS` environment variable is equivalent to `--forwarded-allow-ips`. Then a proxy can pass the
client address along:

```bash
curl -i -H "X-Forwarded-For: 8.8.8.8" http://<proxy>/api/v1/geolocation/me
```

- Only `X-Forwarded-For` is read, never `Forwarded` or `X-Real-IP`.
- The header is used only when the direct peer is in the allowed list. Uvicorn then takes the right-most entry that
  is not itself trusted (the left-most one if all are trusted).
- `*` trusts every peer. Use it only when the service is reachable solely through the proxy.
- The proxy must set or append `X-Forwarded-For` and must not pass a client-supplied value through unchecked.
- A forwarded value that is not an IP address (for example `unknown`) makes `/me` answer `400 client_ip_unavailable`.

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

The OpenAPI contract tests run inside `pytest`: `tests/contract/` checks that `openapi.yaml` is valid OpenAPI 3.1,
that `/openapi.json` serves it unchanged and that the registered routes match it. `tests/integration/` validates every
response of the end-to-end scenarios against it (`tests/openapi_contract.py`, built on `openapi-core`).
