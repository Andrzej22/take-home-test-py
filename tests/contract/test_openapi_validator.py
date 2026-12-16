"""The contract helper must reject every kind of non-conforming response.

A validator that accepts everything would make the end-to-end evidence
worthless, so each mutation of a known-good response asserts the specific
`openapi-core` error, and the unmodified baselines are asserted to pass.
"""

import json
from collections.abc import Mapping
from typing import Any

import httpx
import pytest
from openapi_contract import (
    ContractValidator,
    DocumentedResponse,
    load_document,
    missing_pairs,
)
from openapi_core import OpenAPI
from openapi_core.contrib.werkzeug import WerkzeugOpenAPIRequest
from openapi_core.templating.paths.exceptions import PathNotFound
from openapi_core.templating.responses.exceptions import ResponseNotFound
from openapi_core.validation.request.exceptions import InvalidParameter
from openapi_core.validation.response.exceptions import (
    DataValidationError,
    HeaderValidationError,
    InvalidData,
    InvalidHeader,
    MissingRequiredHeader,
)
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

BASE = "http://testserver"
ME = "/api/v1/geolocation/me"
BY_IP = "/api/v1/geolocation/8.8.8.8"
UNROUTED = "/nowhere"
JSON = "application/json"
PROBLEM = "application/problem+json"
NO_STORE = {"Cache-Control": "no-store"}

GEOLOCATION: dict[str, Any] = {
    "ip": "8.8.8.8",
    "country": "United States",
    "country_code": "US",
    "region": "California",
    "city": "Mountain View",
    "latitude": 37.386,
    "longitude": -122.0838,
    "timezone": "America/Los_Angeles",
    "isp": "Google LLC",
}
TITLES = {
    400: "Bad Request",
    404: "Not Found",
    405: "Method Not Allowed",
    422: "Unprocessable Content",
    500: "Internal Server Error",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}


def problem(status: int, code: str, /, **changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "type": "about:blank",
        "title": TITLES[status],
        "status": status,
        "detail": "Something happened.",
        "code": code,
    }
    body.update(changes)
    return body


def response(
    status: int,
    body: Any,
    *,
    path: str = BY_IP,
    content_type: str | None = None,
    headers: Mapping[str, str] = NO_STORE,
) -> httpx.Response:
    if content_type is None:
        content_type = JSON if status == 200 else PROBLEM
    return httpx.Response(
        status,
        content=json.dumps(body).encode(),
        headers={"Content-Type": content_type, **headers},
        request=httpx.Request("GET", f"{BASE}{path}"),
    )


def success(path: str = BY_IP, **changes: Any) -> httpx.Response:
    return response(200, {**GEOLOCATION, **changes}, path=path)


@pytest.fixture(scope="module")
def validator() -> ContractValidator:
    return ContractValidator(load_document())


BASELINES = [
    pytest.param(success(), id="200"),
    pytest.param(success(ME), id="200-me"),
    pytest.param(
        success(country=None, region=None, latitude=None, longitude=None),
        id="country-code-only-null-coordinates",
    ),
    pytest.param(success(country_code=None), id="country-only"),
    pytest.param(success(ip="2001:4860:4860::8888"), id="ipv6"),
    pytest.param(
        response(400, problem(400, "client_ip_unavailable"), path=ME), id="400"
    ),
    pytest.param(response(404, problem(404, "geolocation_not_found")), id="404"),
    pytest.param(
        response(
            405,
            problem(405, "method_not_allowed"),
            headers={**NO_STORE, "Allow": "GET"},
        ),
        id="405",
    ),
    pytest.param(
        response(404, problem(404, "route_not_found"), path=UNROUTED),
        id="route-not-found",
    ),
    pytest.param(response(422, problem(422, "invalid_ip")), id="422-invalid-ip"),
    pytest.param(response(422, problem(422, "non_public_ip")), id="422-non-public"),
    pytest.param(response(422, problem(422, "non_public_ip"), path=ME), id="422-me"),
    pytest.param(response(500, problem(500, "internal_error")), id="500"),
    pytest.param(response(502, problem(502, "upstream_error")), id="502"),
    pytest.param(
        response(502, problem(502, "invalid_upstream_response")), id="502-invalid"
    ),
    pytest.param(response(503, problem(503, "provider_rate_limited")), id="503"),
    pytest.param(
        response(
            503,
            problem(503, "provider_rate_limited"),
            headers={**NO_STORE, "Retry-After": "30"},
        ),
        id="503-retry-after",
    ),
    pytest.param(
        response(
            503,
            problem(503, "provider_rate_limited"),
            headers={**NO_STORE, "Retry-After": "0"},
        ),
        id="503-retry-after-zero",
    ),
    pytest.param(response(504, problem(504, "provider_timeout")), id="504"),
    pytest.param(
        response(200, GEOLOCATION, content_type="application/json; charset=utf-8"),
        id="json-with-charset",
    ),
    # The request URL is irrelevant: a malformed one still gets its problem.
    pytest.param(
        response(
            422, problem(422, "invalid_ip"), path="/api/v1/geolocation/8.8.8.0/24"
        ),
        id="cidr",
    ),
]


