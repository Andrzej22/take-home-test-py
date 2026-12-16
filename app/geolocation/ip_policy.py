"""IP address syntax and eligibility policy applied before any provider call."""

from ipaddress import IPv6Address, ip_address

from app.geolocation.errors import InvalidIpAddress, NonPublicIpAddress
from app.geolocation.models import IPAddress


def parse_ip(value: str) -> IPAddress:
    """Parse a plain IPv4/IPv6 literal; eligibility is checked separately."""
    try:
        ip = ip_address(value)
        # The stdlib accepts "fe80::1%eth0"; the contract treats it as invalid.
        if isinstance(ip, IPv6Address) and ip.scope_id is not None:
            raise ValueError("IPv6 zone identifiers are not supported")
    except ValueError as exc:
        raise InvalidIpAddress() from exc
    return ip


def require_public_ip(ip: IPAddress) -> IPAddress:
    """Return the address to look up, or raise if it is not globally reachable.

    An IPv4-mapped IPv6 address is replaced by its embedded IPv4 address so
    that every rule, and the provider query, use the real destination.
    """
    # Checked before unwrapping: a scoped mapped address must not be unwrapped.
    if isinstance(ip, IPv6Address):
        if ip.scope_id is not None:
            raise NonPublicIpAddress()
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped

    # is_global alone is True for multicast and IPv6 site-local on CPython.
    if not ip.is_global or ip.is_multicast:
        raise NonPublicIpAddress()
    if isinstance(ip, IPv6Address) and ip.is_site_local:
        raise NonPublicIpAddress()
    return ip
