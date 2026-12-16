# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project

**IP Geolocation Service** — a small, read-only FastAPI microservice that returns approximate geolocation data for an IP address by integrating with a third-party IP geolocation API.

Functional requirements:

1. Look up the geolocation of a specific IP address passed by the caller (IPv4 at minimum; IPv6 is accepted too). Return country, region, city, coordinates, timezone, ISP, etc.
2. Look up the geolocation of the requesting client's own IP address, detected automatically from the request, and return the same data.

This is a take-home test: favor a clean, readable, well-tested solution over a large one. Do not add features, endpoints, persistence or infrastructure that the requirements do not ask for.

## Source of truth

[`openapi.yaml`](openapi.yaml) is the API contract (OpenAPI 3.1). Read it before changing any endpoint, schema, status code or error code. If behaviour must change, update `openapi.yaml` and the code together, and keep them consistent. Do not silently diverge from the contract.

## API summary

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/geolocation/me` | Geolocation of the calling client's IP |
| `GET` | `/api/v1/geolocation/{ip}` | Geolocation of the IPv4/IPv6 address in the path |

Both return the same `Geolocation` document (`200`, `application/json`):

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

Response rules:

- Every property is always present. An unknown value is `null`; a missing property is never valid.
- `latitude` and `longitude` are either both numbers or both `null`.
- At least one of `country` and `country_code` is not `null`.
- `country_code` is two upper-case letters (ISO 3166-1 alpha-2).
- `ip` is the normalized address that was used for the lookup.
- Every response, success or error, carries `Cache-Control: no-store`.

### Errors

All errors use RFC 9457 `application/problem+json` with the members `type` (always `about:blank`), `title` (HTTP status phrase), `status`, `detail` and a stable machine-readable `code`. `detail` must never leak internal information (stack traces, upstream URLs, API keys, raw upstream bodies).

| Status | `code` | When | Endpoints |
| --- | --- | --- | --- |
| 400 | `client_ip_unavailable` | Client address cannot be resolved or parsed | `/me` |
| 404 | `geolocation_not_found` | Provider has no data for an eligible address | both |
| 404 | `route_not_found` | Path matches no route | both (any unmatched path) |
| 405 | `method_not_allowed` | Method not supported; carries an `Allow` header | both |
| 422 | `invalid_ip` | Path value is not a valid IPv4/IPv6 address | `/{ip}` |
| 422 | `non_public_ip` | Valid address, but not a globally reachable unicast address | both |
| 500 | `internal_error` | Unexpected failure | both |
| 502 | `upstream_error` | Provider unreachable or failed | both |
| 502 | `invalid_upstream_response` | Provider answered with an unusable response | both |
| 503 | `provider_rate_limited` | Provider is rate limiting us; pass through `Retry-After` when known | both |
| 504 | `provider_timeout` | Provider did not answer in time | both |

## Behavioural rules

- **Validate before calling the provider.** An invalid or ineligible address is rejected with 422 before any outbound request is made.
- **Parsing.** Take `{ip}` as a plain string and validate it with the standard `ipaddress` module, so the service returns its own `invalid_ip` code instead of FastAPI's default validation error. Reject zone identifiers (`%eth0`), CIDR notation (`/24`) and host names.
- **Eligibility.** Only globally reachable unicast addresses are eligible. Reject private, loopback, link-local, multicast, reserved, unspecified and similar addresses with `non_public_ip` (`ipaddress` `is_global` plus an explicit multicast check). Do the same for the client address in `/me`; a direct local request resolves to loopback and correctly returns 422.
- **Client IP detection (`/me`).** Use the connection's peer address by default. Honour `X-Forwarded-For` / `Forwarded` only when the service is explicitly configured to trust a reverse proxy, because these headers are caller-controlled and spoofable. When trusted, use the entry added by the trusted proxy, not the left-most value blindly.
- **Normalization.** Return the normalized textual form of the address in `ip` (for example compressed, lower-case IPv6) and query the provider with that same form. Cover this with a test.
- **Provider data is untrusted.** Map the provider response into the `Geolocation` model defensively: normalize empty strings to `null`, upper-case `country_code`, enforce the lat/lon and country invariants, and treat a malformed or contradictory response as `invalid_upstream_response`. Treat a "not found" answer from the provider as `geolocation_not_found`.
- **Outbound calls.** Use an async HTTP client (`httpx.AsyncClient`) with explicit connect/read timeouts. Map timeouts to `provider_timeout`, HTTP 429 to `provider_rate_limited` (forwarding `Retry-After` when it is a valid non-negative integer), and other network or 5xx failures to `upstream_error`. No unbounded retries.
- **Stateless and read-only.** No database, no sessions, no write endpoints. Caching, if ever added, must be explicit and must not conflict with `Cache-Control: no-store` on responses.

## Architecture

Keep it small and layered; prefer plain functions and a few focused classes over abstractions.

```text
app/
  main.py          FastAPI app factory, router registration, exception handlers, middleware
  config.py        Settings loaded from environment (pydantic-settings)
  api/             Routers and dependencies (thin: parse input, call service, return model)
  schemas.py       Pydantic models for the HTTP layer: ProblemDetails
  errors.py        HTTP-layer errors carrying status + code + detail; maps geolocation errors by exact type
  geolocation/     Provider-independent core: models.py (Geolocation, IPAddress), ports.py (GeolocationProvider protocol), errors.py (flat, argument-free lookup errors)
  services/        Lookup use case: validate/eligibility, call provider, map result
  providers/       One package per provider, implementing the GeolocationProvider port
    ipwhois/       mapping.py: pure, I/O-free parse_geolocation(bytes, ip); the HTTP client sits in a sibling module
