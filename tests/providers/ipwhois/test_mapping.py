import ast
import copy
import json
import math
import socket
import traceback
from collections.abc import Iterator
from ipaddress import IPv4Address, IPv6Address, ip_address
from pathlib import Path
from typing import Any

import pytest
from openapi_schema_validator import OAS31Validator

from app.geolocation.errors import (
    GeolocationError,
    GeolocationNotFound,
    InvalidUpstreamResponse,
    UpstreamError,
)
from app.geolocation.models import Geolocation, IPAddress
from app.main import load_openapi_schema
from app.providers.ipwhois.mapping import parse_geolocation

V4 = IPv4Address("8.8.8.8")
V6 = IPv6Address("2001:4860:4860::8888")
SECRET = "sk_live_SECRET-MARKER"


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("tests must not open network connections")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    yield


def success(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "ip": "8.8.8.8",
        "success": True,
        "type": "IPv4",
        "continent": "North America",
        "country": "United States",
        "country_code": "US",
        "region": "California",
        "region_code": "CA",
        "city": "San Jose",
        "latitude": 37.3393939,
        "longitude": -121.8949553,
        "flag": {"img": "x", "emoji": "y"},
        "connection": {"asn": 15169, "org": "Org LLC", "isp": "Google LLC"},
        "timezone": {"id": "America/Los_Angeles", "offset": -28800},
    }
    data.update(overrides)
    return data


