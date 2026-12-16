"""Translate an untrusted IPWhois JSON body into a `Geolocation`.

Pure and I/O-free: the HTTP client (status, headers, timeouts) lives elsewhere
and calls `parse_geolocation`. Every outcome is a `Geolocation` or exactly one
of `InvalidUpstreamResponse`, `UpstreamError` or `GeolocationNotFound`.
"""

import math
import re
from ipaddress import ip_address
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    TypeAdapter,
    ValidationError,
)

from app.geolocation.errors import (
    GeolocationNotFound,
    InvalidUpstreamResponse,
    UpstreamError,
)
from app.geolocation.models import Geolocation, IPAddress

# Strict: no coercion of text to number or bool to number. Unknown provider
# fields are dropped so nothing provider-specific can reach the result.
_CONFIG = ConfigDict(strict=True, extra="ignore", allow_inf_nan=False)


def _expect(expected: bool) -> AfterValidator:
    # A Literal[True] field would also accept the JSON number 1, so the strict
    # bool is checked by value instead.
    def check(value: bool) -> bool:
        if value is not expected:
            raise ValueError("unexpected success flag")
        return value

    return AfterValidator(check)


class _Timezone(BaseModel):
    model_config = _CONFIG

    id: str | None = None


class _Connection(BaseModel):
    model_config = _CONFIG

    isp: str | None = None


class _Success(BaseModel):
    model_config = _CONFIG

    success: Annotated[bool, _expect(True)]
    ip: str
    country: str | None = None
    country_code: str | None = None
    region: str | None = None
    city: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    timezone: _Timezone | None = None
    connection: _Connection | None = None


class _Failure(BaseModel):
    model_config = _CONFIG

    success: Annotated[bool, _expect(False)]
    # Required but never inspected or surfaced: provider text must not reach
    # errors or logs.
    message: str
    ip: str | None = None


_ENVELOPE: TypeAdapter[_Success | _Failure] = TypeAdapter(_Success | _Failure)
_COUNTRY_CODE = re.compile(r"[A-Za-z]{2}")


def parse_geolocation(payload: bytes, requested_ip: IPAddress) -> Geolocation:
    """Map a provider body to `Geolocation`.

    Raises only `InvalidUpstreamResponse`, `UpstreamError` or
    `GeolocationNotFound`.
    """
    # The exceptions below are raised outside any `except` block: pydantic's
    # ValidationError embeds the input (provider data and the looked-up IP), so
    # it must not survive on `__context__` either.
    envelope = _validate_envelope(payload)
    if envelope is None:
        raise InvalidUpstreamResponse
    if isinstance(envelope, _Failure):
        raise UpstreamError
    if not _is_requested_ip(envelope.ip, requested_ip):
        raise InvalidUpstreamResponse

    fields = _normalize(envelope)
    if fields is None:
        raise InvalidUpstreamResponse
    if fields["country"] is None and fields["country_code"] is None:
        raise GeolocationNotFound

    geolocation = _build(requested_ip, fields)
    if geolocation is None:
        raise InvalidUpstreamResponse
    return geolocation


def _validate_envelope(payload: bytes) -> _Success | _Failure | None:
    try:
        return _ENVELOPE.validate_json(payload, strict=True)
    except ValueError:  # ValidationError is a ValueError
        return None


def _is_requested_ip(received: str, requested_ip: IPAddress) -> bool:
    try:
        # Address equality, so equivalent IPv6 spellings match. An IPv4 address
        # never equals its IPv4-mapped IPv6 form; the service layer rewrites
        # those before the lookup.
        address = ip_address(received)
    except ValueError:
        return False
    return address == requested_ip


def _text(value: str | None) -> str | None:
    return (value.strip() or None) if value is not None else None


def _country_code(value: str | None) -> str | Literal[False] | None:
    """Return the upper-cased code, None when blank, False when malformed."""
    stripped = _text(value)
    if stripped is None:
        return None
    # ASCII check before upper-casing: the dotless i upper-cases to "I".
    if _COUNTRY_CODE.fullmatch(stripped) is None:
        return False
    return stripped.upper()


def _coordinate(value: float | None, limit: float) -> bool:
    return value is None or (math.isfinite(value) and -limit <= value <= limit)


def _normalize(envelope: _Success) -> dict[str, str | float | None] | None:
    country_code = _country_code(envelope.country_code)
    if country_code is False:
        return None
    if not (
        _coordinate(envelope.latitude, 90) and _coordinate(envelope.longitude, 180)
    ):
        return None

    latitude, longitude = envelope.latitude, envelope.longitude
    if latitude is None or longitude is None:
        # An incomplete pair is the one recoverable malformation.
        latitude = longitude = None

    return {
        "country": _text(envelope.country),
        "country_code": country_code,
        "region": _text(envelope.region),
        "city": _text(envelope.city),
        "latitude": None if latitude is None else float(latitude),
        "longitude": None if longitude is None else float(longitude),
        "timezone": _text(envelope.timezone.id) if envelope.timezone else None,
        "isp": _text(envelope.connection.isp) if envelope.connection else None,
    }


def _build(
    requested_ip: IPAddress, fields: dict[str, str | float | None]
) -> Geolocation | None:
    try:
        return Geolocation.model_validate({"ip": requested_ip, **fields})
    except ValidationError:
        # Last gate: the model's own invariants must surface as one error type.
        return None
