"""Delivery layer of the two geolocation lookups: parse input, call the use case.

Business rules (validation, eligibility) live in `GeolocationService`. Errors
are not caught here; `app.errors` renders them as problem responses.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from app.api.dependencies import get_geolocation_service
from app.errors import PROBLEM_MEDIA_TYPE
from app.geolocation.models import Geolocation
from app.geolocation.service import GeolocationService
from app.schemas import ProblemDetails

router = APIRouter(prefix="/api/v1/geolocation", tags=["Geolocation"])

type _Service = Annotated[GeolocationService, Depends(get_geolocation_service)]

_NO_STORE = "no-store"


def _problem(description: str) -> dict[str, Any]:
    return {
        "model": ProblemDetails,
        "description": description,
        "content": {PROBLEM_MEDIA_TYPE: {}},
    }


_PROVIDER_FAILURES: dict[int | str, dict[str, Any]] = {
    404: _problem("No geolocation data is available for the address."),
    500: _problem("Unexpected failure."),
    502: _problem("The provider failed or returned an unusable response."),
    503: _problem("The provider is rate limiting requests."),
    504: _problem("The provider did not answer in time."),
}


@router.get(
    "/me",
    operation_id="getClientGeolocation",
    response_model=Geolocation,
    responses={
        400: _problem("The client IP address could not be determined."),
        422: _problem("The client address is not a public address."),
        **_PROVIDER_FAILURES,
    },
)
async def get_client_geolocation(
    request: Request, response: Response, service: _Service
) -> Geolocation:
    # The peer address only: trust in forwarding headers is decided before the
    # app by the ASGI server, so no header is read here.
    client_ip = request.client.host if request.client is not None else None
    geolocation = await service.lookup_client(client_ip)
    response.headers["Cache-Control"] = _NO_STORE
    return geolocation


# `path` lets a CIDR such as 8.8.8.0/24 reach the service, which answers
# `invalid_ip`, instead of failing route matching with a 404.
@router.get(
    "/{ip:path}",
    operation_id="getGeolocationByIp",
    response_model=Geolocation,
    responses={
        422: _problem("The value is not a valid or public IP address."),
        **_PROVIDER_FAILURES,
    },
)
async def get_geolocation_by_ip(
    ip: str, response: Response, service: _Service
) -> Geolocation:
    geolocation = await service.lookup_by_ip(ip)
    response.headers["Cache-Control"] = _NO_STORE
    return geolocation
