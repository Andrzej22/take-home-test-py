"""FastAPI dependencies shared by the routers."""

from fastapi import Request

from app.geolocation.service import GeolocationService


def get_geolocation_service(request: Request) -> GeolocationService:
    # Reads app.state so it works with the real lifespan and with
    # dependency_overrides alike. No lazy creation: the lifespan owns the service.
    service: GeolocationService = request.app.state.geolocation_service
    return service
