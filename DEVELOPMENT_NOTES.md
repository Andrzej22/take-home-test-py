# Development Notes

## What was set up

- `uv`-managed project on CPython 3.15.3 (`.python-version`, `requires-python = ">=3.15.3,<3.16"`),
  flat non-distributable layout (`[tool.uv] package = false`). The interpreter was the pyenv-provided
  3.15.3; `uv` used it without downloading anything.
- Runtime dependencies: `fastapi`, `pydantic`, `pydantic-settings`, `httpx`, `uvicorn`, `pyyaml`.
  Dev group: `pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`, `openapi-spec-validator`,
  `openapi-core`, `types-PyYAML`. Everything resolved on 3.15.3 with stable releases only
  (uv 0.11.16, fastapi 0.168.1, starlette 1.10.0). `openapi-core` validates responses against the contract in `tests/openapi_contract.py`.
- `app/main.py` provides `load_openapi_schema()` and `create_app()`. The app serves the canonical
  `openapi.yaml` at `/openapi.json` and Swagger UI at `/docs`; ReDoc is disabled.
- Ruff (E, F, I, B, UP, SIM, RUF), mypy `strict`, and pytest (strict markers/config, branch coverage,
  strict asyncio mode) are configured in `pyproject.toml`.
- Six validation checks (`lock-consistent`, `ruff-lint`, `ruff-format`, `mypy-strict`, `pytest`,
  `openapi-valid`) were registered in `.ae-sdlc/verification.toml` with `[validation] enabled = true`.
  That directory is git-ignored, so this change exists only in the local working copy.
- `uv.lock` is generated and tracked in git.

## Problems encountered

- **Preassigned OpenAPI schema was ignored.** Setting `app.openapi_schema` alone is not enough with
  FastAPI 0.168.1: `FastAPI.openapi()` regenerates the schema when the stored routes version does not
  match, so `/openapi.json` initially served an empty generated document. The foundation test caught it.
  `create_app()` now returns a small `FastAPI` subclass whose `openapi()` returns the loaded contract
  (it also keeps `openapi_schema` set to it).
- **`TestClient` avoided.** With Starlette 1.10, `fastapi.testclient.TestClient` emits a deprecation
  warning asking for `httpx2`, which is not an approved dependency. Tests use
  `httpx.AsyncClient(transport=httpx.ASGITransport(...))` instead.

## Coverage review

Reviewed after the OpenAPI contract tests (THTP-16) with `pytest`'s `term-missing` report: 1095 tests, `app`
at 100% line and branch coverage (399 statements, 86 branches, 0 missing), so there is no uncovered line or
branch to explain and no test was added for a coverage gap. Coverage measures `app/` only; the contract helper
in `tests/` is not measured, which is why `tests/contract/test_openapi_validator.py` proves that it rejects
non-conforming responses. No threshold is enforced.

Two things came up while adding the checks:

- `HTTPStatus(422).phrase` is "Unprocessable Content" on CPython 3.15 (RFC 9110), while the service and the
  contract used "Unprocessable Entity"; this was corrected in the final review (see below).
- FastAPI 0.168 keeps an included router as one lazily flattened node, so the route-equality test unwraps it
  instead of reading `app.routes` directly.

## Final technical review

The service was reviewed once against `AGENTS.md` and `openapi.yaml`; only what the review proved wrong was changed.

| # | Area | Finding | Resolution |
| --- | --- | --- | --- |
| F-1 | Contract / 422 title | Service, contract examples and tests used `Unprocessable Entity`; `HTTPStatus(422).phrase` is `Unprocessable Content`. | Fixed: all 422 problems now use `Unprocessable Content`. |
| F-2 | Test strength | The end-to-end title check also accepted an allow-listed legacy phrase, which hid F-1. | Fixed: the title must equal `HTTPStatus(status).phrase`. |
| F-3 | Contract vs runtime | The `/me` `non_public_ip` example text differed from the shared runtime detail. | Fixed: example aligned to runtime; a test derived from `openapi.yaml` now compares every problem example with the real response. |
| F-4 | Documentation | README had no configuration section. | Fixed: added. |
| F-5 | Documentation | These notes had stale statements (`uv.lock`, `openapi-core`, "no business routes", 422 title). | Fixed. |
| F-6 | Contract tests | Only responses are validated, not requests; proven independent of request validity. | Kept. |
| F-7 | Provider integration | Timeouts, 429, decoding and status failures map to the documented codes; no retries. | Kept. |
| F-8 | Address eligibility | Validation and eligibility run before any provider call, with the normalized address. | Kept. |
| F-9 | Client IP trust boundary | `/me` uses only the peer address; forwarded headers only through uvicorn's proxy options. | Kept. |
| F-10 | Logging / error exposure | Fixed `detail` strings; no IPs, URLs or tracebacks exposed. | Kept. |
| F-11 | Python and lock consistency | Python 3.15.3 pins and `uv.lock` agree. | Kept. |
| F-12 | Routing edge cases | `{ip:path}` is deliberate. | Kept. |
| F-13 | Framework codes and doc endpoints | `invalid_request` and `http_error` are practically unreachable; `/docs` and `/openapi.json` have no `no-store`. | Kept. |

Remaining limitations:

- **F-7:** a provider answer with `success: false` is always `upstream_error`; the provider message is deliberately never inspected, and behaviour against the live provider was not exercised.
- **F-9:** the proxy-trust guarantee depends on how the operator launches uvicorn (its own default trusts `127.0.0.1`); the README states this and the app cannot enforce it.
- **F-12:** `/api/v1/geolocation/`, `/api/v1/geolocation/me/` and `/api/v1/geolocation/8.8.8.8/x` answer `422 invalid_ip` rather than `404 route_not_found`.
- **F-13:** `invalid_request` (422) and `http_error` are documented only in `info.description`; `/docs` and `/openapi.json` do not carry `Cache-Control: no-store`.

Gate results after the change: `uv lock --check` passes; `ruff check` passes; `ruff format --check` passes
(39 files); `mypy` strict passes (36 files); `openapi-spec-validator openapi.yaml` reports OK; `pytest` reports
1107 passed with `app/` at 100% line and branch coverage (399 statements, 86 branches).

## GenAI usage

This foundation was prepared and implemented with Claude Code under the ae-sdlc workflow. No human
review of the generated code has taken place yet.
