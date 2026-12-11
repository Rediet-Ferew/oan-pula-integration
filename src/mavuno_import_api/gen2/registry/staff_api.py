"""A Staff API client for a Keycloak service account.

The Staff API is the one the registry's own screens use. A service account signs in with its
client id and secret, and sends the CSRF pair (the same random value as a header and a
cookie) that the API asks of every POST. The API answers HTTP 200 even when it refuses, with
the reason in `response_header`.
"""
import threading
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx

from ..config import Settings


class RegistryUnavailable(Exception):
    """A timeout, a 5xx, or an answer that makes no sense. Trying again may help."""


class RegistryAuthError(RegistryUnavailable):
    """The service account was refused or lacks a permission. A deployment fault: the records
    wait and are tried again once it is fixed."""


class RegistryRefused(Exception):
    """The registry read the request and said no. Sending it again cannot help."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


# The registry's codes for a fault of its own rather than of what was sent.
_FAULT_PREFIXES = ("SYS-", "DB-")
_AUTH_PREFIXES = ("AUT", "G2P-AUT", "IAM")


class StaffApi:
    def __init__(self, settings: Settings, client: httpx.Client, base_url: str = "") -> None:
        self.settings, self.client = settings, client
        self.base_url = (base_url or settings.staff_api_url).rstrip("/")
        self._lock = threading.Lock()
        self._token: str | None = None
        self._expires_at = 0.0

    def call(self, path: str, payload: dict[str, Any]) -> Any:
        """POST one request; its response payload."""
        sender = self.settings.staff_api_sender
        return self._send(path, json={
            "request_header": {"sender_app_mnemonic": sender, "sender_app_url": sender,
                               "request_id": str(uuid.uuid4()),
                               "request_timestamp": datetime.now(UTC).isoformat()},
            "request_body": {"request_payload": payload}})

    def upload(self, filename: str, content: bytes, mime: str) -> str:
        """Store one file in the registry. Returns its document id."""
        answer = self._send("/documents/upload_documents", data={"bucket": "documents"},
                            files={"documents": (filename, content, mime)})
        documents = (answer or {}).get("documents") or []
        if not documents or not documents[0].get("document_id"):
            raise RegistryUnavailable("upload_documents: no document id in the answer")
        return str(documents[0]["document_id"])

    def _send(self, path: str, **body: Any) -> Any:
        response = self._post(path, body)
        if response.status_code == 401:
            with self._lock:
                self._token = None
            response = self._post(path, body)
        if response.status_code in (401, 403):
            raise RegistryAuthError(f"{path}: HTTP {response.status_code}")
        try:
            answer = response.json()
        except ValueError:
            raise RegistryUnavailable(f"{path}: HTTP {response.status_code}, not JSON") from None
        header = answer.get("response_header") if isinstance(answer, dict) else None
        if not header:
            if response.status_code == 422:
                raise RegistryRefused("HTTP-422", _problem(answer))
            raise RegistryUnavailable(f"{path}: HTTP {response.status_code}")
        if header.get("response_status") == "ERROR":
            code = str(header.get("response_error_code") or response.status_code)
            message = str(header.get("response_error_message") or "no reason given")
            if code.upper().startswith(_AUTH_PREFIXES):
                raise RegistryAuthError(f"{path}: {code} {message}")
            if code.upper().startswith(_FAULT_PREFIXES):
                raise RegistryUnavailable(f"{path}: {code} {message}")
            raise RegistryRefused(code, message)
        if response.status_code != 200:
            raise RegistryUnavailable(f"{path}: HTTP {response.status_code}")
        return (answer.get("response_body") or {}).get("response_payload")

    def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        csrf = uuid.uuid4().hex
        headers = {"Authorization": f"Bearer {self._bearer()}", "X-CSRF-Token": csrf,
                   "Cookie": f"{self.settings.staff_api_csrf_cookie}={csrf}"}
        try:
            return self.client.post(f"{self.base_url}{path}", headers=headers,
                                    timeout=self.settings.staff_api_timeout_seconds, **body)
        except httpx.HTTPError as error:
            raise RegistryUnavailable(f"{path}: {type(error).__name__}") from None

    def _bearer(self) -> str:
        with self._lock:
            if self._token and time.monotonic() < self._expires_at:
                return self._token
            settings = self.settings
            try:
                response = self.client.post(settings.token_url, timeout=30, data={
                    "grant_type": "client_credentials", "client_id": settings.client_id,
                    "client_secret": settings.client_secret.get_secret_value()})
            except httpx.HTTPError as error:
                raise RegistryUnavailable(f"token: {type(error).__name__}") from None
            if response.status_code in (400, 401, 403):
                raise RegistryAuthError(f"token: HTTP {response.status_code}")
            if response.status_code != 200:
                raise RegistryUnavailable(f"token: HTTP {response.status_code}")
            body = response.json()
            self._token = str(body["access_token"])
            self._expires_at = time.monotonic() + max(float(body.get("expires_in", 60)) - 30, 5)
            return self._token


def _problem(answer: Any) -> str:
    """Where a 422 went wrong, without the values, which are personal data."""
    details = answer.get("detail") if isinstance(answer, dict) else None
    if not isinstance(details, list):
        return "the request was not accepted"
    return "; ".join(f"{'.'.join(str(part) for part in item.get('loc', []))}: {item.get('msg')}"
                     for item in details[:5] if isinstance(item, dict))
