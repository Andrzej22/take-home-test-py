"""Environment-derived service settings.

Environment only: no `.env` file is read, so results never depend on a
developer's local credentials file.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(frozen=True)

    geo_provider_timeout_seconds: float = Field(default=5.0, gt=0, allow_inf_nan=False)
    """Seconds. Per-phase HTTPX timeout and overall request deadline."""
