from __future__ import annotations

from pathlib import Path
from typing import Any
import base64
import binascii
import hashlib
import logging
import mimetypes
import os
import re
import shutil

from .config import Settings


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
logger = logging.getLogger(__name__)


def cache_land_certificate_for_retry(
    settings: Settings,
    *,
    farmer_id: str | None,
    land_id: str | None,
    certificate: dict[str, Any],
) -> dict[str, Any]:
    if not _local_storage_enabled(settings):
        return certificate

    content = certificate.get("content") or certificate.get("data_base64")
    if not content:
        return certificate

    decoded = _decode_base64(str(content))
    filename = _cached_filename(land_id, certificate)
    farmer_folder = _safe_name(farmer_id or "unknown-farmer")
    relative_path = Path(farmer_folder) / filename
    root = _cache_root(settings)
    root.mkdir(parents=True, exist_ok=True)
    absolute_path = root / relative_path
    _check_local_storage_capacity(
        settings,
        root=root,
        incoming_bytes=len(decoded),
        needed_inodes=1 + (0 if absolute_path.parent.exists() else 1),
    )
    absolute_path.parent.mkdir(parents=True, exist_ok=True)
    absolute_path.write_bytes(decoded)

    cached = dict(certificate)
    cached.pop("content", None)
    cached.pop("data_base64", None)
    cached["content_type"] = _content_type(certificate, filename)
    cached["local_relative_path"] = relative_path.as_posix()
    cached["local_file_size"] = len(decoded)
    cached["local_checksum"] = hashlib.sha256(decoded).hexdigest()
    cached["local_content_type"] = cached["content_type"]
    return cached


def land_certificate_uses_vm_storage(settings: Settings) -> bool:
    return bool(getattr(settings, "land_certificate_vm_storage_enabled", False))


def payload_with_cached_image(settings: Settings, image_payload: dict[str, Any]) -> dict[str, Any]:
    if image_payload.get("content") or image_payload.get("data_base64"):
        return image_payload

    relative_path = image_payload.get("local_relative_path")
    if not relative_path:
        return image_payload

    absolute_path = _resolve_cached_path(settings, str(relative_path))
    decoded = absolute_path.read_bytes()
    payload = dict(image_payload)
    payload["data_base64"] = base64.b64encode(decoded).decode("ascii")
    payload["content_type"] = payload.get("content_type") or payload.get("local_content_type")
    return payload


def cleanup_cached_image(settings: Settings, image_payload: dict[str, Any]) -> None:
    if land_certificate_uses_vm_storage(settings):
        return
    if not _cache_enabled(settings) or getattr(settings, "image_retry_cache_keep_successful", False):
        return
    relative_path = image_payload.get("local_relative_path")
    if not relative_path:
        return
    path = _resolve_cached_path(settings, str(relative_path))
    try:
        path.unlink()
    except FileNotFoundError:
        return
    _remove_empty_parents(path.parent, _cache_root(settings))


def cached_image_available(settings: Settings, image_payload: dict[str, Any]) -> bool:
    relative_path = image_payload.get("local_relative_path")
    if not relative_path:
        return False
    try:
        return _resolve_cached_path(settings, str(relative_path)).is_file()
    except ValueError:
        return False


def _cache_root(settings: Settings) -> Path:
    if land_certificate_uses_vm_storage(settings):
        return Path(
            getattr(settings, "land_certificate_vm_storage_root", "/data/mavuno-land-certificates")
        ).expanduser().resolve()
    return Path(getattr(settings, "image_retry_cache_root", "/data/mavuno-image-retry-cache")).expanduser().resolve()


def _cache_enabled(settings: Settings) -> bool:
    return bool(getattr(settings, "image_retry_cache_enabled", False))


def _local_storage_enabled(settings: Settings) -> bool:
    return _cache_enabled(settings) or land_certificate_uses_vm_storage(settings)


