import subprocess
import sys
from ipaddress import IPv4Address, IPv6Address

import pytest

from app.geolocation.errors import InvalidIpAddress, NonPublicIpAddress
from app.geolocation.ip_policy import parse_ip, require_public_ip

PUBLIC = [
    "8.8.8.8",
    "1.1.1.1",
    "2001:4860:4860::8888",
    "2606:4700:4700::1111",
]

INVALID = [
    "",
    " 8.8.8.8",
    "8.8.8.8 ",
    "8.8.8.8\n",
    "\n8.8.8.8",
    "example.com",
    "localhost",
    "8.8.8.8/32",
    "2001:db8::/32",
    "8.8.8.8:80",
    "[::1]",
    "[::1]:80",
    "1.2.3",
    "256.1.1.1",
    "01.2.3.4",
    "٨.٨.٨.٨",
    "fe80::1%eth0",
    "2001:4860:4860::8888%eth0",
    "::ffff:8.8.8.8%1",
]

NON_PUBLIC = [
    # private
    "10.0.0.1",
    "172.16.0.1",
    "192.168.1.1",
    "fc00::1",
    # loopback
    "127.0.0.1",
    "::1",
    # link-local
    "169.254.1.1",
    "fe80::1",
    # unspecified
    "0.0.0.0",
    "::",
    # multicast
    "224.0.0.1",
    "239.255.255.255",
    "ff02::1",
    "ff0e::1",
    # documentation
    "192.0.2.1",
    "198.51.100.1",
    "203.0.113.1",
    "2001:db8::1",
    # CGNAT
    "100.64.0.1",
    "100.127.255.254",
    # reserved / broadcast
    "240.0.0.1",
    "255.255.255.255",
    # IPv6 site-local
    "fec0::1",
    # IPv4-mapped non-public
    "::ffff:10.0.0.1",
    "::ffff:127.0.0.1",
    "::ffff:100.64.0.1",
    "::ffff:224.0.0.1",
]


@pytest.mark.parametrize("text", PUBLIC)
def test_public_addresses_are_accepted_unchanged(text: str) -> None:
    ip = parse_ip(text)

    assert require_public_ip(ip) == ip
    assert str(ip) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2001:4860:4860:0:0:0:0:8888", "2001:4860:4860::8888"),
        ("2606:4700:4700:0000:0000:0000:0000:1111", "2606:4700:4700::1111"),
        ("2001:4860:4860::ABCD", "2001:4860:4860::abcd"),
    ],
)
def test_ipv6_text_is_compressed_and_lower_case(text: str, expected: str) -> None:
    assert str(require_public_ip(parse_ip(text))) == expected


@pytest.mark.parametrize("text", INVALID)
def test_parse_ip_rejects_invalid_input(text: str) -> None:
    with pytest.raises(InvalidIpAddress) as excinfo:
        parse_ip(text)

    assert isinstance(excinfo.value.__cause__, ValueError)
    assert text.strip() not in str(excinfo.value) or not text.strip()


@pytest.mark.parametrize("text", NON_PUBLIC)
def test_parse_ip_does_not_check_eligibility(text: str) -> None:
    assert str(parse_ip(text))


@pytest.mark.parametrize("text", NON_PUBLIC)
def test_require_public_ip_rejects_non_public_addresses(text: str) -> None:
    with pytest.raises(NonPublicIpAddress):
        require_public_ip(parse_ip(text))


@pytest.mark.parametrize("text", ["::ffff:8.8.8.8", "::ffff:808:808"])
def test_ipv4_mapped_public_address_is_unwrapped(text: str) -> None:
    result = require_public_ip(parse_ip(text))

    assert result == IPv4Address("8.8.8.8")
    assert isinstance(result, IPv4Address)


@pytest.mark.parametrize(
    "ip",
    [
        IPv6Address("fe80::1%eth0"),
        IPv6Address("2001:4860:4860::8888%eth0"),
        IPv6Address("::ffff:8.8.8.8%eth0"),
    ],
)
def test_require_public_ip_rejects_scoped_addresses(ip: IPv6Address) -> None:
    with pytest.raises(NonPublicIpAddress):
        require_public_ip(ip)


def test_policy_module_does_not_import_web_or_provider_code() -> None:
    code = (
        "import sys, app.geolocation.ip_policy;"
        "bad = [m for m in sys.modules if m.split('.')[0] in ('fastapi', 'httpx')"
        " or m.startswith('app.providers')];"
        "sys.exit(1 if bad else 0)"
    )

    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
