"""Application service implementing the two geolocation lookup use cases."""

from app.geolocation.errors import ClientIpUnavailable, InvalidIpAddress
from app.geolocation.ip_policy import parse_ip, require_public_ip
from app.geolocation.models import Geolocation, IPAddress
from app.geolocation.ports import GeolocationProvider


class GeolocationService:
    """Validates an address, then asks the provider exactly once.

    Stateless: one instance can be shared by concurrent requests. Provider
    failures, unexpected exceptions and cancellation propagate untouched.
    """

    def __init__(self, provider: GeolocationProvider) -> None:
        self._provider = provider

    async def lookup_by_ip(self, raw_ip: str) -> Geolocation:
        return await self._lookup(parse_ip(raw_ip))

    async def lookup_client(self, client_ip: str | None) -> Geolocation:
        if client_ip is None:
            raise ClientIpUnavailable
        # Narrow on purpose: only the parse step may be reinterpreted. The
        # provider call stays outside the try block.
        try:
            ip = parse_ip(client_ip)
        except InvalidIpAddress as exc:
            raise ClientIpUnavailable from exc
        return await self._lookup(ip)

    async def _lookup(self, ip: IPAddress) -> Geolocation:
        # The provider only ever sees the policy-normalized, eligible address.
        return await self._provider.lookup(require_public_ip(ip))