def _check_local_storage_capacity(
    settings: Settings,
    *,
    root: Path,
    incoming_bytes: int,
    needed_inodes: int,
) -> None:
    usage = shutil.disk_usage(root)
    min_free_bytes = max(0, int(getattr(settings, "image_local_storage_min_free_bytes", 1024 * 1024 * 1024)))
    free_after_write = usage.free - incoming_bytes
    if free_after_write < min_free_bytes:
        raise OSError(
            "Insufficient local image storage space: "
            f"root={root}; free_bytes={usage.free}; incoming_bytes={incoming_bytes}; "
            f"min_free_bytes={min_free_bytes}"
        )

    disk_used_percent = (usage.used / usage.total * 100) if usage.total else 0.0
    disk_alert_percent = float(getattr(settings, "image_local_storage_alert_disk_percent", 80.0))
    if disk_used_percent >= disk_alert_percent:
        logger.warning(
            "Local image storage disk usage is high. root=%s used_percent=%.2f alert_percent=%.2f free_bytes=%s",
            root,
            disk_used_percent,
            disk_alert_percent,
            usage.free,
        )

    stats = os.statvfs(root)
    free_inodes = stats.f_favail
    total_inodes = stats.f_files
    min_free_inodes = max(0, int(getattr(settings, "image_local_storage_min_free_inodes", 10000)))
    if free_inodes - needed_inodes < min_free_inodes:
        raise OSError(
            "Insufficient local image storage inodes: "
            f"root={root}; free_inodes={free_inodes}; needed_inodes={needed_inodes}; "
            f"min_free_inodes={min_free_inodes}"
        )

    inode_used_percent = ((total_inodes - free_inodes) / total_inodes * 100) if total_inodes else 0.0
    inode_alert_percent = float(getattr(settings, "image_local_storage_alert_inode_percent", 80.0))
    if inode_used_percent >= inode_alert_percent:
        logger.warning(
            "Local image storage inode usage is high. root=%s used_percent=%.2f alert_percent=%.2f free_inodes=%s",
            root,
            inode_used_percent,
            inode_alert_percent,
            free_inodes,
        )


def _resolve_cached_path(settings: Settings, relative_path: str) -> Path:
    root = _cache_root(settings)
    path = (root / relative_path).resolve()
    if path != root and root not in path.parents:
        raise ValueError(f"Cached image path escapes retry cache root: {relative_path}")
    return path


def _cached_filename(land_id: str | None, certificate: dict[str, Any]) -> str:
    filename = str(certificate.get("filename") or "")
    extension = _extension(filename, str(certificate.get("content_type") or ""))
    stem = _safe_name(land_id or Path(filename).stem or "land_certificate")
    return f"{stem}.{extension}"


def _extension(filename: str, content_type: str) -> str:
    suffix = Path(filename).suffix.lower().lstrip(".")
    if suffix:
        return suffix
    if content_type == "image/webp":
        return "webp"
    guessed = mimetypes.guess_extension(content_type) if content_type else None
    return (guessed or ".bin").lstrip(".")


def _content_type(certificate: dict[str, Any], filename: str) -> str:
    content_type = certificate.get("content_type")
    if content_type and content_type != "application/octet-stream":
        return str(content_type)
    if filename.lower().endswith(".webp"):
        return "image/webp"
    return mimetypes.guess_type(filename)[0] or str(content_type or "application/octet-stream")


def _decode_base64(value: str) -> bytes:
    if value.startswith("data:"):
        _, _, value = value.partition(",")
    try:
        return base64.b64decode(value, validate=True)
    except binascii.Error:
        return base64.b64decode(value)


def _safe_name(value: str) -> str:
    name = _SAFE_NAME_RE.sub("_", value.strip()).strip("._-")
    return name or "unnamed"


def _remove_empty_parents(path: Path, stop_at: Path) -> None:
    stop_at = stop_at.resolve()
    path = path.resolve()
    while path != stop_at and stop_at in path.parents:
        try:
            path.rmdir()
        except OSError:
            return
        path = path.parent
