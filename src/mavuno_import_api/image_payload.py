from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import unquote, urlparse
from urllib.request import Request, urlopen
import base64
import logging
import mimetypes
import re


_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")
_LOG_HTTP_ERROR_BODY_BYTES = 4096
logger = logging.getLogger(__name__)


class ImageProcessingError(ValueError):
    """Raised when an image reference cannot be fetched or converted."""


def enrich_payload_images(
    payload: dict[str, Any],
    *,
    timeout_seconds: int,
    max_bytes: int,
) -> dict[str, Any]:
    enriched = deepcopy(payload)

    for image in enriched.get("survey_images") or []:
        if not isinstance(image, dict) or image.get("data_base64"):
            continue
        url = image.get("url")
        if not url:
            continue
        label = image.get("label") or "survey_image"
        image.update(
            _image_reference_to_base64_with_context(
                url,
                timeout_seconds=timeout_seconds,
                max_bytes=max_bytes,
                image_label=str(label),
                location="survey_images",
            )
        )

    _enrich_farmer_land_images(enriched.get("farmer") or enriched.get("primary_farmer"), timeout_seconds, max_bytes)
    for farmer in enriched.get("additional_farmers") or []:
        _enrich_farmer_land_images(farmer, timeout_seconds, max_bytes)

    return enriched


def remove_existing_land_certificate_images(payload: dict[str, Any], existing_land_ids: set[str]) -> dict[str, Any]:
    if not existing_land_ids:
        return payload

    cleaned = deepcopy(payload)
    _remove_farmer_existing_land_certificate_images(cleaned.get("farmer") or cleaned.get("primary_farmer"), existing_land_ids)
    for farmer in cleaned.get("additional_farmers") or []:
        _remove_farmer_existing_land_certificate_images(farmer, existing_land_ids)
    _remove_legacy_existing_land_certificate_images(cleaned, existing_land_ids)
    for farmer in cleaned.get("additional_farmers") or []:
        _remove_legacy_existing_land_certificate_images(farmer, existing_land_ids)
    return cleaned


def _remove_farmer_existing_land_certificate_images(farmer: Any, existing_land_ids: set[str]) -> None:
    if not isinstance(farmer, dict):
        return
    production = farmer.get("production") or {}
    for land in production.get("land_information") or []:
        if not isinstance(land, dict):
            continue
        land_id = land.get("land_id")
        if land_id in existing_land_ids:
            land.pop("land_certificate_image", None)


def _remove_legacy_existing_land_certificate_images(payload: dict[str, Any], existing_land_ids: set[str]) -> None:
    for land in payload.get("land_information_ids") or []:
        if not isinstance(land, dict):
            continue
        land_id = land.get("land_id") or land.get("hh_member_land_id")
        if land_id in existing_land_ids:
            land.pop("land_certificate", None)
            land.pop("hh_member_land_certificate", None)


def _enrich_farmer_land_images(farmer: Any, timeout_seconds: int, max_bytes: int) -> None:
    if not isinstance(farmer, dict):
        return
    production = farmer.get("production") or {}
    for land in production.get("land_information") or []:
        if not isinstance(land, dict):
            continue
        certificate = land.get("land_certificate_image")
        if isinstance(certificate, dict):
            url = certificate.get("url")
            if url and not certificate.get("data_base64"):
                certificate.update(
                    _image_reference_to_base64_with_context(
                        url,
                        timeout_seconds=timeout_seconds,
                        max_bytes=max_bytes,
                        image_label="land_certificate",
                        location="farmer.production.land_information",
                        land_id=land.get("land_id"),
                    )
                )
        elif certificate:
            land["land_certificate_image"] = _image_reference_to_base64_with_context(
                certificate,
                timeout_seconds=timeout_seconds,
                max_bytes=max_bytes,
                image_label="land_certificate",
                location="farmer.production.land_information",
                land_id=land.get("land_id"),
            )


def _image_reference_to_base64_with_context(
    reference: str,
    *,
    timeout_seconds: int,
    max_bytes: int,
    image_label: str,
    location: str,
    land_id: Any = None,
) -> dict[str, str]:
    try:
        return _image_reference_to_base64(reference, timeout_seconds=timeout_seconds, max_bytes=max_bytes)
    except ImageProcessingError:
        raise
    except Exception as exc:
        message = _format_image_error(
            stage="fetch",
            image_label=image_label,
            location=location,
            reference=reference,
            land_id=land_id,
            cause=exc,
        )
        logger.exception(message)
        raise ImageProcessingError(message) from exc


