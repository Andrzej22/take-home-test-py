# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project

**IP Geolocation Service** — a small, read-only FastAPI microservice that returns approximate geolocation data for an IP address by integrating with a third-party IP geolocation API (IPWhois, `https://ipwho.is`, free endpoint, no API key).

Functional requirements:

1. Look up the geolocation of a specific IP address passed by the caller (IPv4 at minimum; IPv6 is accepted too). Return country, region, city, coordinates, timezone, ISP, etc.
2. Look up the geolocation of the requesting client's own IP address, detected automatically from the request, and return the same data.

This is a take-home test: favor a clean, readable, well-tested solution over a large one. Do not add features, endpoints, persistence or infrastructure that the requirements do not ask for.

## Source of truth

[`openapi.yaml`](openapi.yaml) is the API contract (OpenAPI 3.1). Read it before changing any endpoint, schema, status code or error code. If behaviour must change, update `openapi.yaml` and the code together, and keep them consistent. Do not silently diverge from the contract. [`README.md`](README.md) documents setup, configuration and usage; keep it consistent with the code too.

## API summary

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/geolocation/me` | Geolocation of the calling client's IP |
| `GET` | `/api/v1/geolocation/{ip}` | Geolocation of the IPv4/IPv6 address in the path |

Both return the same `Geolocation` document (`200`, `application/json`); its schema is in `openapi.yaml`. Response rules:

- Every property is always present. An unknown value is `null`; a missing property is never valid.
- `latitude` and `longitude` are either both numbers or both `null`.
- At least one of `country` and `country_code` is not `null`.
- `country_code` is two upper-case letters (ISO 3166-1 alpha-2).
- `ip` is the normalized address that was used for the lookup.
- Every response, success or error, carries `Cache-Control: no-store`, except the framework's `/docs` and `/openapi.json`.

### Errors

All errors use RFC 9457 `application/problem+json` with the members `type` (always `about:blank`), `title` (the HTTP status phrase, so 422 is "Unprocessable Content" on CPython 3.15), `status`, `detail` and a stable machine-readable `code`. `detail` is a fixed string per code and must never leak internal information (stack traces, upstream URLs, API keys, raw upstream bodies, caller input). The full catalogue of codes, statuses and examples is in `openapi.yaml`; the codes are `client_ip_unavailable` (400), `geolocation_not_found` and `route_not_found` (404), `method_not_allowed` (405, with `Allow`), `invalid_ip`, `non_public_ip` and the framework code `invalid_request` (422), `internal_error` (500), `upstream_error` and `invalid_upstream_response` (502), `provider_rate_limited` (503, with `Retry-After` when known), `provider_timeout` (504) and the framework code `http_error` (any other HTTP error status).

## Behavioural rules

- **Validate before calling the provider.** An invalid or ineligible address is rejected with 422 before any outbound request is made.
- **Parsing.** Take `{ip}` as a plain string (`{ip:path}`, so a CIDR reaches the service) and validate it with the standard `ipaddress` module, so the service returns its own `invalid_ip` code instead of FastAPI's default validation error. Reject zone identifiers (`%eth0`), CIDR notation (`/24`) and host names.
- **Eligibility.** Only globally reachable unicast addresses are eligible. Reject private, loopback, link-local, multicast, reserved, unspecified, IPv6 site-local and similar addresses with `non_public_ip` (`ipaddress` `is_global` plus explicit multicast and site-local checks). An IPv4-mapped IPv6 address is unwrapped to its IPv4 address before the checks. Do the same for the client address in `/me`; a direct local request resolves to loopback and correctly returns 422.
- **Client IP detection (`/me`).** The app reads only the ASGI peer address (`request.client.host`). Trust in `X-Forwarded-For` is configured on uvicorn (`--proxy-headers`, `--forwarded-allow-ips` / `FORWARDED_ALLOW_IPS`), not in the app; `Forwarded` and `X-Real-IP` are never read and there is no application-level trust setting. Run uvicorn with `--no-proxy-headers` when the service faces clients, because uvicorn trusts `127.0.0.1` by default and the header is caller-controlled. An unparsable client address is `client_ip_unavailable`.
- **Normalization.** Return the normalized textual form of the address in `ip` (for example compressed, lower-case IPv6) and query the provider with that same form. Cover this with a test.
- **Provider data is untrusted.** Map the provider response into the `Geolocation` model defensively: normalize empty strings to `null`, upper-case `country_code`, enforce the lat/lon and country invariants, and treat a malformed or contradictory response as `invalid_upstream_response`. A provider answer without any country is `geolocation_not_found`; a provider `success: false` answer is `upstream_error` (its message is never inspected or surfaced).
- **Outbound calls.** Use an async HTTP client (`httpx.AsyncClient`) with explicit connect/read timeouts and one overall deadline. Map timeouts to `provider_timeout`, HTTP 429 to `provider_rate_limited` (forwarding `Retry-After` when it is delta-seconds or an HTTP-date, converted to non-negative whole seconds), and other network or 5xx failures to `upstream_error`. No retries.
- **Stateless and read-only.** No database, no sessions, no write endpoints. Caching, if ever added, must be explicit and must not conflict with `Cache-Control: no-store` on responses.

## Architecture

Keep it small and layered; prefer plain functions and a few focused classes over abstractions.

```text
app/
  main.py          App factory create_app(), lifespan (one httpx.AsyncClient, builds the service), _ContractApp serving openapi.yaml, logger silencing
  config.py        Settings loaded from environment (pydantic-settings)
  errors.py        Problem handlers; maps geolocation errors by exact type
  schemas.py       ProblemDetails model
  api/             geolocation.py (routes; /me before /{ip:path}), dependencies.py (get_geolocation_service)
  geolocation/     Provider-independent core: models.py (Geolocation, IPAddress), ports.py (GeolocationProvider protocol),
                   errors.py (flat, argument-free errors), ip_policy.py (parse_ip, require_public_ip), service.py (GeolocationService)
  providers/ipwhois/
                   mapping.py (pure, I/O-free parse_geolocation), provider.py (IpWhoisProvider HTTP adapter, parse_retry_after)
