"""HTTP adapter for the IPWhois provider.

One `lookup` is one HTTPS request. The body of a 200 response goes to the pure
`parse_geolocation`; every transport or status failure becomes exactly one
`GeolocationError` subclass. The application errors carry no message, so
nothing from HTTPX (its messages embed the URL, hence the IP) is rendered.
"""

import asyncio
import math
import re
from datetime import UTC, datetime
from http import HTTPStatus

import httpx

from app.geolocation.errors import (
    InvalidUpstreamResponse,
    ProviderRateLimited,
    ProviderTimeout,
    UpstreamError,
)
from app.geolocation.models import Geolocation, IPAddress
from app.providers.ipwhois.mapping import parse_geolocation

_BASE_URL = "https://ipwho.is"

_DELTA_SECONDS = re.compile(r"[0-9]+")

_MONTHS = {
    "Jan": 1,
    "Feb": 2,
    "Mar": 3,
    "Apr": 4,
    "May": 5,
    "Jun": 6,
    "Jul": 7,
    "Aug": 8,
    "Sep": 9,
    "Oct": 10,
    "Nov": 11,
    "Dec": 12,
}
_DAY = r"(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)"
_LONG_DAY = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
_MONTH = r"(?P<month>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
_TIME = r"(?P<hour>\d{2}):(?P<minute>\d{2}):(?P<second>\d{2})"
# The three HTTP-date forms of RFC 9110. Only the first two carry a zone, and
# it is always the literal "GMT".
_HTTP_DATES = (
    re.compile(rf"{_DAY}, (?P<day>\d{{2}}) {_MONTH} (?P<year>\d{{4}}) {_TIME} GMT"),
    re.compile(
        rf"{_LONG_DAY}, (?P<day>\d{{2}})-{_MONTH}-(?P<year>\d{{2}}) {_TIME} GMT"
    ),
    re.compile(rf"{_DAY} {_MONTH} (?P<day> \d|\d{{2}}) {_TIME} (?P<year>\d{{4}})"),
)


def _parse_http_date(value: str, now: datetime) -> datetime | None:
    for pattern in _HTTP_DATES:
        match = pattern.fullmatch(value)
        if match is None:
            continue
        year = int(match["year"])
        if len(match["year"]) == 2:
            # RFC 9110: a two-digit year more than 50 years ahead is the past.
            year += 2000
            if year > now.year + 50:
                year -= 100
        try:
            return datetime(
                year,
                _MONTHS[match["month"]],
                int(match["day"]),
                int(match["hour"]),
                int(match["minute"]),
                int(match["second"]),
                tzinfo=UTC,
            )
        except ValueError:
            return None
    return None


def parse_retry_after(value: str | None, now: datetime) -> int | None:
    """Delta-seconds or HTTP-date -> whole seconds; anything else -> None."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if _DELTA_SECONDS.fullmatch(text):
        try:
            return int(text)
        except ValueError:
            # Beyond Python's int/str conversion limit.
            return None
    date = _parse_http_date(text, now)
    if date is None:
        return None
    # Round up so a future date never turns into a shorter wait.
    return max(0, math.ceil((date - now).total_seconds()))


class IpWhoisProvider:
    """Looks up one address through the injected, caller-owned HTTP client."""

    def __init__(self, client: httpx.AsyncClient, timeout_seconds: float = 5.0) -> None:
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and greater than zero")
        self._client = client
        self._timeout_seconds = timeout_seconds
        self._timeout = httpx.Timeout(timeout_seconds)

    async def lookup(self, ip: IPAddress) -> Geolocation:
        # Options are passed per request so a differently configured client
        # cannot enable redirects or drop the timeout. HTTPX timeouts bound each
        # phase only, so one deadline bounds the whole exchange, body included.
        # asyncio.timeout (unlike wait_for) leaves an external cancel as
        # CancelledError; only its own expiry becomes TimeoutError.
        try:
            async with asyncio.timeout(self._timeout_seconds):
                response = await self._client.request(
                    "GET",
                    f"{_BASE_URL}/{ip}",
                    follow_redirects=False,
                    timeout=self._timeout,
                )
        except (httpx.TimeoutException, TimeoutError) as exc:
            raise ProviderTimeout from exc
        except httpx.DecodingError as exc:
            raise InvalidUpstreamResponse from exc
        except httpx.HTTPError as exc:
            raise UpstreamError from exc

        status = response.status_code
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise ProviderRateLimited(
                parse_retry_after(
                    response.headers.get("Retry-After"), datetime.now(UTC)
                )
            )
        if status == HTTPStatus.OK:
            return parse_geolocation(response.content, ip)
        if response.is_success:
            raise InvalidUpstreamResponse
        raise UpstreamError
