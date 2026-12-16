# IP Geolocation Service

A small, read-only FastAPI microservice that returns approximate geolocation data for an IP address, using the
free [IPWhois](https://ipwho.is) API as its data source. It is a take-home implementation, not a production-ready
service (see [Known limitations](#known-limitations)).

The API contract is [`openapi.yaml`](openapi.yaml) (OpenAPI 3.1); the running app serves it unchanged.
Design notes, review findings and gate results are in [`DEVELOPMENT_NOTES.md`](DEVELOPMENT_NOTES.md).

| Endpoint | Purpose |
| --- | --- |
| `GET /api/v1/geolocation/{ip}` | Geolocation of the IP address given in the path |
| `GET /api/v1/geolocation/me` | Geolocation of the address of the calling client |

Supported input: IPv4 and IPv6 literals. IPv6 is returned in normalized, compressed, lower-case form, and an
IPv4-mapped IPv6 address (`::ffff:8.8.8.8`) is looked up as its IPv4 address. Only globally reachable unicast
addresses are accepted. Private, loopback, link-local, multicast, reserved and unspecified addresses, zone
identifiers (`%eth0`), CIDR notation (`/24`) and host names are rejected before any request to the provider is made.

## Requirements

- Python 3.15.3 (pinned in `.python-version`; `requires-python = ">=3.15.3,<3.16"` in `pyproject.toml`)
- [`uv`](https://docs.astral.sh/uv/) with Python 3.15 support (developed with uv 0.11.16). By default uv downloads a
  Python version when none matching is installed (see the uv documentation on
  [automatic Python downloads](https://docs.astral.sh/uv/concepts/python-versions/#disabling-automatic-python-downloads)).

## Setup

```bash
uv sync --locked
```

`uv.lock` is tracked in git; `uv lock --check` verifies that it matches `pyproject.toml`.

## Run

```bash
uv run --locked uvicorn app.main:create_app --factory --no-proxy-headers
```

The server listens on uvicorn's defaults, `127.0.0.1:8000`. Add `--reload` during development if you want
auto-reload. `--no-proxy-headers` is the direct server mode, see [Client address and proxies](#client-address-and-proxies).

- Swagger UI: http://127.0.0.1:8000/docs
- OpenAPI JSON: http://127.0.0.1:8000/openapi.json

The `uvicorn.access`, `httpx` and `httpcore` loggers are raised to the warning level, which suppresses their
informational records, so that looked-up and client IP addresses are kept out of the logs.

## Configuration

The service reads its settings from environment variables only; no `.env` file is read and no variable is required.
The geolocation provider needs no API key.

| Variable | Default | Meaning |
| --- | --- | --- |
| `GEO_PROVIDER_TIMEOUT_SECONDS` | `5.0` | Seconds allowed for each phase of the provider request and for the whole lookup. Must be finite and greater than 0; an invalid value stops the app at startup. |

```bash
GEO_PROVIDER_TIMEOUT_SECONDS=3 uv run --locked uvicorn app.main:create_app --factory --no-proxy-headers
```

uvicorn has its own options (`--proxy-headers`, `--forwarded-allow-ips` and the `FORWARDED_ALLOW_IPS` variable);
they belong to the server, not to the application, see [Client address and proxies](#client-address-and-proxies).
The provider base URL (`https://ipwho.is`) is a constant in `app/providers/ipwhois/provider.py`, not a setting.

## Data source

Data comes from the free endpoint of IPWhois (`https://ipwho.is`); see its
[documentation](https://ipwhois.io/documentation) and [pricing](https://ipwhois.io/pricing) pages. As stated there:

- the free endpoint needs no API key, and HTTPS is supported (the service uses it);
- the free endpoint is limited to 1,000 requests per day per client IP address;
- when the limit is exceeded the API answers `HTTP 429` with a `Retry-After` header, and access is restored
  automatically after 24 hours;
- commercial use is allowed, free data accuracy is "standard", and there is no SLA: uptime is not guaranteed.

What this means for the service:

- The provider sees the address of the machine running the service, so the daily quota is shared by all callers of
  one service instance.
- A provider `429` becomes `503 provider_rate_limited`, with `Retry-After` forwarded when the provider sent a valid
  value.
- Results are approximate; `isp`, `region` and `city` may be `null`.

## Usage

```bash
# An IPv4 address
curl -i http://127.0.0.1:8000/api/v1/geolocation/8.8.8.8

# An IPv6 address (the response carries it in normalized form)
curl -i http://127.0.0.1:8000/api/v1/geolocation/2001:4860:4860::8888

# The address of the calling client
curl -i http://127.0.0.1:8000/api/v1/geolocation/me

# A rejected address: 422 with code "non_public_ip"
curl -i http://127.0.0.1:8000/api/v1/geolocation/10.0.0.1
```

A successful lookup (`200`, `application/json`, `Cache-Control: no-store`) needs outbound network access to
`ipwho.is`. The body is the `Geolocation` document of [`openapi.yaml`](openapi.yaml); every property is always
present and unknown values are `null`. For example (illustrative values):

```json
{
  "ip": "8.8.8.8",
  "country": "United States",
  "country_code": "US",
  "region": "California",
  "city": "Mountain View",
  "latitude": 37.386,
  "longitude": -122.0838,
  "timezone": "America/Los_Angeles",
  "isp": "Google LLC"
}
```

**`/me` from the same machine answers `422`.** The service resolves the client from the connection's peer address.
A request made on the same machine comes from the loopback address, which is not a public address, so the answer is
`422 non_public_ip` by design. The same happens for any private or LAN peer. To see a real `/me` result, call the
service from a public address, or through a trusted reverse proxy that forwards one (next section).

## Client address and proxies

`/me` uses the peer address seen by the ASGI server. The application reads no forwarding header itself; trusting
one is the server's decision, made through uvicorn's proxy-header options.

**Direct server mode** (the service faces clients): run with `--no-proxy-headers`, as in the run command above.
Uvicorn enables proxy headers by default and trusts `127.0.0.1` and `::1`, so without this flag a local caller could
spoof `X-Forwarded-For`.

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
- `*` trusts every peer and then uses the left-most entry, which the caller can choose. Use it only when the service
  is reachable solely through the proxy.
- The proxy must set or append `X-Forwarded-For` and must not pass a client-supplied value through unchecked.
- A forwarded value that is not an IP address (for example `unknown`) makes `/me` answer `400 client_ip_unavailable`.

The application cannot enforce these launch flags; the guarantee depends on how the operator starts uvicorn.

## Architecture

```text
openapi.yaml              API contract (source of truth)
app/
  main.py                 app factory, lifespan (one httpx.AsyncClient), serves openapi.yaml
  config.py               Settings (environment variables)
  errors.py               exception handlers: every error becomes a problem+json response
  schemas.py              ProblemDetails model
  api/                    routes (thin) and the service dependency
  geolocation/            provider-independent core: models, provider port, errors, IP policy, service
  providers/ipwhois/      mapping.py (pure parser), provider.py (HTTP adapter)
tests/                    mirrors the layout, plus contract/ and integration/
```

Dependencies point one way: routers → `GeolocationService` → `GeolocationProvider` port ← IPWhois adapter. The
service validates the address and checks that it is public before the provider is called. The mapping from the
provider's payload to `Geolocation` is a pure function that does no I/O, and provider data is treated as untrusted.
The service is built in the lifespan and read from `app.state` by the route dependency, so tests can replace it.

## Contract and errors

[`openapi.yaml`](openapi.yaml) is the source of truth and is served unchanged at `/openapi.json`. Code and contract
change together; `tests/contract/` and `tests/integration/` fail when they drift apart.

Errors use RFC 9457 `application/problem+json` with `type`, `title`, `status`, `detail` and a stable
machine-readable `code`. `detail` is a fixed text per code and never contains internals. Every response carries
`Cache-Control: no-store`, except the framework's `/docs` and `/openapi.json`.

```json
{
  "type": "about:blank",
  "title": "Unprocessable Content",
  "status": 422,
  "detail": "The IP address is not a globally reachable unicast address.",
  "code": "non_public_ip"
}
```

The status codes and the `code` catalogue are documented in [`openapi.yaml`](openapi.yaml).

## Quality checks

```bash
uv lock --check
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked python -m pytest
uv run --locked openapi-spec-validator openapi.yaml
```

Tests use `pytest` with `httpx.MockTransport` and `httpx.ASGITransport`; none of them calls the real provider.
Contract tests validate responses with `openapi-core` (`tests/openapi_contract.py`). `pytest` also prints a
branch-coverage report for `app/` (no minimum threshold).

The OpenAPI contract tests run inside `pytest`: `tests/contract/` checks that `openapi.yaml` is valid OpenAPI 3.1,
that `/openapi.json` serves it unchanged and that the registered routes match it. `tests/integration/` validates every
response of the end-to-end scenarios against it.

The repository may contain local, git-ignored tooling for the ae-sdlc agent workflow. It is optional and not needed to
install, run or test the service.

## Known limitations

This is a take-home implementation, not a production-ready service.

- One provider with a fixed base URL; no retries, caching or circuit breaking.
- The free-tier quota is shared by all callers of one instance, and results are approximate (see
  [Data source](#data-source)).
- A provider answer with `success: false` is always reported as `502 upstream_error`.
- Behaviour against the live provider is covered only by mocked tests.
- Proxy trust depends on the operator's uvicorn flags (see [Client address and proxies](#client-address-and-proxies)).
- `/api/v1/geolocation/`, `/api/v1/geolocation/me/` and `/api/v1/geolocation/8.8.8.8/x` answer `422 invalid_ip`
  instead of `404`.
- `/docs` and `/openapi.json` carry no `Cache-Control: no-store`.
- The codes `invalid_request` and `http_error` are practically unreachable and are documented only in the
  description of `openapi.yaml`.
- No authentication, rate limiting, metrics, container or CI configuration.