tests/             api/, contract/, geolocation/, integration/, providers/ipwhois/, test_*.py, openapi_contract.py
```

Principles:

- Routers stay thin; business rules live in the geolocation core (`GeolocationService`, `ip_policy`); HTTP details of the third-party API live only in the provider's package (`providers/<name>/`). Mapping from the provider's payload to `Geolocation` is a pure function that never imports `httpx` or web frameworks.
- The provider sits behind a small protocol so tests can substitute a fake and the vendor can be swapped without touching routers or the service.
- Dependency injection: the service is built in the lifespan and stored on `app.state`; routes read it through `Depends(get_geolocation_service)`, which tests can override. Settings are passed to `create_app()`.
- Raise typed application errors and convert them to `application/problem+json` in one place (`app/errors.py`). Handlers for `RequestValidationError`, `HTTPException` and unhandled `Exception` ensure that **every** error — including 404 for unknown routes and 405 — uses the problem format and `no-store`.
- Reuse one `httpx.AsyncClient` for the app lifetime (create in lifespan, close on shutdown), not one per request.
- Follow existing patterns; don't introduce a new abstraction without a concrete need.

## Configuration and secrets

- The only application setting is `GEO_PROVIDER_TIMEOUT_SECONDS` (default `5.0`, finite and greater than 0), read from the environment by `Settings` in `app/config.py`. There is no `env_prefix`, no `env_file`, no API key and no trust-proxy setting. The provider base URL is a constant in `app/providers/ipwhois/provider.py`. Do not add settings without a concrete need.
- The service reads no `.env` file and needs no example env file, because it has no secrets. A local `.env` may exist in this checkout (it can hold ae-sdlc tracker credentials) and is git-ignored. **Never read it back into output, print its values, log them, commit it, or copy it into examples, tests or docs.**
- Never hard-code API keys or include them in error messages, logs or test fixtures.
- Keep looked-up and client IP addresses out of logs: `silence_ip_bearing_loggers()` in `app/main.py` raises `uvicorn.access`, `httpx` and `httpcore` to WARNING. Do not log full provider responses.

## Testing

- Use `pytest` with `httpx.AsyncClient` over `httpx.ASGITransport` for API tests (FastAPI's bundled test client is avoided: it emits a deprecation warning on Starlette 1.10). Mock the outbound HTTP layer with `httpx.MockTransport` or override the service/provider dependency with a fake.
- **Tests must never call the real third-party API.**
- Cover at least:
  - both endpoints, happy path with a complete and a partial result;
  - IPv4 and IPv6 input, plus normalization of the returned `ip`;
  - `invalid_ip` (garbage, zone ID, CIDR, host name, out-of-range octets) and `non_public_ip` (private, loopback, link-local, multicast, unspecified), asserting that **no provider call is made**;
  - `/me` client IP detection, including loopback → 422, and proxy headers being ignored unless uvicorn is configured to trust them;
  - each provider failure mode → the documented status, `code` and (for 503) `Retry-After`;
  - the response invariants (all keys present, lat/lon pairing, country rule) and `Cache-Control: no-store` on success and error responses;
  - unknown route / wrong method → problem-format error.
- Responses are validated against `openapi.yaml` with `openapi-core` (`tests/openapi_contract.py`, `tests/contract/`, `tests/integration/`) so code and contract cannot drift.
- Add a test for every bug fixed.

## Code style

- Python 3.15.3 (`.python-version`, `requires-python = ">=3.15.3,<3.16"`), managed with `uv` (`uv.lock` is tracked); full type hints, `async def` for I/O paths.
- Pydantic v2 models for all request/response shapes; `response_model` and a `responses=` map on each route.
- Quality gates, all of which must pass before declaring work done: `uv lock --check`, `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `uv run --locked mypy` (strict), `uv run --locked python -m pytest`, `uv run --locked openapi-spec-validator openapi.yaml`.
- Keep modules small, names explicit, comments for *why* not *what*. No dead code, no commented-out code.
- Keep unrelated refactors out of a change.

## Working agreements for agents

- Do not invent product behaviour that the requirements or `openapi.yaml` do not define. If something material is ambiguous, pick the simplest sensible default, state the assumption, and make it configurable rather than hard-coded.
- Do not weaken or delete tests or contract requirements to make a change pass.
- Run only the checks relevant to the change (the affected tests, then the full test suite before finishing); do not add tooling or dependencies beyond what the project needs.
- Keep `README.md` accurate (setup, required environment variables, run command, example `curl` calls for both endpoints, how to run tests).
- Do not commit unless asked. Never commit `.env`, credentials or generated runtime artifacts.

# AE-SDLC

The ae-sdlc workflow below is optional local agent tooling. Its files are git-ignored and absent from a clean checkout, and it is not needed to install, run or test the service; if `AGENTS_ae-sdlc.md` is missing, ignore the next line.

@AGENTS_ae-sdlc.md