@pytest.mark.parametrize("candidate", BASELINES)
def test_a_conforming_response_passes(
    validator: ContractValidator, candidate: httpx.Response
) -> None:
    validator.validate(candidate)


def without(document: Mapping[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in document.items() if name != key}


def rejected(label: str, error: type[Exception], candidate: httpx.Response) -> Any:
    return pytest.param(error, candidate, id=label)


RETRY_503 = problem(503, "provider_rate_limited")

MUTATIONS = [
    # --- Geolocation body ---
    *(
        rejected(
            f"missing-{key}", InvalidData, response(200, without(GEOLOCATION, key))
        )
        for key in GEOLOCATION
    ),
    rejected("extra-property", InvalidData, success(extra="x")),
    rejected("latitude-only", InvalidData, success(longitude=None)),
    rejected("longitude-only", InvalidData, success(latitude=None)),
    rejected(
        "no-country-at-all", InvalidData, success(country=None, country_code=None)
    ),
    rejected("string-latitude", InvalidData, success(latitude="37.386")),
    rejected("numeric-region", InvalidData, success(region=12)),
    rejected("lower-case-country-code", InvalidData, success(country_code="us")),
    rejected("latitude-out-of-range", InvalidData, success(latitude=91)),
    rejected("ip-not-an-address", InvalidData, success(ip="not-an-ip")),
    rejected("ip-with-prefix", InvalidData, success(ip="8.8.8.0/24")),
    # --- Problem Details body ---
    rejected(
        "body-status-differs",
        InvalidData,
        response(502, problem(502, "upstream_error", status=500)),
    ),
    rejected(
        "code-of-another-status",
        InvalidData,
        response(502, problem(502, "provider_timeout")),
    ),
    rejected(
        "invalid-ip-on-me-422",
        InvalidData,
        response(422, problem(422, "invalid_ip"), path=ME),
    ),
    rejected(
        "missing-code",
        InvalidData,
        response(502, without(problem(502, "upstream_error"), "code")),
    ),
    rejected(
        "type-not-about-blank",
        InvalidData,
        response(502, problem(502, "upstream_error", type="https://example.com/x")),
    ),
    # --- framework errors ---
    rejected(
        "405-without-allow",
        MissingRequiredHeader,
        response(405, problem(405, "method_not_allowed")),
    ),
    rejected(
        "405-with-route-not-found",
        InvalidData,
        response(
            405, problem(405, "route_not_found"), headers={**NO_STORE, "Allow": "GET"}
        ),
    ),
    rejected(
        "404-route-not-found-with-status-405",
        InvalidData,
        response(404, problem(404, "route_not_found", status=405), path=UNROUTED),
    ),
    rejected(
        "route-not-found-on-the-ip-template",
        InvalidData,
        response(404, problem(404, "route_not_found")),
    ),
    rejected(
        "geolocation-not-found-when-unrouted",
        InvalidData,
        response(404, problem(404, "geolocation_not_found"), path=UNROUTED),
    ),
    rejected(
        "405-with-status-404",
        InvalidData,
        response(
            405,
            problem(405, "method_not_allowed", status=404),
            headers={**NO_STORE, "Allow": "GET"},
        ),
    ),
    # --- transport ---
    rejected(
        "json-instead-of-problem",
        DataValidationError,
        response(502, problem(502, "upstream_error"), content_type=JSON),
    ),
    rejected(
        "problem-media-type-on-200",
        DataValidationError,
        response(200, GEOLOCATION, content_type=PROBLEM),
    ),
    rejected(
        "no-cache-control",
        MissingRequiredHeader,
        response(200, GEOLOCATION, headers={}),
    ),
    rejected(
        "cache-control-max-age",
        InvalidHeader,
        response(200, GEOLOCATION, headers={"Cache-Control": "max-age=1"}),
    ),
    rejected(
        "retry-after-text",
        HeaderValidationError,
        response(503, RETRY_503, headers={**NO_STORE, "Retry-After": "abc"}),
    ),
    rejected(
        "retry-after-negative",
        InvalidHeader,
        response(503, RETRY_503, headers={**NO_STORE, "Retry-After": "-5"}),
    ),
    rejected(
        "undocumented-status",
        ResponseNotFound,
        response(418, problem(502, "upstream_error")),
    ),
    rejected(
        "400-on-the-ip-template",
        ResponseNotFound,
        response(400, problem(400, "client_ip_unavailable")),
    ),
]


@pytest.mark.parametrize(("error", "candidate"), MUTATIONS)
def test_a_non_conforming_response_is_rejected_with_the_specific_error(
    validator: ContractValidator, error: type[Exception], candidate: httpx.Response
) -> None:
    with pytest.raises(error) as raised:
        validator.validate(candidate)

    assert type(raised.value) is error


# --- independence from request validity ---------------------------------------

INVALID_REQUESTS = [
    ("/api/v1/geolocation/8.8.8.0/24", PathNotFound),
    ("/api/v1/geolocation/not-an-ip", InvalidParameter),
]


@pytest.mark.parametrize(("path", "request_error"), INVALID_REQUESTS)
def test_the_problem_for_an_invalid_request_validates_on_its_own(
    validator: ContractValidator, path: str, request_error: type[Exception]
) -> None:
    # Why the helper never validates requests: this request is not valid.
    builder = EnvironBuilder(path=path, base_url=BASE)
    request = WerkzeugOpenAPIRequest(Request(builder.get_environ()))
    with pytest.raises(request_error):
        OpenAPI.from_dict(load_document()).validate_request(request)

    validator.validate(response(422, problem(422, "invalid_ip"), path=path))


# --- completeness arithmetic --------------------------------------------------

ALL: frozenset[DocumentedResponse] = frozenset(
    {("op", 200, None), ("op", 404, "gone"), ("op", 502, "a"), ("op", 502, "b")}
)


def test_a_documented_pair_that_was_never_recorded_is_reported() -> None:
    assert missing_pairs(ALL, ALL - {("op", 502, "b")}) == {("op", 502, "b")}
    assert missing_pairs(ALL, frozenset()) == ALL


def test_nothing_is_missing_when_everything_was_recorded() -> None:
    assert missing_pairs(ALL, ALL | {("other", 418, None)}) == frozenset()


def test_the_documented_matrix_is_derived_from_the_document(
    validator: ContractValidator,
) -> None:
    me, by_ip = "getClientGeolocation", "getGeolocationByIp"
    shared = {
        (200, None),
        (404, "geolocation_not_found"),
        (405, "method_not_allowed"),
        (422, "non_public_ip"),
        (500, "internal_error"),
        (502, "upstream_error"),
        (502, "invalid_upstream_response"),
        (503, "provider_rate_limited"),
        (504, "provider_timeout"),
    }
    expected = {
        *((me, status, code) for status, code in shared),
        (me, 400, "client_ip_unavailable"),
        *((by_ip, status, code) for status, code in shared),
        (by_ip, 422, "invalid_ip"),
        ("<unrouted>", 404, "route_not_found"),
    }

    assert validator.documented() == expected


def test_only_validated_responses_are_recorded() -> None:
    fresh = ContractValidator(load_document())
    fresh.validate(success())
    with pytest.raises(InvalidData):
        fresh.validate(success(ip="nope"))

    assert fresh.recorded == {("getGeolocationByIp", 200, None)}
