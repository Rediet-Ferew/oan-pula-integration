"""Gen 2 settings, read from the environment with the prefix MAVUNO_GEN2_.

What the rest of the service already has (its database, API key, broker and update switch)
is taken from there, so those are set once.
"""
from functools import lru_cache
from typing import Any, Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from ..config import get_settings as service_settings

FARMER_REGISTER_ID = "a1a4d25a-1cd4-4356-abac-985a0b3c6bcd"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MAVUNO_GEN2_", extra="ignore")

    # Taken from the service's own settings unless given.
    database_url: str = ""
    api_key: SecretStr = SecretStr("")
    allow_updates: bool = True
    admin_api_key: SecretStr = SecretStr("")
    max_request_bytes: int = 64 * 1024 * 1024

    # Partner API: new farmers, and updates one section per message, as signed DCI messages.
    partner_api_url: str = "http://farmer-registry-partner-api:8000"
    partner_data_model: str = "PULA_TO_FARMER_INTAKE"
    partner_update_data_model: str = "PULA_TO_FARMER_INTAKE"
    sender_id: str = "pula-partner"
    signing_kid: str = ""
    signing_private_key_pem: SecretStr = SecretStr("")

    # The registry's Staff API (Master Data's locations), and its service account.
    staff_api_url: str = "http://farmer-registry-staff-api:8000"
    staff_api_sender: str = "pula-writer"
    staff_api_timeout_seconds: float = 60.0
    staff_api_csrf_cookie: str = "X-CSRF-Token"
    token_url: str = ""
    client_id: str = "pula-writer"
    client_secret: SecretStr = SecretStr("")
    # The registry's database, read only: finding farmers and following what was sent.
    registry_database_url: str = ""
    # The registry's Master Data API: the service sends the location ids it finds there. Left
    # empty, it sends the ids of the ETH-OAN pack.
    master_data_url: str = ""
    farmer_register_id: str = FARMER_REGISTER_ID
    track_interval_seconds: int = 30

    # The Pula approver: a service account that approves what this service sent, new farmers and
    # updates. Off unless asked for, and never on in two services at once.
    # It must not be the account that submits.
    approver_enabled: bool = False
    awe_url: str = "http://awe:8000"
    approver_token_url: str = ""
    approver_client_id: str = "pula-approver"
    approver_client_secret: SecretStr = SecretStr("")

    # Files: the registry's own limits.
    max_image_bytes: int = 5 * 1024 * 1024
    max_pdf_bytes: int = 10 * 1024 * 1024
    media_fetch_timeout_seconds: float = 30.0
    # The worker runs next to the registry, so it fetches only from Pula's storage.
    media_allowed_host_suffixes: list[str] = [".amazonaws.com"]
    # https only. A local test may add "http"; never a deployment.
    media_allowed_schemes: list[str] = ["https"]

    # Worker
    dispatch_interval_seconds: int = 30
    dispatch_batch_size: int = 200
    lease_seconds: int = 600
    max_attempts: int = 8
    backoff_base_seconds: int = 30
    backoff_max_seconds: int = 3600
    head_wait_timeout_days: int = 7

    # Farm GPS: [longitude, latitude] inside Ethiopia. Required on every farmer sent; an
    # additional farmer without its own takes the head's (one household, one farm).
    require_coordinates: bool = True
    # What to do with crops, livestock and inputs when a farmer has no land to hold them.
    no_land_policy: Literal["omit", "reject"] = "omit"
    # What to do with a local-language name that is not in Ge'ez script.
    non_geez_name_policy: Literal["reject", "drop"] = "reject"


def psycopg_url(url: str) -> str:
    """SQLAlchemy's name for the driver this service uses."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


@lru_cache
def get_settings() -> Settings:
    service = service_settings()
    own = Settings()
    shared: dict[str, Any] = {"database_url": own.database_url or service.database_url,
                              "registry_database_url": own.registry_database_url}
    update: dict[str, Any] = {key: psycopg_url(url) for key, url in shared.items()}
    if not own.api_key.get_secret_value():
        update["api_key"] = SecretStr(service.api_key)
    if "allow_updates" not in own.model_fields_set:
        update["allow_updates"] = service.import_allow_updates
    return own.model_copy(update=update)


def missing_settings(settings: Settings) -> list[str]:
    """What must be set before the route can run. Names only, never values."""
    needed = {"DATABASE_URL": settings.database_url,
              "MAVUNO_API_KEY": settings.api_key.get_secret_value(),
              "MAVUNO_GEN2_REGISTRY_DATABASE_URL": settings.registry_database_url,
              "MAVUNO_GEN2_SIGNING_KID": settings.signing_kid,
              "MAVUNO_GEN2_SIGNING_PRIVATE_KEY_PEM": settings.signing_private_key_pem.get_secret_value(),
              "MAVUNO_GEN2_STAFF_API_URL": settings.staff_api_url,
              "MAVUNO_GEN2_TOKEN_URL": settings.token_url,
              "MAVUNO_GEN2_CLIENT_SECRET": settings.client_secret.get_secret_value()}
    return [name for name, value in needed.items() if not value]
