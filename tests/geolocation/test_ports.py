import ast
from ipaddress import IPv4Address
from pathlib import Path
from typing import cast

import pytest

import app.geolocation
from app.geolocation.errors import GeolocationNotFound
from app.geolocation.models import Geolocation, IPAddress
from app.geolocation.ports import GeolocationProvider

PACKAGE_DIR = Path(app.geolocation.__file__).parent
FORBIDDEN = {
    "fastapi",
    "starlette",
    "httpx",
    "pydantic_settings",
    "app.main",
    "app.providers",
}


class FakeProvider:
    async def lookup(self, ip: IPAddress) -> Geolocation:
        return Geolocation(
            ip=ip,
            country="United States",
            country_code="US",
            region=None,
            city=None,
            latitude=None,
            longitude=None,
            timezone=None,
            isp=None,
        )


class NotFoundProvider:
    async def lookup(self, ip: IPAddress) -> Geolocation:
        raise GeolocationNotFound


@pytest.mark.asyncio
async def test_conforming_fake_satisfies_the_port() -> None:
    # The assignment is the conformance check: `mypy --strict` rejects a class
    # whose `lookup` signature differs from the port.
    provider: GeolocationProvider = FakeProvider()
    ip = IPv4Address("8.8.8.8")

    result = await provider.lookup(ip)

    assert isinstance(result, Geolocation)
    assert result.ip == ip


@pytest.mark.asyncio
async def test_failures_surface_as_geolocation_errors() -> None:
    provider: GeolocationProvider = NotFoundProvider()

    with pytest.raises(GeolocationNotFound):
        await provider.lookup(IPv4Address("8.8.8.8"))


def test_port_is_not_runtime_checkable() -> None:
    with pytest.raises(TypeError):
        isinstance(FakeProvider(), cast("type", GeolocationProvider))


def imported_modules(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


@pytest.mark.parametrize("path", sorted(PACKAGE_DIR.glob("*.py")), ids=lambda p: p.name)
def test_geolocation_package_has_no_framework_or_provider_imports(path: Path) -> None:
    for name in imported_modules(path):
        assert not any(
            name == forbidden or name.startswith(f"{forbidden}.")
            for forbidden in FORBIDDEN
        ), f"{path.name} imports {name}"


def test_package_modules_are_the_expected_ones() -> None:
    assert {p.name for p in PACKAGE_DIR.glob("*.py")} == {
        "__init__.py",
        "errors.py",
        "ip_policy.py",
        "models.py",
        "ports.py",
        "service.py",
    }