tests/             Mirrors the app layout
```

Principles:

- Routers stay thin; business rules live in the service layer; HTTP details of the third-party API live only in the provider's package (`providers/<name>/`). Mapping from the provider's payload to `Geolocation` is a pure function that never imports `httpx` or web frameworks.
- Put the provider behind a small interface/protocol so tests can substitute a fake and the vendor can be swapped without touching routers or services.
- Use dependency injection (`Depends`) for settings, the HTTP client and the provider so tests can override them.
- Raise typed application errors and convert them to `application/problem+json` in one place. Also register handlers for `RequestValidationError`, unknown `HTTPException` and unhandled `Exception` so that **every** error — including 404 for unknown routes and 405 — uses the problem format and `no-store`.
- Reuse one `httpx.AsyncClient` for the app lifetime (create in lifespan, close on shutdown), not one per request.
- Follow existing patterns once code exists; don't introduce a new abstraction without a concrete need.

## Configuration and secrets

- Configuration comes from environment variables, loaded through a single settings object. Typical settings: provider base URL, provider API key (if any), outbound timeouts, and whether to trust proxy headers.
- A local `.env` file may hold credentials. It is git-ignored. **Never read it back into output, print its values, log them, commit it, or copy it into examples, tests or docs.** Provide a `.env.example` with placeholder values instead when documenting settings.
- Never hard-code API keys or include them in error messages, logs or test fixtures.
- Do not log full provider responses or API keys; logging the requested IP and outcome status is fine.

## Testing

- Use `pytest` with `httpx`/FastAPI `TestClient` (or `httpx.ASGITransport`) for API tests.
- **Tests must never call the real third-party API.** Mock the outbound HTTP layer (for example with `respx` or `httpx.MockTransport`) or override the provider dependency with a fake.
- Cover at least:
  - both endpoints, happy path with a complete and a partial result;
  - IPv4 and IPv6 input, plus normalization of the returned `ip`;
  - `invalid_ip` (garbage, zone ID, CIDR, host name, out-of-range octets) and `non_public_ip` (private, loopback, link-local, multicast, unspecified), asserting that **no provider call is made**;
  - `/me` client IP detection, including loopback → 422, and proxy headers being ignored unless trust is configured;
  - each provider failure mode → the documented status, `code` and (for 503) `Retry-After`;
  - the response invariants (all keys present, lat/lon pairing, country rule) and `Cache-Control: no-store` on success and error responses;
  - unknown route / wrong method → problem-format error.
- Where practical, validate responses against `openapi.yaml` so code and contract cannot drift.
- Add a test for every bug fixed.

## Code style

- Python 3.12+, full type hints, `async def` for I/O paths.
- Pydantic v2 models for all request/response shapes; `response_model` and a `responses=` map on each route so the generated OpenAPI matches `openapi.yaml`.
- Format and lint with `ruff`; type-check with `mypy` or `pyright` if configured in the repo. Run the formatter, linter and tests before declaring work done.
- Keep modules small, names explicit, comments for *why* not *what*. No dead code, no commented-out code.
- Keep unrelated refactors out of a change.

## Working agreements for agents

- Do not invent product behaviour that the requirements or `openapi.yaml` do not define. If something material is ambiguous (for example which third-party provider to use, or proxy trust policy), pick the simplest sensible default, state the assumption, and make it configurable rather than hard-coded.
- Do not weaken or delete tests or contract requirements to make a change pass.
- Run only the checks relevant to the change (the affected tests, then the full test suite before finishing); do not add tooling or dependencies beyond what the project needs.
- Document how to install, configure and run the service in `README.md` (setup, required environment variables, run command, example `curl` calls for both endpoints, how to run tests).
- Do not commit unless asked. Never commit `.env`, credentials or generated runtime artifacts.

# AE-SDLC
@AGENTS_ae-sdlc.md