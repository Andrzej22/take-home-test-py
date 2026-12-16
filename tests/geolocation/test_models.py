import copy
import json
import math
from ipaddress import IPv4Address, IPv6Address
from typing import Any

import pytest
from openapi_schema_validator import OAS31Validator
from pydantic import ValidationError

from app.geolocation.models import Geolocation
from app.main import load_openapi_schema

FIELDS = [
    "ip",
    "country",
    "country_code",
    "region",
    "city",
    "latitude",
    "longitude",
    "timezone",
    "isp",
]
NULLABLE = FIELDS[1:]


def payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "ip": IPv4Address("8.8.8.8"),
        "country": "United States",
        "country_code": "US",
        "region": "California",
        "city": "Mountain View",
        "latitude": 37.386,
        "longitude": -122.0838,
        "timezone": "America/Los_Angeles",
        "isp": "Google LLC",
    }
    data.update(overrides)
    return data


def json_payload(**overrides: Any) -> str:
    data = payload()
    data["ip"] = "8.8.8.8"
    data.update(overrides)
    return json.dumps(data)


def all_null(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {name: None for name in NULLABLE}
    data["ip"] = IPv4Address("8.8.8.8")
    data.update(overrides)
    return data


def contract() -> dict[str, Any]:
    return load_openapi_schema()


def example(name: str) -> dict[str, Any]:
    value: dict[str, Any] = contract()["components"]["examples"][name]["value"]
    return value


def schema_validator() -> OAS31Validator:
    document = contract()
    schema = copy.deepcopy(document["components"]["schemas"]["Geolocation"])
    schema["$defs"] = {"IpAddress": document["components"]["schemas"]["IpAddress"]}
    schema["properties"]["ip"] = {
        "$ref": "#/$defs/IpAddress",
    }
    return OAS31Validator(schema, format_checker=OAS31Validator.FORMAT_CHECKER)


# AC-1


@pytest.mark.parametrize("name", ["GeolocationComplete", "GeolocationPartial"])
def test_openapi_examples_round_trip(name: str) -> None:
    raw = example(name)

    model = Geolocation.model_validate_json(json.dumps(raw))

    assert json.loads(model.model_dump_json()) == raw


def test_json_output_has_all_keys_in_schema_order() -> None:
    model = Geolocation(**all_null(country="X"))

    assert list(json.loads(model.model_dump_json())) == FIELDS
    assert list(Geolocation.model_fields) == FIELDS
    assert list(model.model_dump(mode="json")) == FIELDS
    assert model.model_dump_json().count("null") == 7


# AC-2


@pytest.mark.parametrize("name", FIELDS)
def test_omitting_any_field_is_rejected(name: str) -> None:
    data = payload()
    del data[name]

    with pytest.raises(ValidationError, match="missing"):
        Geolocation(**data)


def test_ip_none_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Geolocation(**payload(ip=None))


@pytest.mark.parametrize(
    "name", [n for n in NULLABLE if n not in {"country", "country_code"}]
)
def test_each_nullable_field_accepts_explicit_none(name: str) -> None:
    overrides: dict[str, Any] = {name: None}
    if name in {"latitude", "longitude"}:
        overrides = {"latitude": None, "longitude": None}

    assert Geolocation(**payload(**overrides)).model_dump()[name] is None


@pytest.mark.parametrize("name", ["country", "country_code"])
def test_country_fields_accept_none_when_the_other_is_set(name: str) -> None:
    assert Geolocation(**payload(**{name: None})).model_dump()[name] is None


# AC-3


@pytest.mark.parametrize("extra", [{"extra": 1}, {"zip": None}])
def test_extra_property_is_rejected(extra: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="extra"):
        Geolocation(**payload(**extra))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("latitude", "5"),
        ("longitude", "5"),
        ("latitude", True),
        ("longitude", False),
        ("ip", "8.8.8.8"),
        ("ip", "2001:4860:4860::8888"),
        ("country", 5),
    ],
)
def test_values_are_never_coerced(name: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        Geolocation(**payload(**{name: value}))


@pytest.mark.parametrize("raw", ['"5"', "true"])
def test_json_does_not_coerce_numbers(raw: str) -> None:
    body = json_payload().replace("37.386", raw)

    with pytest.raises(ValidationError):
        Geolocation.model_validate_json(body)


# AC-4


@pytest.mark.parametrize(
    ("latitude", "longitude"), [(-90, -180), (90, 180), (-90.0, 180.0), (0, 0)]
)
def test_coordinate_boundaries_are_accepted(latitude: float, longitude: float) -> None:
    model = Geolocation(**payload(latitude=latitude, longitude=longitude))

    assert model.latitude == latitude
    assert model.longitude == longitude


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("latitude", -90.0001),
        ("latitude", 90.0001),
        ("longitude", -180.0001),
        ("longitude", 180.0001),
        ("latitude", 91),
        ("longitude", -181),
    ],
)
def test_coordinates_outside_range_are_rejected(name: str, value: float) -> None:
    with pytest.raises(ValidationError):
        Geolocation(**payload(**{name: value}))


