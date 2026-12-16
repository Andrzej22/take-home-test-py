# Development Notes

## What was set up

- `uv`-managed project on CPython 3.15.3 (`.python-version`, `requires-python = ">=3.15.3,<3.16"`),
  flat non-distributable layout (`[tool.uv] package = false`). The interpreter was the pyenv-provided
  3.15.3; `uv` used it without downloading anything.
- Runtime dependencies: `fastapi`, `pydantic`, `pydantic-settings`, `httpx`, `uvicorn`, `pyyaml`.
  Dev group: `pytest`, `pytest-asyncio`, `pytest-cov`, `ruff`, `mypy`, `openapi-spec-validator`,
  `openapi-core`, `types-PyYAML`. Everything resolved on 3.15.3 with stable releases only
  (uv 0.11.16, fastapi 0.168.1, starlette 1.10.0). `openapi-core` is installed for later contract tests
  and is not imported yet.
- `app/main.py` provides `load_openapi_schema()` and `create_app()`. The app serves the canonical
  `openapi.yaml` at `/openapi.json` and Swagger UI at `/docs`; ReDoc is disabled. No business routes yet.
- Ruff (E, F, I, B, UP, SIM, RUF), mypy `strict`, and pytest (strict markers/config, branch coverage,
  strict asyncio mode) are configured in `pyproject.toml`.
- Six validation checks (`lock-consistent`, `ruff-lint`, `ruff-format`, `mypy-strict`, `pytest`,
  `openapi-valid`) were registered in `.ae-sdlc/verification.toml` with `[validation] enabled = true`.
  That directory is git-ignored, so this change exists only in the local working copy.
- `uv.lock` is generated and present but not committed.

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
  contract use "Unprocessable Entity". The end-to-end title check accepts both for 422.
- FastAPI 0.168 keeps an included router as one lazily flattened node, so the route-equality test unwraps it
  instead of reading `app.routes` directly.

## GenAI usage

This foundation was prepared and implemented with Claude Code under the ae-sdlc workflow. No human
review of the generated code has taken place yet.
