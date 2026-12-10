from dataclasses import dataclass
from functools import lru_cache
import os
import re


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    return int(value)


def _env_name_set(name: str) -> frozenset[str]:
    value = os.getenv(name) or ""
    return frozenset(part.strip().lower() for part in re.split(r"[,;]", value) if part.strip())


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    return float(value)


@dataclass(frozen=True)
class Settings:
    mavuno_import_xmlid: str
    mavuno_api_host: str
    mavuno_api_port: int
    log_level: str
    reload: bool
    api_key: str
    auth_required: bool
    import_write_target: str
    import_allow_updates: bool
    import_update_fields: str
    import_retry_enabled: bool
    import_max_retries: int
    import_retry_backoff_seconds: int
    import_retry_backoff_max_seconds: int
    cleanup_enabled: bool
    cleanup_retention_days: int
    cleanup_limit: int
    async_import_enabled: bool
    celery_broker_url: str
    celery_result_backend: str
    image_fetch_enabled: bool
    image_fetch_timeout_seconds: int
    image_fetch_max_bytes: int
    image_retry_cache_enabled: bool
    image_retry_cache_root: str
    image_retry_cache_keep_successful: bool
    land_certificate_vm_storage_enabled: bool
    land_certificate_vm_storage_root: str
    image_local_storage_min_free_bytes: int
    image_local_storage_min_free_inodes: int
    image_local_storage_alert_disk_percent: float
    image_local_storage_alert_inode_percent: float
    intake_enabled: bool
    intake_table: str
    database_url: str
    odoo_database_url: str
    database_table: str
    database_create_tables: bool
    odoo_url: str
    odoo_db: str
    odoo_username: str
    odoo_password: str
    storage_file_direct_write_enabled: bool
    odoo_filestore_root: str
    relaxed_validations: frozenset[str] = frozenset()

    @property
    def database_configured(self) -> bool:
        return bool(self.database_url)

    @property
    def odoo_database_configured(self) -> bool:
        return bool(self.odoo_database_url)

    @property
    def odoo_rpc_configured(self) -> bool:
        return bool(self.odoo_url and self.odoo_db and self.odoo_username and self.odoo_password)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    database_url = os.getenv("DATABASE_URL", "")
    if not database_url and os.getenv("DATABASE_NAME"):
        host = os.getenv("DATABASE_HOST", "127.0.0.1")
        port = os.getenv("DATABASE_PORT", "5432")
        name = os.getenv("DATABASE_NAME", "")
        user = os.getenv("DATABASE_USER", "")
        password = os.getenv("DATABASE_PASSWORD", "")
        database_url = f"postgresql://{user}:{password}@{host}:{port}/{name}"

    odoo_database_url = os.getenv("ODOO_DATABASE_URL", "")
    if not odoo_database_url and os.getenv("ODOO_DATABASE_NAME"):
        host = os.getenv("ODOO_DATABASE_HOST", "127.0.0.1")
        port = os.getenv("ODOO_DATABASE_PORT", "5432")
        name = os.getenv("ODOO_DATABASE_NAME", "")
        user = os.getenv("ODOO_DATABASE_USER", "")
        password = os.getenv("ODOO_DATABASE_PASSWORD", "")
        odoo_database_url = f"postgresql://{user}:{password}@{host}:{port}/{name}"
    if not odoo_database_url:
        odoo_database_url = database_url

    return Settings(
        mavuno_import_xmlid=os.getenv(
            "MAVUNO_IMPORT_XMLID",
            "g2p_odk_importer_ati.fp_odk_import",
        ),
        mavuno_api_host=os.getenv("MAVUNO_API_HOST", os.getenv("API_HOST", "0.0.0.0")),
        mavuno_api_port=_env_int("MAVUNO_API_PORT", _env_int("API_PORT", 8010)),
        log_level=os.getenv("MAVUNO_API_LOG_LEVEL", os.getenv("API_LOG_LEVEL", "INFO")),
        reload=_env_bool("MAVUNO_API_RELOAD", _env_bool("API_RELOAD", False)),
        api_key=os.getenv("MAVUNO_API_KEY", "").strip(),
        auth_required=_env_bool("MAVUNO_AUTH_REQUIRED", False),
        import_write_target=os.getenv("MAVUNO_IMPORT_WRITE_TARGET", "staging").strip().lower(),
        import_allow_updates=_env_bool("MAVUNO_IMPORT_ALLOW_UPDATES", True),
        import_update_fields=os.getenv("MAVUNO_IMPORT_UPDATE_FIELDS", "all").strip(),
        import_retry_enabled=_env_bool("MAVUNO_IMPORT_RETRY_ENABLED", True),
        import_max_retries=_env_int("MAVUNO_IMPORT_MAX_RETRIES", 3),
        import_retry_backoff_seconds=_env_int("MAVUNO_IMPORT_RETRY_BACKOFF_SECONDS", 30),
        import_retry_backoff_max_seconds=_env_int("MAVUNO_IMPORT_RETRY_BACKOFF_MAX_SECONDS", 300),
        cleanup_enabled=_env_bool("MAVUNO_CLEANUP_ENABLED", False),
        cleanup_retention_days=_env_int("MAVUNO_CLEANUP_RETENTION_DAYS", 7),
        cleanup_limit=_env_int("MAVUNO_CLEANUP_LIMIT", 500),
        async_import_enabled=_env_bool("MAVUNO_ASYNC_IMPORT_ENABLED", False),
        celery_broker_url=os.getenv("CELERY_BROKER_URL", "redis://redis:6379/0"),
        celery_result_backend=os.getenv("CELERY_RESULT_BACKEND", "redis://redis:6379/1"),
        image_fetch_enabled=_env_bool("MAVUNO_IMAGE_FETCH_ENABLED", True),
        image_fetch_timeout_seconds=_env_int("MAVUNO_IMAGE_FETCH_TIMEOUT_SECONDS", 20),
        image_fetch_max_bytes=_env_int("MAVUNO_IMAGE_FETCH_MAX_BYTES", 10 * 1024 * 1024),
        image_retry_cache_enabled=_env_bool("MAVUNO_IMAGE_RETRY_CACHE_ENABLED", False),
        image_retry_cache_root=os.getenv("MAVUNO_IMAGE_RETRY_CACHE_ROOT", "/data/mavuno-image-retry-cache"),
        image_retry_cache_keep_successful=_env_bool("MAVUNO_IMAGE_RETRY_CACHE_KEEP_SUCCESSFUL", False),
        land_certificate_vm_storage_enabled=_env_bool("MAVUNO_LAND_CERTIFICATE_VM_STORAGE_ENABLED", False),
        land_certificate_vm_storage_root=os.getenv(
            "MAVUNO_LAND_CERTIFICATE_VM_STORAGE_ROOT",
            "/data/mavuno-land-certificates",
        ),
        image_local_storage_min_free_bytes=_env_int("MAVUNO_IMAGE_LOCAL_STORAGE_MIN_FREE_BYTES", 1024 * 1024 * 1024),
        image_local_storage_min_free_inodes=_env_int("MAVUNO_IMAGE_LOCAL_STORAGE_MIN_FREE_INODES", 10000),
        image_local_storage_alert_disk_percent=_env_float("MAVUNO_IMAGE_LOCAL_STORAGE_ALERT_DISK_PERCENT", 80.0),
        image_local_storage_alert_inode_percent=_env_float("MAVUNO_IMAGE_LOCAL_STORAGE_ALERT_INODE_PERCENT", 80.0),
        intake_enabled=_env_bool("MAVUNO_INTAKE_ENABLED", True),
        intake_table=os.getenv("MAVUNO_INTAKE_TABLE", "mavuno_import_intake"),
        database_url=database_url,
        odoo_database_url=odoo_database_url,
        database_table=os.getenv("MAVUNO_DATABASE_TABLE", "mavuno_import_records"),
        database_create_tables=_env_bool("MAVUNO_DATABASE_CREATE_TABLES", True),
        odoo_url=os.getenv("ODOO_URL", "").rstrip("/"),
        odoo_db=os.getenv("ODOO_DB", ""),
        odoo_username=os.getenv("ODOO_USERNAME", ""),
        odoo_password=os.getenv("ODOO_PASSWORD", ""),
        storage_file_direct_write_enabled=_env_bool("MAVUNO_STORAGE_FILE_DIRECT_WRITE_ENABLED", False),
        odoo_filestore_root=os.getenv("MAVUNO_ODOO_FILESTORE_ROOT", "~/.local/share/Odoo/filestore"),
        relaxed_validations=_env_name_set("MAVUNO_RELAXED_VALIDATIONS"),
    )
