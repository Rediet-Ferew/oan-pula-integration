"""New farmers and updates sent to the registry's Partner API as signed DCI messages.

Contract: farmer-registry docs/pula-intake.md. A resent message id gets the first answer.
"""
import hashlib
import json
import time
from typing import Any

import httpx
import jwt

from ..config import Settings
from .staff_api import RegistryRefused, RegistryUnavailable

LIFETIME_SECONDS = 300  # the most the registry accepts
TIMEOUT_SECONDS = 120


def dci_message(record: dict[str, Any]) -> dict[str, Any]:
    return {"search_response": [{"data": {
        "reg_type": "Farmer", "reg_record_type": "Farmer", "reg_records": [record]}}]}


def signed_envelope(message: dict[str, Any], message_id: str, settings: Settings) -> dict[str, Any]:
    """The message, with an RS256 JWT over its id and its SHA-256."""
    canonical = json.dumps(message, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    now = int(time.time())
    # .env may hold the key on one line, with \\n for its line breaks.
    key = settings.signing_private_key_pem.get_secret_value().replace("\\n", "\n")
    signature = jwt.encode(
        {"iss": settings.sender_id, "iat": now, "exp": now + LIFETIME_SECONDS, "message_id": message_id,
         "body_sha256": hashlib.sha256(canonical).hexdigest()},
        key, algorithm="RS256", headers={"kid": settings.signing_kid})
    return {"signature": signature,
            "header": {"message_id": message_id, "sender_id": settings.sender_id,
                       "signature_algorithm": "RS256"},
            "message": message}


def correlation_id(body: Any) -> str:
    """The registry's id for an accepted message; its reason for any other, raised."""
    if not isinstance(body, dict):
        raise RegistryUnavailable("Partner API: not a JSON object")
    header, message = body.get("response_header") or {}, body.get("message") or {}
    error = next(iter(body.get("errors") or []), None) or message.get("error") or {}
    code, reason = error.get("code"), error.get("message")
    if header.get("response_status") == "ERROR":
        code, reason = header.get("response_error_code") or "UNKNOWN", header.get("response_error_message")
    if code:
        # Only REQ- errors are final; others are retried.
        if str(code).startswith("REQ-"):
            raise RegistryRefused(str(code), str(reason or ""))
        raise RegistryUnavailable(f"Partner API: {code}: {reason}")
    found = message.get("correlation_id") or \
        ((body.get("response_body") or {}).get("response_payload") or {}).get("correlation_id")
    if not found:
        raise RegistryUnavailable("Partner API: no correlation id in the answer")
    return str(found)


class PartnerApi:
    def __init__(self, settings: Settings, client: httpx.Client) -> None:
        self.settings, self.client = settings, client

    def send(self, record: dict[str, Any], message_id: str, *, update: bool = False) -> str:
        """Send one new farmer, or one section of an update. The registry's correlation id."""
        data_model = self.settings.partner_update_data_model if update else self.settings.partner_data_model
        try:
            response = self.client.post(
                self.settings.partner_api_url.rstrip("/") + "/partner/ingest_data",
                params={"data_model": data_model}, timeout=TIMEOUT_SECONDS,
                json=signed_envelope(dci_message(record), message_id, self.settings))
            if response.status_code != 200:
                raise RegistryUnavailable(f"Partner API: HTTP {response.status_code}")
            return correlation_id(response.json())
        except httpx.TransportError as error:
            raise RegistryUnavailable(f"Partner API: {type(error).__name__}") from error
        except ValueError:
            raise RegistryUnavailable("Partner API: not JSON") from None
