"""Application errors raised by geolocation lookups.

The hierarchy is flat on purpose: the delivery layer maps an error to an HTTP
status and `code` by its exact type, so no error may be a subtype of another.
The errors carry no message argument. Diagnostics travel through exception
chaining (`raise ... from cause`), which keeps provider URLs, response bodies
and API keys out of anything that is rendered to a client.
"""


class GeolocationError(Exception):
    """Base class for every failure a geolocation lookup can surface."""

    _MESSAGE = "Geolocation lookup failed."

    def __init__(self) -> None:
        super().__init__(self._MESSAGE)


class InvalidIpAddress(GeolocationError):
    """The text is not a plain IPv4 or IPv6 address literal."""

    _MESSAGE = "The value is not a valid IP address."


class ClientIpUnavailable(GeolocationError):
    """The address of the calling client cannot be resolved or parsed."""

    _MESSAGE = "The client IP address is unavailable."


class NonPublicIpAddress(GeolocationError):
    """The address is valid but not a globally reachable unicast address."""

    _MESSAGE = "The IP address is not a public address."


class GeolocationNotFound(GeolocationError):
    """The provider has no data for the requested address."""

    _MESSAGE = "No geolocation data is available for the address."


class UpstreamError(GeolocationError):
    """The provider was unreachable or failed."""

    _MESSAGE = "The geolocation provider failed."


class InvalidUpstreamResponse(GeolocationError):
    """The provider answered with a response that cannot be used."""

    _MESSAGE = "The geolocation provider returned an unusable response."


class ProviderRateLimited(GeolocationError):
    """The provider is rate limiting the service."""

    _MESSAGE = "The geolocation provider is rate limiting requests."

    def __init__(self, retry_after: int | None = None) -> None:
        # bool is an int subclass; True would silently mean "retry after 1s".
        if retry_after is not None:
            if isinstance(retry_after, bool) or not isinstance(retry_after, int):
                raise TypeError("retry_after must be an int or None")
            if retry_after < 0:
                raise ValueError("retry_after must not be negative")
        super().__init__()
        self.retry_after = retry_after


class ProviderTimeout(GeolocationError):
    """The provider did not answer in time."""

    _MESSAGE = "The geolocation provider did not answer in time."