@pytest.mark.parametrize("name", ["latitude", "longitude"])
@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_numbers_are_rejected_in_python(name: str, value: float) -> None:
    with pytest.raises(ValidationError):
        Geolocation(**payload(**{name: value}))


@pytest.mark.parametrize("name", ["latitude", "longitude"])
@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_numbers_are_rejected_in_json(name: str, token: str) -> None:
    body = json.loads(json_payload())
    body[name] = 0
    text = json.dumps(body).replace(f'"{name}": 0', f'"{name}": {token}')

    with pytest.raises(ValidationError):
        Geolocation.model_validate_json(text)


# AC-5


def test_country_code_accepts_upper_case_pair() -> None:
    assert Geolocation(**payload(country_code="US")).country_code == "US"


@pytest.mark.parametrize(
    "value",
    ["us", "Us", "U", "USA", "U1", "", " US", "US ", "US\n", "ÜS", "\uff35\uff33"],
)
def test_country_code_rejects_everything_but_two_ascii_capitals(value: str) -> None:
    with pytest.raises(ValidationError):
        Geolocation(**payload(country_code=value))


# AC-6


def test_country_and_country_code_both_none_is_rejected() -> None:
    with pytest.raises(ValidationError, match="country"):
        Geolocation(**payload(country=None, country_code=None))


# AC-7


@pytest.mark.parametrize(
    "overrides", [{"latitude": None}, {"longitude": None}], ids=["lat", "lon"]
)
def test_coordinates_must_be_paired(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError, match="both"):
        Geolocation(**payload(**overrides))


def test_both_coordinates_none_is_accepted() -> None:
    model = Geolocation(**payload(latitude=None, longitude=None))

    assert model.latitude is None
    assert model.longitude is None


# AC-8


@pytest.mark.parametrize("name", ["country", "region", "city", "timezone", "isp"])
def test_empty_string_is_rejected(name: str) -> None:
    with pytest.raises(ValidationError):
        Geolocation(**payload(**{name: ""}))


def test_whitespace_only_string_passes_like_the_schema() -> None:
    assert Geolocation(**payload(city=" ")).city == " "


# AC-9


@pytest.mark.parametrize("ip", [IPv4Address("8.8.8.8"), IPv6Address("2001:db8::1")])
def test_ip_accepts_address_instances(ip: IPv4Address | IPv6Address) -> None:
    assert Geolocation(**payload(ip=ip)).ip == ip


@pytest.mark.parametrize(
    "text",
    ["8.8.8.8/24", "example.com", " 8.8.8.8", "8.8.8.8 ", "256.1.1.1", "8.8.8", ""],
)
def test_ip_text_rejects_non_addresses(text: str) -> None:
    with pytest.raises(ValidationError):
        Geolocation.model_validate_json(json_payload(ip=text))


def test_ip_rejects_scope_id_built_in_python() -> None:
    with pytest.raises(ValidationError, match="scope"):
        Geolocation(**payload(ip=IPv6Address("fe80::1%eth0")))


def test_ip_rejects_scope_id_parsed_from_json() -> None:
    with pytest.raises(ValidationError, match="scope"):
        Geolocation.model_validate_json(json_payload(ip="fe80::1%eth0"))


@pytest.mark.parametrize(
    "text",
    ["2001:4860:4860:0:0:0:0:8888", "2001:4860:4860::8888", "2001:4860:4860::8888"],
)
def test_ipv6_text_serializes_compressed_and_lower_case(text: str) -> None:
    model = Geolocation.model_validate_json(json_payload(ip=text.upper()))

    assert json.loads(model.model_dump_json())["ip"] == "2001:4860:4860::8888"
    assert model.model_dump(mode="json")["ip"] == "2001:4860:4860::8888"


