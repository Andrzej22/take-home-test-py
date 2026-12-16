"""The port through which the service reaches a geolocation provider."""

from typing import Protocol

from app.geolocation.models import Geolocation, IPAddress


class GeolocationProvider(Protocol):
    """Looks up the geolocation of one IP address.

    The caller has already validated that `ip` is eligible for a lookup. The
    returned `Geolocation.ip` equals the requested address. Failures surface
    only as `GeolocationError` subclasses: no provider, HTTPX or other raw
    exception may escape an implementation.
    """

    async def lookup(self, ip: IPAddress) -> Geolocation: ...
