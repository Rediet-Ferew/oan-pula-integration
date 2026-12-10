import hmac

from fastapi import HTTPException, Security
from fastapi.security import APIKeyHeader

from ..config import get_settings

# Declared as security schemes so Swagger's Authorize button works.
api_key_header = APIKeyHeader(name="X-Mavuno-Api-Key", scheme_name="Pula API key", auto_error=False)
admin_key_header = APIKeyHeader(name="X-Admin-Api-Key", scheme_name="Admin API key", auto_error=False)


def _matches(given: str | None, expected: str) -> bool:
    return bool(expected) and given is not None and hmac.compare_digest(given.encode(), expected.encode())


def require_api_key(key: str | None = Security(api_key_header)) -> None:
    if not _matches(key, get_settings().api_key.get_secret_value()):
        raise HTTPException(status_code=401, detail="Invalid or missing API key.")


def require_admin_key(key: str | None = Security(admin_key_header)) -> None:
    if not _matches(key, get_settings().admin_api_key.get_secret_value()):
        raise HTTPException(status_code=401, detail="Invalid or missing admin key.")