def test_python_dump_keeps_the_address_object() -> None:
    ip = IPv4Address("8.8.8.8")

    assert Geolocation(**payload(ip=ip)).model_dump()["ip"] is ip


# R-9


@pytest.mark.parametrize(
    "ip", ["10.0.0.1", "127.0.0.1", "::1", "224.0.0.1", "::ffff:8.8.8.8"]
)
def test_model_does_not_check_eligibility_or_rewrite_mapped_addresses(ip: str) -> None:
    model = Geolocation.model_validate_json(json_payload(ip=ip))

    assert json.loads(model.model_dump_json())["ip"] == str(
        IPv6Address(ip) if ":" in ip else IPv4Address(ip)
    )


# AC-10


def test_instances_are_immutable() -> None:
    model = Geolocation(**payload())

    for name in FIELDS:
        with pytest.raises(ValidationError, match="frozen"):
            setattr(model, name, None)


def test_equal_instances_are_equal_and_hash_equal() -> None:
    first, second = Geolocation(**payload()), Geolocation(**payload())

    assert first == second
    assert hash(first) == hash(second)
    assert first != Geolocation(**payload(city="Palo Alto"))
    assert len({first, second}) == 1


# AC-11


@pytest.mark.parametrize(
    "model",
    [
        Geolocation(**payload()),
        Geolocation(**all_null(country="X")),
        Geolocation(**all_null(country_code="US")),
        Geolocation(**payload(ip=IPv6Address("2001:4860:4860::8888"))),
    ],
    ids=["complete", "partial-country", "partial-code", "ipv6"],
)
def test_serialized_instances_validate_against_the_contract(
    model: Geolocation,
) -> None:
    schema_validator().validate(json.loads(model.model_dump_json()))


VALID_BODIES: list[dict[str, Any]] = [
    {},
    {"latitude": -90, "longitude": -180},
    {"latitude": 90.0, "longitude": 180.0},
    {"latitude": None, "longitude": None},
    {"country": None},
    {"country_code": None},
    {"ip": "2001:db8::1"},
]
INVALID_BODIES: list[dict[str, Any]] = [
    {"latitude": 90.5},
    {"latitude": -90.5},
    {"longitude": 180.5},
    {"longitude": -180.5},
    {"latitude": None},
    {"longitude": None},
    {"country": None, "country_code": None},
    {"country_code": "us"},
    {"country_code": "USA"},
    {"country_code": ""},
    {"country": ""},
    {"region": ""},
    {"city": ""},
    {"timezone": ""},
    {"isp": ""},
    {"ip": "8.8.8.8/24"},
    {"ip": "example.com"},
    {"ip": " 8.8.8.8"},
    {"ip": "256.1.1.1"},
    {"extra": 1},
]


def parity_body(overrides: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(json_payload())
    body.update(overrides)
    return body


def model_accepts(body: dict[str, Any]) -> bool:
    try:
        Geolocation.model_validate_json(json.dumps(body))
    except ValidationError:
        return False
    return True


@pytest.mark.parametrize("overrides", VALID_BODIES)
def test_model_and_schema_agree_on_valid_payloads(overrides: dict[str, Any]) -> None:
    body = parity_body(overrides)

    assert schema_validator().is_valid(body)
    assert model_accepts(body)


@pytest.mark.parametrize("overrides", INVALID_BODIES)
def test_model_and_schema_agree_on_invalid_payloads(overrides: dict[str, Any]) -> None:
    body = parity_body(overrides)

    assert not schema_validator().is_valid(body)
    assert not model_accepts(body)


@pytest.mark.parametrize("name", FIELDS)
def test_model_and_schema_agree_on_missing_fields(name: str) -> None:
    body = parity_body({})
    del body[name]

    assert not schema_validator().is_valid(body)
    assert not model_accepts(body)


@pytest.mark.parametrize(
    "overrides",
    [{"ip": "fe80::1%eth0"}, {"country_code": "US\n"}],
    ids=["ipv6-scope-id", "trailing-newline"],
)
def test_model_is_stricter_than_the_schema_validator_in_known_cases(
    overrides: dict[str, Any],
) -> None:
    # The Python validator's `ipv6` format check accepts a scope id and its
    # regex `$` matches before a trailing newline, so the schema may let these
    # through. The contract text forbids both, and the model must reject them.
    assert not model_accepts(parity_body(overrides))