def failure(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {"ip": "10.0.0.1", "success": False}
    data["message"] = "Reserved range"
    data.update(overrides)
    return {k: v for k, v in data.items() if v is not ...}


def body(data: Any) -> bytes:
    return json.dumps(data).encode()


def parse(data: Any, ip: IPAddress = V4) -> Geolocation:
    return parse_geolocation(data if isinstance(data, bytes) else body(data), ip)


def without(data: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in keys}


def assert_error(
    payload: bytes, expected: type[GeolocationError], ip: IPAddress = V4
) -> GeolocationError:
    with pytest.raises(GeolocationError) as info:
        parse_geolocation(payload, ip)
    error = info.value
    assert type(error) is expected
    assert error.__cause__ is None
    assert error.__context__ is None
    return error


# AC-1, AC-12


def test_complete_ipv4_payload() -> None:
    result = parse(success())

    assert result.model_dump(mode="json") == {
        "ip": "8.8.8.8",
        "country": "United States",
        "country_code": "US",
        "region": "California",
        "city": "San Jose",
        "latitude": 37.3393939,
        "longitude": -121.8949553,
        "timezone": "America/Los_Angeles",
        "isp": "Google LLC",
    }
    assert set(Geolocation.model_fields) == set(result.model_dump())


def test_complete_ipv6_payload() -> None:
    result = parse(success(ip="2001:4860:4860::8888", type="IPv6"), V6)

    assert result.ip == V6
    assert result.isp == "Google LLC"
    assert result.timezone == "America/Los_Angeles"


# AC-2


@pytest.mark.parametrize(
    ("overrides", "field"),
    [
        ({"region": None}, "region"),
        ({"city": None}, "city"),
        ({"timezone": None}, "timezone"),
        ({"timezone": {}}, "timezone"),
        ({"timezone": {"id": None}}, "timezone"),
        ({"connection": None}, "isp"),
        ({"connection": {}}, "isp"),
        ({"connection": {"isp": None}}, "isp"),
    ],
)
def test_partial_payload_nulls_only_the_unknown_value(
    overrides: dict[str, Any], field: str
) -> None:
    expected = parse(success()).model_dump()
    expected[field] = None

    assert parse(success(**overrides)).model_dump() == expected


@pytest.mark.parametrize("missing", ["region", "city", "timezone", "connection"])
def test_missing_members_are_null(missing: str) -> None:
    result = parse(without(success(), missing))

    assert getattr(result, "isp" if missing == "connection" else missing) is None


def test_country_alone_and_country_code_alone() -> None:
    only_name = parse(without(success(), "country_code"))
    only_code = parse(without(success(), "country"))

    assert (only_name.country, only_name.country_code) == ("United States", None)
    assert (only_code.country, only_code.country_code) == (None, "US")
    assert only_code.city == "San Jose"


def test_isp_has_no_fallback_to_connection_org() -> None:
    result = parse(success(connection={"org": "Org LLC"}))

    assert result.isp is None


# AC-3


@pytest.mark.parametrize(
    "spelling",
    [
        "2001:4860:4860::8888",
        "2001:4860:4860:0:0:0:0:8888",
        "2001:4860:4860:0000:0000:0000:0000:8888",
        "2001:4860:4860::0:8888",
        "2001:4860:4860:0::8888",
    ],
)
def test_equivalent_ipv6_spellings_are_accepted(spelling: str) -> None:
    result = parse(success(ip=spelling.upper()), V6)

    assert result.ip is V6
    assert json.loads(result.model_dump_json())["ip"] == "2001:4860:4860::8888"
    assert parse(success(ip=spelling), V6).ip == V6


# AC-4


@pytest.mark.parametrize("field", ["region", "city"])
@pytest.mark.parametrize("blank", [None, "", "   ", "\t\n"])
def test_blank_text_is_null(field: str, blank: str | None) -> None:
    assert getattr(parse(success(**{field: blank})), field) is None


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_country_is_null_when_code_is_present(blank: str) -> None:
    assert parse(success(country=blank)).country is None


@pytest.mark.parametrize("blank", [None, "", "   ", "\t\n"])
def test_blank_nested_text_is_null(blank: str | None) -> None:
    result = parse(success(timezone={"id": blank}, connection={"isp": blank}))

    assert (result.timezone, result.isp) == (None, None)


def test_text_is_stripped_and_inner_whitespace_kept() -> None:
    result = parse(
        success(
            city="  Berlin  ",
            region="\tNew  South Wales\n",
            country=" Great  Britain ",
            timezone={"id": " Europe/Berlin "},
            connection={"isp": "  Deutsche  Telekom "},
        )
    )

    assert result.city == "Berlin"
    assert result.region == "New  South Wales"
    assert result.country == "Great  Britain"
    assert result.timezone == "Europe/Berlin"
    assert result.isp == "Deutsche  Telekom"


# AC-5


@pytest.mark.parametrize("code", ["us", " us ", "US", "Us"])
def test_country_code_is_stripped_and_upper_cased(code: str) -> None:
    assert parse(success(country_code=code)).country_code == "US"


@pytest.mark.parametrize(
    "code", ["USA", "U", "U1", "\u0131", "ÜS", "ß", "1", "U S", 12, True, ["US"], {}]
)
def test_malformed_country_code_is_invalid(code: Any) -> None:
    assert_error(body(success(country_code=code)), InvalidUpstreamResponse)


@pytest.mark.parametrize("blank", [None, "", "  "])
def test_blank_country_code_is_null_when_country_is_present(blank: str | None) -> None:
    result = parse(success(country_code=blank))

    assert result.country_code is None
    assert result.country == "United States"


# AC-6


@pytest.mark.parametrize(
    ("latitude", "longitude"),
    [(90, 180), (-90, -180), (90.0, -180.0), (0, 0), (45, 90)],
)
def test_valid_coordinates_are_kept_as_floats(latitude: Any, longitude: Any) -> None:
    result = parse(success(latitude=latitude, longitude=longitude))

    assert result.latitude == latitude
    assert result.longitude == longitude
    assert isinstance(result.latitude, float)
    assert isinstance(result.longitude, float)


@pytest.mark.parametrize(
    "overrides",
    [
        {"longitude": None},
        {"latitude": None},
        {"longitude": ...},
        {"latitude": ...},
        {"latitude": None, "longitude": None},
        {"latitude": ..., "longitude": ...},
    ],
)
def test_incomplete_coordinate_pair_becomes_null_pair(
    overrides: dict[str, Any],
) -> None:
    data = {k: v for k, v in success(**overrides).items() if v is not ...}
    expected = parse(success()).model_dump()
    expected["latitude"] = expected["longitude"] = None

    assert parse(data).model_dump() == expected


@pytest.mark.parametrize(
    "overrides",
    [
        {"latitude": 90.0001},
        {"latitude": -90.0001},
        {"latitude": 91},
        {"longitude": 180.0001},
        {"longitude": -180.0001},
        {"longitude": 181},
        {"latitude": "37.3"},
        {"longitude": "-121.8"},
        {"latitude": True},
        {"longitude": False},
        {"latitude": []},
        {"longitude": {}},
    ],
)
@pytest.mark.parametrize("other", ["present", "missing", "null"])
def test_invalid_coordinate_is_rejected_whatever_the_other_one_is(
    overrides: dict[str, Any], other: str
) -> None:
    (name,) = overrides
    partner = "longitude" if name == "latitude" else "latitude"
    data = success(**overrides)
    if other == "missing":
        del data[partner]
    elif other == "null":
        data[partner] = None

    assert_error(body(data), InvalidUpstreamResponse)


@pytest.mark.parametrize("literal", ["NaN", "Infinity", "-Infinity", "1e999"])
@pytest.mark.parametrize("name", ["latitude", "longitude"])
def test_non_finite_coordinate_is_rejected(literal: str, name: str) -> None:
    text = json.dumps(success(**{name: 0})).replace(
        f'"{name}": 0', f'"{name}": {literal}'
    )

    assert_error(text.encode(), InvalidUpstreamResponse)


# AC-7


@pytest.mark.parametrize("blank", [None, "", "   ", "\t\n", ...])
def test_missing_country_and_code_is_not_found(blank: Any) -> None:
    data = {
        k: v
        for k, v in success(country=blank, country_code=blank).items()
        if v is not ...
    }

    assert_error(body(data), GeolocationNotFound)


# AC-8


@pytest.mark.parametrize(
    "payload",
    [
        b"",
        b"   ",
        b'{"success": true, "ip": "8.8.',
        b"\xff\xfe\x00",
        b'{"success": true, "ip": "8.8.8.8", "city": "\xff"}',
        b"null",
        b"[]",
        b"[" + body(success()) + b"]",
        b'"text"',
        b"42",
        b"true",
        b"{}",
        b"\xef\xbb\xbf" + body(success()),
    ],
)
def test_unusable_bodies_are_invalid(payload: bytes) -> None:
    assert_error(payload, InvalidUpstreamResponse)


@pytest.mark.parametrize("value", [None, "true", "false", 1, 0, [], {}])
def test_success_must_be_a_json_boolean(value: Any) -> None:
    assert_error(body(success(success=value)), InvalidUpstreamResponse)


def test_missing_success_is_invalid() -> None:
    assert_error(body(without(success(), "success")), InvalidUpstreamResponse)


@pytest.mark.parametrize("value", [None, 8, True, ["8.8.8.8"], {"ip": "8.8.8.8"}])
def test_success_ip_must_be_a_string(value: Any) -> None:
    assert_error(body(success(ip=value)), InvalidUpstreamResponse)


def test_success_ip_is_required() -> None:
    assert_error(body(without(success(), "ip")), InvalidUpstreamResponse)


@pytest.mark.parametrize(
    "overrides",
    [
        {"country": 1},
        {"country": ["US"]},
        {"country_code": 1},
        {"region": True},
        {"region": {}},
        {"city": 3.5},
        {"city": []},
        {"timezone": "America/Los_Angeles"},
        {"timezone": []},
        {"timezone": {"id": 5}},
        {"timezone": {"id": ["x"]}},
        {"connection": []},
        {"connection": "Google"},
        {"connection": {"isp": 7}},
        {"connection": {"isp": True}},
    ],
)
def test_wrong_field_types_are_invalid(overrides: dict[str, Any]) -> None:
    assert_error(body(success(**overrides)), InvalidUpstreamResponse)


# AC-9


@pytest.mark.parametrize(
    "received",
    [
        "8.8.4.4",
        "not-an-ip",
        "8.8.8.8/32",
        "8.8.8.8/24",
        "dns.google",
        " 8.8.8.8",
        "8.8.8.8 ",
        "8.8.8.8\n",
        "",
        "::ffff:8.8.8.8",
        "::ffff:808:808",
        "2001:4860:4860::8888",
        "08.8.8.8",
    ],
)
def test_returned_ip_must_equal_requested_ipv4(received: str) -> None:
    assert_error(body(success(ip=received)), InvalidUpstreamResponse)


@pytest.mark.parametrize(
    "received",
    [
        "2001:4860:4860::8844",
        "2001:4860:4860::8888%eth0",
        "2001:4860:4860::8888%1",
        "2001:4860:4860::8888/128",
        " 2001:4860:4860::8888",
        "[2001:4860:4860::8888]",
        "8.8.8.8",
    ],
)
def test_returned_ip_must_equal_requested_ipv6(received: str) -> None:
    assert_error(body(success(ip=received)), InvalidUpstreamResponse, V6)


def test_scoped_ip_is_stopped_by_the_model_gate() -> None:
    # Eligibility is the caller's job, but a scoped address must still never
    # reach a `Geolocation`.
    scoped = ip_address("fe80::1%eth0")

    assert_error(body(success(ip="fe80::1%eth0")), InvalidUpstreamResponse, scoped)


# AC-10


@pytest.mark.parametrize(
    "payload",
    [
        failure(),
        failure(ip=None),
        failure(ip=...),
        failure(message=""),
        failure(extra={"a": 1}, type="IPv4"),
        failure(message="You've hit the monthly limit"),
        failure(ip="8.8.4.4"),
        failure(ip="garbage"),
    ],
)
def test_provider_failure_is_upstream_error(payload: dict[str, Any]) -> None:
    assert_error(body(payload), UpstreamError)


@pytest.mark.parametrize(
    "overrides",
    [
        {"message": None},
        {"message": ...},
        {"message": 404},
        {"message": ["x"]},
        {"message": {"a": "b"}},
        {"ip": 10},
        {"ip": True},
        {"ip": ["10.0.0.1"]},
        {"ip": {}},
    ],
)
def test_malformed_failure_metadata_is_invalid(overrides: dict[str, Any]) -> None:
    assert_error(body(failure(**overrides)), InvalidUpstreamResponse)


# AC-11


def test_failure_beats_everything_else() -> None:
    data = failure(ip="1.1.1.1", country=None, country_code="USA")

    assert_error(body(data), UpstreamError)


def test_wrong_ip_beats_not_found() -> None:
    data = success(ip="1.1.1.1", country=None, country_code=None)

    assert_error(body(data), InvalidUpstreamResponse)


def test_malformed_country_code_beats_not_found() -> None:
    assert_error(
        body(success(country=None, country_code="USA")), InvalidUpstreamResponse
    )


# AC-13


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            success(
                country=SECRET,
                city=SECRET,
                country_code="USA",
                timezone={"id": SECRET},
                api_key=SECRET,
            ),
            InvalidUpstreamResponse,
        ),
        (success(ip=SECRET), InvalidUpstreamResponse),
        (success(city=SECRET, latitude=SECRET), InvalidUpstreamResponse),
        (success(city=SECRET, success="yes"), InvalidUpstreamResponse),
        (success(ip="1.1.1.1", city=SECRET), InvalidUpstreamResponse),
        (failure(message=SECRET, ip="8.8.8.8", key=SECRET), UpstreamError),
        (failure(message=SECRET, ip=5), InvalidUpstreamResponse),
        (success(country=None, country_code=None, city=SECRET), GeolocationNotFound),
    ],
)
def test_errors_carry_no_provider_text(
    payload: dict[str, Any], expected: type[GeolocationError]
) -> None:
    error = assert_error(body(payload), expected)

    rendered = "".join(
        [
            str(error),
            repr(error),
            *traceback.format_exception(type(error), error, error.__traceback__),
        ]
    )
    for leaked in (SECRET, "8.8.8.8", "United States", "San Jose", "Reserved range"):
        assert leaked not in rendered


