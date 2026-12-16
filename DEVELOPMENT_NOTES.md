# Development Notes

Notes on the final implementation of the IP Geolocation Service, written for the reviewer. Facts here were either
measured while preparing these notes (2026-12-16, tree at `b8a4d2f`) or stated by the author. Anything the author has
not yet confirmed is marked `TODO(author)`.

## Implementation walkthrough

A request travels through these layers (details in [`README.md`](README.md#architecture) and `AGENTS.md`):

1. **`app/api/geolocation.py`**: two thin routes, `/me` declared before `/{ip:path}`. `/{ip:path}` takes the path as a
   plain string so that a CIDR such as `8.8.8.0/24` reaches the service. `/me` passes `request.client.host` (the ASGI
   peer address) and no forwarding header. The routes set `Cache-Control: no-store` and catch nothing.
2. **`GeolocationService`** (`app/geolocation/service.py`): `lookup_by_ip` and `lookup_client` converge on one private
   `_lookup`. An unparsable client address becomes `client_ip_unavailable`.
3. **`ip_policy`** (`app/geolocation/ip_policy.py`): `parse_ip` uses the standard `ipaddress` module and rejects zone
   identifiers; `require_public_ip` unwraps IPv4-mapped IPv6, then requires `is_global` and rejects multicast and IPv6
   site-local addresses. This runs before any outbound request.
4. **Provider port** (`app/geolocation/ports.py`): a small `GeolocationProvider` protocol; the service knows nothing
   about HTTP or IPWhois.
5. **`IpWhoisProvider`** (`app/providers/ipwhois/provider.py`): one shared `httpx.AsyncClient` created in the lifespan,
   explicit connect/read timeouts plus an overall deadline, no retries. Timeouts, HTTP 429 (with `Retry-After`),
   5xx and network errors map to typed, argument-free errors.
6. **`mapping.py`** (`app/providers/ipwhois/mapping.py`): a pure `parse_geolocation` that treats the provider payload as
   untrusted (empty strings to `null`, upper-case `country_code`, lat/lon and country invariants, a contradictory
   answer is `invalid_upstream_response`, a missing country is `geolocation_not_found`, `success: false` is
   `upstream_error`).
7. **`app/errors.py`**: the single place where typed errors, `RequestValidationError`, `HTTPException` and unhandled
   exceptions become RFC 9457 `application/problem+json` with a fixed `detail` per `code` and `no-store`, including
   404 for unknown routes and 405.

`app/main.py` builds the app (`create_app`), wires the service in the lifespan, serves `openapi.yaml` unchanged at
`/openapi.json` and raises the `uvicorn.access`, `httpx` and `httpcore` loggers to WARNING so IP addresses stay out of
the logs.

## Development sequence

The repository has 15 commits, all dated 2026-12-16. Times are commit timestamps (+0200) and are shown only as
evidence of order, not as effort (see [Time spent](#time-spent)).

| # | Commit | Time | Step |
| --- | --- | --- | --- |
| 1 | `a259998` | 04:15 | `docs:` canonical OpenAPI contract first |
| 2 | `f5de7b4` | 04:39 | `chore:` project foundation and quality tooling |
| 3 | `f45e59a` | 05:23 | `feat:` provider contract (port, models) |
| 4 | `9174140` | 05:37 | `feat:` validate and normalize IPWhois responses (`mapping.py`) |
| 5 | `f025df7` | 05:46 | `feat:` async IPWhois HTTP integration |
| 6 | `4bc6326` | 05:55 | `feat:` provider timeout and resource guarantees |
| 7 | `c3b579c` | 06:16 | `feat(geolocation):` IP validation and eligibility policy |
| 8 | `4dd4286` | 06:22 | `feat(geolocation):` application service |
| 9 | `295a67b` | 06:34 | `feat(api):` lifespan and dependency wiring |
| 10 | `5996136` | 06:45 | `feat(api):` centralized Problem Details handling |
| 11 | `627ee82` | 06:55 | `feat(api):` endpoints with safe client IP resolution |
| 12 | `85cc012` | 07:08 | `test(integration):` end-to-end request flows |
| 13 | `fd98f29` | 07:19 | `test(contract):` runtime conformance to the OpenAPI specification |
| 14 | `fdb6c53` | 07:29 | `fix(api):` align HTTP problem details with the contract |
| 15 | `b8a4d2f` | 07:36 | `docs:` README and repository guidance |

The order was contract first, then the provider side, then the provider-independent core, then the HTTP layer, then
end-to-end and contract tests, then the README. These notes were rewritten after commit 15 and are not part of it.

## Time spent

As stated by the author: approximately **3 to 4 hours** in total. No breakdown was given.

## Design decisions

Provenance: `docs/project-memory/decisions/ip-geolocation-service.md` (TD-001..TD-010, a local git-ignored file),
`AGENTS.md` and `openapi.yaml`.

| Decision | Alternatives considered | Trade-off |
| --- | --- | --- |
| **Contract-first OpenAPI 3.1** (TD-001): `openapi.yaml` is hand-written and served unchanged at `/openapi.json`; routes are written by hand. | Generate the schema from FastAPI routes and models. | The YAML and the routes can drift, so `openapi-core` validates every response in `tests/contract/` and `tests/integration/`. Gain: the documentation and the contract are one reviewed artefact. FastAPI's own schema generation had to be overridden (see Challenges). |
| **Layered core with a provider port** (TD-003): routes, `GeolocationService`, `GeolocationProvider` protocol, IPWhois adapter. | A single module with the HTTP call in the route; or a registry and plugin hierarchy. | The baseline decision said no interface hierarchy until a second provider exists; the final code kept a small protocol anyway so tests can substitute a fake and the vendor can be swapped without touching routes. It costs one extra file. |
| **`{ip:path}` with a service-owned `invalid_ip`** | `{ip}` typed as `IPv4Address`/`IPv6Address` (FastAPI would return its own 422 `invalid_request`), or a plain `{ip}` string (a CIDR with `/` would not match and would give a 404). | Every bad input gets the same service error code. Side effect: `/api/v1/geolocation/`, `/me/` and `/8.8.8.8/x` answer `422 invalid_ip` instead of 404 (limitation F-12). |
| **Global-unicast eligibility** (TD-004): `is_global` plus explicit multicast and IPv6 site-local checks, IPv4-mapped IPv6 unwrapped first. | Reject only private ranges; or pass everything to the provider and let it fail. | Stricter and independent of the provider (which answers `Reserved range` with HTTP 200 for reserved addresses). `is_global` varies between Python versions, hence the tests pin boundary addresses and the interpreter is pinned. |
| **Peer-address-only client detection** (TD-007): the app reads `request.client.host`; trust in `X-Forwarded-For` is configured on uvicorn. | Parse `X-Forwarded-For`, `Forwarded` or `X-Real-IP` in the app with a trust setting. | No spoofable header is read by the app and there is no extra setting. The guarantee depends on the operator launching uvicorn correctly (`--no-proxy-headers` when facing clients), which the app cannot enforce (limitation F-9). |
| **RFC 9457 problem details with stable codes** (TD-006). | FastAPI's default `{"detail": ...}` errors. | One error shape for every failure, including framework 404/405, with a machine-readable `code` and a fixed `detail` that never leaks internals. Requires handlers for `RequestValidationError`, `HTTPException` and `Exception`. |
| **`Cache-Control: no-store` on every response** except `/docs` and `/openapi.json`. | Allow caching of lookups. | The answer depends on a caller-supplied or caller-specific address; `no-store` avoids shared caches mixing callers. The two framework routes are left as they are (limitation F-13). |
| **Defensive provider mapping** (TD-005, INV-3): a pure function validates the untrusted payload. | Pass provider fields through. | More code and tests, but a malformed or contradictory answer becomes `invalid_upstream_response` and provider-only fields never leak. |
| **No retries and no caching.** | Retry with backoff; cache results per IP. | Both are out of scope and each would need an explicit policy (cache and `no-store` conflict). Failures surface immediately as `provider_timeout`, `provider_rate_limited` or `upstream_error`. |
| **Stateless, one `httpx.AsyncClient` per lifespan** (TD-008, TD-010). | A client per request; a database or file for results. | No persisted IP addresses and connection reuse; the client closes on shutdown (tested in `tests/test_lifespan.py`). |

## Provider choice: IPWhois versus a local database

**Why IPWhois (`https://ipwho.is`).** On 2026-12-16 the provider was checked live with public documentation addresses
only (`8.8.8.8`, `2001:4860:4860::8888`, `10.0.0.1`, `not-an-ip`; recorded in the baseline decision document):
no API key or account, HTTPS on the free endpoint, IPv4 and IPv6, JSON with every field the service returns. Rejected in
the baseline decision: ip-api.com's free tier (HTTP only according to its public documentation, not re-verified) and
token-gated providers (secrets, out of proportion for this service).

**Against a local database (for example MaxMind GeoLite2 or DB-IP).** These are general trade-offs, not measurements
made in this work.

| | IPWhois free API | Local database |
| --- | --- | --- |
| Setup | No key, no data file, works immediately | Download, licence or account, scheduled updates |
| Latency and availability | One network call per lookup; depends on the provider's uptime | In-process lookup; no network dependency |
| Privacy | Every looked-up address is sent to a third party | Addresses stay inside the service |
| Rate limits | The provider's free-tier quota applies, shared by all callers of one instance | None |
| Operations | Nothing to maintain | Database freshness, storage and update jobs |
| Fields | `isp`, `timezone`, `region`, `city` as the provider supplies them | Depends on the edition |

**What was not verified.** The free-tier limits and terms (the README quotes the provider's published figures: 1,000
requests per day, HTTP 429 with `Retry-After`; they were not independently verified). The rate-limit response was never
observed from the live provider. The automated tests never call the live provider, so their behaviour against it is
covered only by simulation.
The only live call was a single manual lookup of `8.8.8.8` through the service started from a clean clone, run with the
author's permission during the readiness audit (see below).

## Challenges and resolutions

From the existing "Problems encountered" notes, the review and the commit history:

- **422 title.** `HTTPStatus(422).phrase` is `Unprocessable Content` on CPython 3.15 (RFC 9110), while the service and the
  contract said `Unprocessable Entity`. The review fixed both and tightened the end-to-end test so it no longer accepted
  the old phrase (F-1, F-2).
- **Contract example drift.** The `/me` `non_public_ip` example text differed from the runtime `detail`. A test derived
  from `openapi.yaml` now compares every problem example with the real response (F-3).

## AI usage

| Tool | Used for | Source |
| --- | --- | --- |
| Claude Code | Describing the specs and writing the code. | Author's statement. |
| ae-sdlc | A local, git-ignored spec workflow driven by Claude Code (specs, `READY`/`DONE` states, validation checks). The author used it to write the specs in Jira and to implement those specs. It is not part of the repository. | Repository state; author's statement. |

AI-generated versus human:

- **AI-generated:** the implementation, tests, documentation and these notes were produced with Claude Code, from specs
  that Claude Code helped describe.
- **Human review:** the author states that they reviewed all of the code, and also the documentation and the contract. They did not review all of the tests.
- **Human decisions.** The author made the four choices below. The decision table records the alternatives and
  trade-offs; this list is what the author decided.

  - **API format.** A small read-only HTTP JSON API, versioned at `/api/v1`, with two `GET` resources:
    `/geolocation/{ip}` and `/geolocation/me`. The contract is a hand-written OpenAPI 3.1 document
    (`openapi.yaml`), served unchanged. A successful body is `application/json`. Every error, including
    framework 404 and 405, is RFC 9457 `application/problem+json` with a stable `code` (TD-001, TD-006).
  - **Project structure.** Three layers, and tests that mirror them: thin routes in `app/api`, a
    provider-independent core in `app/geolocation` (models, IP policy, service, a small provider port), and
    one vendor package in `app/providers/ipwhois` whose HTTP adapter and pure mapping function stay apart
    (TD-003).
  - **Provider.** The free IPWhois endpoint (`https://ipwho.is`): no API key, HTTPS, IPv4 and IPv6, and the
    fields the service returns. Token-gated providers and a local database were set aside for this take-home.
    The comparison is in [Provider choice](#provider-choice-ipwhois-versus-a-local-database).
  - **Response shape: flat.** The public `Geolocation` document is one object with nine top-level fields.
    IPWhois nests the same facts (`timezone.id`, `connection.isp`, plus ASN, offset and org). The service
    lifts `timezone` and `isp` to strings on the top level and drops the rest of those objects. Every
    property is always present; an unknown value is `null`. The contract therefore does not follow the
    provider's nested shape.

The commits carry no AI co-author trailers; this section is the disclosure.

## Final results

Measured on the final tree (`b8a4d2f`, clean working tree) and again in a fresh clone, with identical results:

| Gate | Command | Result |
| --- | --- | --- |
| Lock | `uv lock --check` | passed (54 packages resolved) |
| Lint | `uv run --locked ruff check .` | passed |
| Format | `uv run --locked ruff format --check .` | passed (39 files already formatted) |
| Types | `uv run --locked mypy` | passed (strict, 36 source files) |
| Tests | `uv run --locked python -m pytest` | **1107 passed**, 0 failed, 0 skipped |
| Contract | `uv run --locked openapi-spec-validator openapi.yaml` | `openapi.yaml: OK` |

Coverage of `app/` (line and branch): 399 statements, 86 branches, 0 missing, **100%**. Coverage measures `app/` only
and no threshold is enforced, so the contract helper in `tests/` is not measured; `tests/contract/test_openapi_validator.py`
proves that it rejects non-conforming responses.

### Clean-checkout audit

In a fresh `git clone` in a temporary directory outside the working tree, following the README literally:
`uv sync --locked` succeeded; the five other gates and the test suite gave the results above; the service started with
`uv run --locked uvicorn app.main:create_app --factory --no-proxy-headers`.

| Check | Result |
| --- | --- |
| `GET /docs` | 200 |
| `GET /openapi.json` | 200; parsed content equals `openapi.yaml` |
| `GET /api/v1/geolocation/10.0.0.1` | 422 `non_public_ip`, `application/problem+json`, `no-store` |
| `GET /api/v1/geolocation/not-an-ip` | 422 `invalid_ip`, `application/problem+json`, `no-store` |
| `GET /api/v1/geolocation/me` (from loopback) | 422 `non_public_ip`, `no-store` |
| `GET /nope` | 404 `route_not_found`, `application/problem+json`, `no-store` |
| `GET /api/v1/geolocation/8.8.8.8` (live, one call, author-approved) | 200, all nine fields, `no-store` |

No README step failed or was misleading. A live `/me` lookup was not executed: a request from the same machine resolves
to loopback and cannot reach the provider. The server process started for the audit was stopped afterwards.

### Git hygiene

Tracked: source, tests, `openapi.yaml`, `pyproject.toml`, `uv.lock`, `.python-version`, `.gitignore`, `README.md`,
`AGENTS.md` and this file. Ignored and absent from every commit: `.env`, `.venv/`, caches, `.coverage`, `.ae-sdlc/`,
`.ae-sdlc-runtime/`, `docs/product/`, `docs/project-memory/`, `docs/ae-sdlc/`, `.claude/`, `.codex/`, `.cursor/`,
`.opencode/`, `.agents/`, `opencode.json`, `AGENTS_ae-sdlc.md`, `ae-sdlc` and `scripts/ae-sdlc/`. A file-name scan of
`git log --all` and a pattern scan of tracked files and all commits found no secret-bearing path or token pattern. The
clone contains none of the ae-sdlc files, and `AGENTS.md` and the README read correctly without them. The `.env` file was
not read. One comment in `tests/providers/ipwhois/test_provider.py` refers to a local tracker id; it is harmless and was
left alone because tests are out of scope for this change.

## Requirement-to-evidence

The original assessment text is not in the repository; FR-001..FR-008 come from the baseline decision document and the
rest from `AGENTS.md` and `openapi.yaml`.

| Requirement | Evidence |
| --- | --- |
| FR-001 lookup of a given IP | `GET /api/v1/geolocation/{ip}` in `app/api/geolocation.py`; `tests/api/test_geolocation_routes.py`, `tests/integration/test_end_to_end.py` |
| FR-002 lookup of the client's IP | `GET /api/v1/geolocation/me`; `request.client.host` only; routes and integration tests, including loopback to 422 and proxy-header handling |
| FR-003 public IPv4 and IPv6 | `app/geolocation/ip_policy.py`; `tests/geolocation/test_ip_policy.py`, IPv6 normalization in the integration tests |
| FR-004 reject invalid and ineligible before the provider | `GeolocationService._lookup`; tests assert no provider call (`tests/geolocation/test_service.py`, route and integration tests) |
| FR-005 same response structure | `Geolocation` in `app/geolocation/models.py`; `tests/geolocation/test_models.py`; contract validation of both endpoints |
| FR-006 consistent errors | `app/errors.py`; `tests/test_problem_responses.py`; every response validated against `openapi.yaml` |
| FR-007 provider failures, timeouts, rate limits | `app/providers/ipwhois/provider.py`; `tests/providers/ipwhois/test_provider.py` and `test_mapping.py` (timeout 504, 429 to 503 with `Retry-After`, 5xx and network errors 502, invalid payload 502) |
| FR-008 interactive docs from the canonical spec | `/docs` and `/openapi.json` in `app/main.py`; `tests/contract/test_openapi_document.py`; verified on the clone |
| Behavioural rules (`AGENTS.md`) | Normalization, `no-store`, defensive mapping and no retries each have tests in the files above |
| Contract | `openapi.yaml`, validated with `openapi-spec-validator` and `openapi-core` |

No behavioural gap was found. The documented deviations are in the limitations below.

## Prioritized future improvements

None of these is implemented.

1. **CI pipeline** running the six gates on every push, so the quality bar does not depend on a developer remembering.
2. **Live contract or smoke tests** against the provider, run on a schedule and not in the main suite, to observe the real
   rate-limit response and catch provider format changes (the tests never call it).
3. **Containerization and deployment configuration** with the correct uvicorn proxy flags baked in, so the F-9 trust
   boundary is not left to the operator.
4. **Observability and metrics** (request counts, provider latency and error rates, without logging IP addresses).
5. **Caching with an explicit policy** (per address, short TTL, plus a resolution of the conflict with `no-store`) to
   cut provider calls and quota use.
6. **Rate limiting of callers**, so one client cannot exhaust the shared provider quota.
7. **Provider failover or a second source**, so one provider outage or quota exhaustion does not take the service down.
8. **A self-hosted database fallback** (GeoLite2 or DB-IP) for privacy and independence from the provider's quota.
9. **Make unmatched sub-paths answer 404** (F-12) and add `no-store` to `/docs` and `/openapi.json` (F-13).

## Known limitations

- **F-7:** a provider answer with `success: false` is always `upstream_error`; the provider message is deliberately never
  inspected, and behaviour against the live provider was not exercised by the automated tests.
- **F-9:** the proxy-trust guarantee depends on how the operator launches uvicorn (its own default trusts `127.0.0.1`);
  the README states this and the app cannot enforce it.
- **F-12:** `/api/v1/geolocation/`, `/api/v1/geolocation/me/` and `/api/v1/geolocation/8.8.8.8/x` answer
  `422 invalid_ip` rather than `404 route_not_found` (re-verified on the final tree).
- **F-13:** `invalid_request` (422) and `http_error` are documented only in `info.description`; `/docs` and
  `/openapi.json` do not carry `Cache-Control: no-store` (re-verified on the final tree).
- **Interpreter:** the project requires CPython 3.15.3 exactly (`>=3.15.3,<3.16`); `is_global` and the 422 phrase depend
  on that version, and uv may download the interpreter.
- **Single provider** with a fixed base URL (a constant, not a setting); no retries, caching or circuit breaking.
- **Free-tier limits and terms were not verified**; the quota is shared by all callers of one instance, and results are
  approximate.
- **No live-provider tests:** the automated suite uses mocks only. The rate-limit response was never observed.
- **Not production-ready:** no authentication, rate limiting, metrics, container or CI configuration.
