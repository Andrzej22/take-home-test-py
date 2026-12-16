import pytest

from app.geolocation.errors import (
    ClientIpUnavailable,
    GeolocationError,
    GeolocationNotFound,
    InvalidIpAddress,
    InvalidUpstreamResponse,
    NonPublicIpAddress,
    ProviderRateLimited,
    ProviderTimeout,
    UpstreamError,
)

CONCRETE_ERRORS = [
    InvalidIpAddress,
    ClientIpUnavailable,
    NonPublicIpAddress,
    GeolocationNotFound,
    UpstreamError,
    InvalidUpstreamResponse,
    ProviderRateLimited,
    ProviderTimeout,
]


@pytest.mark.parametrize("error_type", CONCRETE_ERRORS)
def test_concrete_errors_are_caught_as_geolocation_error(
    error_type: type[GeolocationError],
) -> None:
    with pytest.raises(GeolocationError):
        raise error_type()


@pytest.mark.parametrize("error_type", CONCRETE_ERRORS)
def test_hierarchy_is_flat(error_type: type[GeolocationError]) -> None:
    assert error_type.__bases__ == (GeolocationError,)
    for other in CONCRETE_ERRORS:
        if other is not error_type:
            assert not issubclass(error_type, other)


@pytest.mark.parametrize("error_type", [GeolocationError, *CONCRETE_ERRORS])
def test_messages_are_fixed_and_generic(error_type: type[GeolocationError]) -> None:
    error = error_type()

    assert str(error)
    assert error.args == (str(error),)


def test_rate_limited_message_ignores_retry_after() -> None:
    assert str(ProviderRateLimited(30)) == str(ProviderRateLimited())
    assert "30" not in str(ProviderRateLimited(30))


@pytest.mark.parametrize(
    "error_type",
    [
        GeolocationNotFound,
        UpstreamError,
        InvalidIpAddress,
        ClientIpUnavailable,
        NonPublicIpAddress,
    ],
)
def test_errors_accept_no_message_argument(
    error_type: type[GeolocationError],
) -> None:
    with pytest.raises(TypeError):
        # Deliberate misuse: mypy flags the extra argument, the runtime must too.
        error_type("https://provider.example/?key=secret")  # type: ignore[call-arg]


def test_diagnostics_travel_through_chaining() -> None:
    cause = RuntimeError("https://provider.example/?key=secret")

    try:
        try:
            raise cause
        except RuntimeError as exc:
            raise UpstreamError() from exc
    except UpstreamError as error:
        assert error.__cause__ is cause
        assert "secret" not in str(error)


def test_rate_limited_defaults_to_unknown_retry_after() -> None:
    assert ProviderRateLimited().retry_after is None


@pytest.mark.parametrize("seconds", [0, 30])
def test_rate_limited_stores_non_negative_whole_seconds(seconds: int) -> None:
    assert ProviderRateLimited(seconds).retry_after == seconds


def test_rate_limited_rejects_negative_seconds() -> None:
    with pytest.raises(ValueError, match="negative"):
        ProviderRateLimited(-1)


@pytest.mark.parametrize("value", [True, False, 1.5, "30"])
def test_rate_limited_rejects_non_int(value: object) -> None:
    with pytest.raises(TypeError):
        # Deliberate misuse: mypy flags the wrong type, the runtime must too.
        ProviderRateLimited(value)  # type: ignore[arg-type]
