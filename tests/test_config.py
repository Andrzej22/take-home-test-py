import ast
import inspect
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

import app.config as config_module
from app.config import Settings
from app.providers.ipwhois.provider import IpWhoisProvider

ENV = "GEO_PROVIDER_TIMEOUT_SECONDS"
APP_DIR = Path(config_module.__file__).parent


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    # The developer's shell may define the variable.
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv(ENV.lower(), raising=False)


def test_default_timeout() -> None:
    assert Settings().geo_provider_timeout_seconds == 5.0


@pytest.mark.parametrize(
    ("name", "value", "expected"),
    [
        (ENV, "2.5", 2.5),
        (ENV.lower(), "2.5", 2.5),
        (ENV, "10", 10.0),
        (ENV, "0.001", 0.001),
    ],
)
def test_timeout_from_environment(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, expected: float
) -> None:
    monkeypatch.setenv(name, value)

    assert Settings().geo_provider_timeout_seconds == expected


def test_timeout_from_constructor_keyword() -> None:
    assert Settings(geo_provider_timeout_seconds=1.5).geo_provider_timeout_seconds == (
        1.5
    )


@pytest.mark.parametrize("value", ["0", "-1", "-0.5", "nan", "inf", "-inf", "abc", ""])
def test_invalid_environment_values_are_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(ENV, value)

    with pytest.raises(ValidationError, match="geo_provider_timeout_seconds"):
        Settings()


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf")])
def test_invalid_constructor_values_are_rejected(value: float) -> None:
    with pytest.raises(ValidationError, match="geo_provider_timeout_seconds"):
        Settings(geo_provider_timeout_seconds=value)


def test_settings_are_immutable() -> None:
    settings = Settings()

    with pytest.raises(ValidationError):
        settings.geo_provider_timeout_seconds = 1.0


def test_default_matches_the_provider_default() -> None:
    parameter = inspect.signature(IpWhoisProvider.__init__).parameters[
        "timeout_seconds"
    ]

    assert Settings().geo_provider_timeout_seconds == parameter.default


def _imported_modules(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


def test_config_reads_no_dotenv_file_and_imports_only_pydantic() -> None:
    tree = ast.parse(Path(config_module.__file__).read_text(encoding="utf-8"))

    keywords: list[Any] = [
        keyword.arg
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for keyword in node.keywords
    ]
    assert "env_file" not in keywords
    assert "env_prefix" not in keywords
    roots = {name.split(".")[0] for name in _imported_modules(tree)}
    assert roots <= {"pydantic", "pydantic_settings"}


@pytest.mark.parametrize("package", ["geolocation", "providers"])
def test_core_and_providers_do_not_import_the_settings(package: str) -> None:
    for path in (APP_DIR / package).rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        assert not {
            name
            for name in _imported_modules(tree)
            if name == "app.config" or name.startswith("app.config.")
        }, path
