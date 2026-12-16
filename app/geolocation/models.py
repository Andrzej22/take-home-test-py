"""Normalized geolocation model mirroring `components.schemas.Geolocation`."""

from ipaddress import IPv4Address, IPv6Address
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

type IPAddress = IPv4Address | IPv6Address

type _Text = Annotated[str | None, Field(min_length=1)]


class Geolocation(BaseModel):
    """Approximate, IP-based location; the last gate for untrusted provider data.

    The model checks data shape only. Eligibility (global unicast) and
    IPv4-mapped IPv6 rewriting belong to the service layer.
    """

    # Strict and forbid-extra make a lax provider adapter fail loudly instead of
    # leaking malformed data to clients.
    model_config = ConfigDict(
        strict=True, frozen=True, extra="forbid", allow_inf_nan=False
    )

    # Serialized as str(address) by Pydantic, so equivalent spellings come out
    # compressed and lower-case.
    ip: IPAddress
    country: _Text
    # Never case-normalized here; upper-casing is the provider mapping's job.
    country_code: Annotated[str | None, Field(pattern=r"^[A-Z]{2}$")]
    region: _Text
    city: _Text
    latitude: Annotated[float | None, Field(ge=-90, le=90)]
    longitude: Annotated[float | None, Field(ge=-180, le=180)]
    timezone: _Text
    isp: _Text

    @field_validator("ip")
    @classmethod
    def _reject_scope_id(cls, value: IPAddress) -> IPAddress:
        # IPv6Address accepts "%eth0" and keeps it in its text form, which the
        # contract forbids.
        if isinstance(value, IPv6Address) and value.scope_id is not None:
            raise ValueError("ip must not carry an IPv6 scope identifier")
        return value

    @model_validator(mode="after")
    def _check_invariants(self) -> Self:
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must both be set or both be null")
        if self.country is None and self.country_code is None:
            raise ValueError("at least one of country and country_code must be set")
        return self
