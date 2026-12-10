"""Fetch and check files. Only a file that is required can fail a farmer."""
import base64
import binascii
import hashlib
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..config import Settings
from ..errors import Code

# What the registry's document store accepts (its DOCUMENTS upload profile): JPEG, PNG and
# WebP up to max_image_bytes, PDF up to max_pdf_bytes. GIF, which pula-import_api took, it refuses.
_SIGNATURES = ((b"\xff\xd8\xff", "image/jpeg", "jpg"), (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
               (b"%PDF-", "application/pdf", "pdf"))


class MediaError(Exception):
    def __init__(self, code: Code, detail: str, *, transient: bool = False) -> None:
        super().__init__(detail)
        self.code, self.detail, self.transient = code, detail, transient


@dataclass(frozen=True)
class FileBytes:
    content: bytes
    sha256: str
    mime: str
    extension: str


def redact_url(url: str) -> str:
    """Presigned URLs carry their credential in the query."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def _kind(content: bytes) -> tuple[str, str] | None:
    for signature, mime, extension in _SIGNATURES:
        if content.startswith(signature):
            return mime, extension
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp", "webp"
    return None


def check_file(content: bytes, settings: Settings) -> FileBytes:
    kind = _kind(content)
    if kind is None:
        raise MediaError(Code.MEDIA_INVALID, "not a JPEG, PNG, WebP or PDF")
    mime, extension = kind
    limit = settings.max_pdf_bytes if mime == "application/pdf" else settings.max_image_bytes
    if len(content) > limit:
        raise MediaError(Code.MEDIA_TOO_LARGE, f"{mime} of {len(content)} bytes is over {limit}")
    return FileBytes(content, hashlib.sha256(content).hexdigest(), mime, extension)


def decode_base64(value: str) -> bytes:
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise MediaError(Code.MEDIA_INVALID, "not valid base64") from None


def fetch(url: str, client: httpx.Client, settings: Settings) -> bytes:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme not in settings.media_allowed_schemes or not any(
            host.endswith(suffix) for suffix in settings.media_allowed_host_suffixes):
        raise MediaError(Code.MEDIA_INVALID, f"host {host!r} is not an allowed file source")
    limit = max(settings.max_image_bytes, settings.max_pdf_bytes)
    try:
        with client.stream("GET", url, timeout=settings.media_fetch_timeout_seconds,
                           follow_redirects=False) as response:
            if response.status_code in (401, 403, 404, 410):
                raise MediaError(Code.MEDIA_EXPIRED, f"source answered {response.status_code}")
            if response.status_code != 200:
                raise MediaError(Code.MEDIA_FETCH_FAILED, f"source answered {response.status_code}",
                                 transient=response.status_code >= 500)
            chunks, size = [], 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > limit:
                    raise MediaError(Code.MEDIA_TOO_LARGE, f"over {limit} bytes")
                chunks.append(chunk)
            return b"".join(chunks)
    except httpx.TransportError as error:
        raise MediaError(Code.MEDIA_FETCH_FAILED, type(error).__name__, transient=True) from None


def strip_ref(node: Any, ref: str) -> Any:
    """Remove the fields that point at a file that could not be kept."""
    if isinstance(node, dict):
        return {key: strip_ref(value, ref) for key, value in node.items()
                if not (isinstance(value, dict) and value.get("__media_ref") == ref)}
    if isinstance(node, list):
        return [strip_ref(item, ref) for item in node]
    return node