# AC-14


def _deeply_nested() -> bytes:
    return (
        b'{"success": true, "ip": "8.8.8.8", "x": ' + b"[" * 5000 + b"]" * 5000 + b"}"
    )


HOSTILE: list[bytes] = [
    _deeply_nested(),
    b"[" * 100_000,
    b'{"a":' * 10_000,
    b'{"success": true, "ip": "8.8.8.8", "latitude": 1' + b"0" * 5000 + b"}",
    b'{"success": true, "ip": "8.8.8.8", "latitude": 1e999999, "longitude": 1}',
    b'{"success": true, "ip": "8.8.8.8", "country": "US", "latitude": -1e-999999}',
    b'{"success": true, "success": false, "ip": "8.8.8.8", "message": "m"}',
    b'{"success": false, "success": true, "ip": "8.8.8.8", "country": "US"}',
    b'{"success": true, "ip": "8.8.8.8", "ip": "1.1.1.1", "country": "US"}',
    b'{"success": true, "ip": "8.8.8.8", "country": "U\x00S"}',
    b'{"success": true, "ip": "8.8.8.8", "country": "U\x01S"}',
    b'{"success": true, "ip": "8.8.8.8\\u0000", "country": "US"}',
    b'{"success": true, "ip": "8.8.8.8", "country": "\\ud800"}',
    b'{"success": true, "ip": "8.8.8.8", "country_code": "\\u0131\\u0131"}',
    b'{"success": true, "ip": "8.8.8.8", "city": "' + b"x" * 1_000_000 + b'"}',
    b"\xef\xbb\xbf{}",
    b"\x00",
    b"{\x00}",
    b"{'success': true}",
    b'{"success": true,}',
    b"NaN",
    b'{"success": NaN}',
    b'{"success": true, "ip": "8.8.8.8", "latitude": NaN}',
    b'{"success": true, "ip": "8.8.8.8", "country": "US", "longitude": Infinity}',
    b'{"success": true, "ip": "8.8.8.8", "timezone": {"id": {"id": {}}}}',
]