def _image_reference_to_base64(reference: str, *, timeout_seconds: int, max_bytes: int) -> dict[str, str]:
    if reference.startswith("data:"):
        return _data_url_to_image_payload(reference)

    parsed = urlparse(reference)
    if parsed.scheme in {"", "file"} or _WINDOWS_DRIVE_RE.match(reference):
        return _file_reference_to_base64(reference, max_bytes=max_bytes)

    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported image URL scheme: {parsed.scheme or 'missing'}")

    request = Request(reference, headers={"User-Agent": "mavuno-import-api/0.1"})
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ValueError(f"Image exceeds maximum size of {max_bytes} bytes: {reference}")
            content_type = response.headers.get_content_type() or _guess_content_type(parsed.path)
    except HTTPError as exc:
        _log_http_error(reference, exc)
        raise

    return {
        "url": reference,
        "filename": _filename_from_url(reference),
        "content_type": content_type,
        "data_base64": base64.b64encode(body).decode("ascii"),
    }


def _format_image_error(
    *,
    stage: str,
    image_label: str,
    location: str,
    reference: Any,
    cause: Exception,
    land_id: Any = None,
) -> str:
    parts = [
        f"Image processing failed during {stage}",
        f"label={image_label}",
        f"location={location}",
    ]
    if land_id:
        parts.append(f"land_id={land_id}")
    parts.append(f"source={_safe_reference(reference)}")
    parts.append(f"reason={cause}")
    return "; ".join(parts)


def _safe_reference(reference: Any) -> str:
    text = str(reference)
    if text.startswith("data:"):
        header = text.split(",", 1)[0]
        return f"{header},<base64 omitted>"
    if len(text) > 300:
        return f"{text[:300]}...<truncated>"
    return text


def _log_http_error(reference: str, exc: HTTPError) -> None:
    body = exc.read(_LOG_HTTP_ERROR_BODY_BYTES + 1)
    truncated = len(body) > _LOG_HTTP_ERROR_BODY_BYTES
    body = body[:_LOG_HTTP_ERROR_BODY_BYTES]
    text = body.decode("utf-8", errors="replace")
    if truncated:
        text = f"{text}\n...<truncated after {_LOG_HTTP_ERROR_BODY_BYTES} bytes>"
    logger.error(
        "Image fetch failed. url=%s status=%s reason=%s response_headers=%s response_body=%s",
        reference,
        exc.code,
        exc.reason,
        dict(exc.headers.items()),
        text,
    )


def _file_reference_to_base64(reference: str, *, max_bytes: int) -> dict[str, str]:
    parsed = urlparse(reference)
    path = Path(unquote(parsed.path if parsed.scheme == "file" else reference))
    if not path.is_absolute():
        path = Path.cwd() / path
    body = path.read_bytes()
    if len(body) > max_bytes:
        raise ValueError(f"Image exceeds maximum size of {max_bytes} bytes: {reference}")
    return {
        "url": reference,
        "filename": path.name,
        "content_type": _guess_content_type(path.name),
        "data_base64": base64.b64encode(body).decode("ascii"),
    }


def _data_url_to_image_payload(reference: str) -> dict[str, str]:
    header, separator, data = reference.partition(",")
    if not separator:
        raise ValueError("Invalid data URL for image payload.")
    content_type = header[5:].split(";", 1)[0] or "application/octet-stream"
    if ";base64" not in header:
        data = base64.b64encode(unquote(data).encode("utf-8")).decode("ascii")
    return {
        "url": reference,
        "filename": f"image.{_extension_from_content_type(content_type)}",
        "content_type": content_type,
        "data_base64": data,
    }


def _filename_from_url(reference: str) -> str:
    parsed = urlparse(reference)
    filename = unquote(parsed.path.rsplit("/", 1)[-1])
    return filename or f"image.{_extension_from_content_type(_guess_content_type(parsed.path))}"


def _guess_content_type(path: str) -> str:
    return mimetypes.guess_type(path)[0] or "application/octet-stream"


def _extension_from_content_type(content_type: str) -> str:
    extension = mimetypes.guess_extension(content_type) or ".bin"
    return extension.lstrip(".")