@pytest.mark.parametrize("payload", HOSTILE, ids=range(len(HOSTILE)))
def test_hostile_payloads_never_leak_a_raw_exception(payload: bytes) -> None:
    try:
        result = parse_geolocation(payload, V4)
    except GeolocationError as error:
        assert type(error) in {
            GeolocationNotFound,
            UpstreamError,
            InvalidUpstreamResponse,
        }
        assert error.__cause__ is None
    else:
        assert isinstance(result, Geolocation)
        assert result.ip == V4


def test_duplicate_keys_resolve_to_a_single_consistent_outcome() -> None:
    payload = b'{"success": true, "ip": "8.8.8.8", "country": "A", "country": "B"}'

    assert parse_geolocation(payload, V4).country in {"A", "B"}


def test_non_finite_floats_cannot_be_built_from_huge_numbers() -> None:
    payload = body(success(latitude=10**400))

    assert_error(payload, InvalidUpstreamResponse)
    assert math.isfinite(parse(success()).latitude or 0.0)


# AC-15


@pytest.mark.parametrize(
    ("data", "ip"),
    [
        (success(), V4),
        (success(ip="2001:4860:4860::8888".upper(), type="IPv6"), V6),
        (success(region="", city=None, timezone=None, connection=None), V4),
        (success(latitude=None, country=None), V4),
    ],
)
def test_results_validate_against_the_openapi_schema(
    data: dict[str, Any], ip: IPAddress
) -> None:
    document = load_openapi_schema()
    schema = copy.deepcopy(document["components"]["schemas"]["Geolocation"])
    schema["$defs"] = {"IpAddress": document["components"]["schemas"]["IpAddress"]}
    schema["properties"]["ip"] = {"$ref": "#/$defs/IpAddress"}
    validator = OAS31Validator(schema, format_checker=OAS31Validator.FORMAT_CHECKER)

    result = parse(data, ip)

    validator.validate(json.loads(result.model_dump_json()))


# AC-16

FORBIDDEN = {"httpx", "fastapi", "starlette", "pydantic_settings", "app.main"}


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


MAPPING_MODULE = Path(__file__).parents[3] / "app/providers/ipwhois/mapping.py"


def test_provider_modules_do_not_import_http_or_web_frameworks() -> None:
    # Only the pure mapping must stay HTTP-free; the sibling HTTP provider
    # legitimately imports httpx. Reading the file fails if it goes missing.
    for name in _imports(MAPPING_MODULE):
        assert not any(
            name == banned or name.startswith(f"{banned}.") for banned in FORBIDDEN
        ), f"{MAPPING_MODULE.name} imports {name}"
