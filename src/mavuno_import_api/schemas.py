from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .templates import BATCH_TEMPLATE, RECORD_PAYLOAD_TEMPLATE


class MavunoHealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database_configured: bool
    database_reachable: bool
    storage_table: str
    default_import_xmlid: str
    detail: str | None = None


class MavunoStatusGroup(BaseModel):
    total: int
    counts: dict[str, int]


class MavunoStatusSummary(BaseModel):
    source: Literal["mavuno"] = "mavuno"
    generated_at: datetime
    imports: MavunoStatusGroup
    image_actions: MavunoStatusGroup
    staging_records: MavunoStatusGroup


class MavunoImporterInfo(BaseModel):
    import_xmlid: str
    importer_id: int
    target_registry: str
    job_status: str | None = None
    last_sync_time: datetime | None = None
    enable_async: bool = False
    enable_import_by_instance_id: bool = False
    odk_config_id: int | None = None
    odk_config_name: str | None = None
    odk_base_url: str | None = None
    odk_project: str | None = None
    odk_form_id: str | None = None


class MavunoStorageInfo(BaseModel):
    source: Literal["mavuno"] = "mavuno"
    storage: Literal["database"] = "database"
    storage_table: str
    intake_enabled: bool
    intake_table: str
    database_configured: bool
    auto_create_tables: bool
    default_import_xmlid: str
    import_write_target: str | None = None
    import_allow_updates: bool | None = None
    async_import_enabled: bool | None = None


class MavunoBatchRecord(BaseModel):
    record_id: str | None = Field(
        default=None,
        json_schema_extra={"example": "mavuno-0001"},
    )
    payload: dict[str, Any] = Field(
        default_factory=dict,
        json_schema_extra={"example": RECORD_PAYLOAD_TEMPLATE},
    )


class MavunoBatchImportRequest(BaseModel):
    batch_reference: str | None = None
    import_xmlid: str | None = None
    chunk_size: int = Field(default=10, ge=1, le=10)
    stop_on_error: bool = False
    records: list[MavunoBatchRecord] = Field(..., min_length=1, max_length=10)

    @model_validator(mode="before")
    @classmethod
    def unwrap_legacy_template_response(cls, data: Any) -> Any:
        if isinstance(data, dict) and "records" not in data and isinstance(data.get("batch_request_template"), dict):
            return data["batch_request_template"]
        return data

    model_config = {"json_schema_extra": {"example": BATCH_TEMPLATE}}


class MavunoNationalId(BaseModel):
    type: str
    value: str


class MavunoLandInformationUpdateRequest(BaseModel):
    record_id: str
    farm_id: str
    national_id: MavunoNationalId
    land_information: list[dict[str, Any]] = Field(..., min_length=1)

    @model_validator(mode="after")
    def require_land_ids(self):
        for index, item in enumerate(self.land_information):
            if not isinstance(item, dict) or not item.get("land_id"):
                raise ValueError(f"land_information[{index}] must include land_id.")
        return self


class MavunoLandInformationBatchUpdateRequest(BaseModel):
    batch_reference: str | None = None
    chunk_size: int = Field(default=10, ge=1, le=10)
    stop_on_error: bool = False
    records: list[MavunoLandInformationUpdateRequest] = Field(..., min_length=1, max_length=10)


class MavunoLandInformationUpdateResponse(BaseModel):
    source: Literal["mavuno"] = "mavuno"
    record_id: str
    farm_id: str
    status: Literal["success", "failed", "skipped"]
    partner_id: int | None = None
    partner_name: str | None = None
    land_records_processed: int = 0
    image_actions_queued: int = 0
    image_actions_processed: int = 0
    image_actions_pending: int = 0
    image_actions_skipped: int = 0
    image_actions_failed: int = 0
    reason: str | None = None
    error: str | None = None


class MavunoRecordImportResult(BaseModel):
    index: int
    record_id: str | None = None
    status: Literal["success", "failed", "skipped", "queued"]
    stored_record_id: int | None = None
    intake_id: int | None = None
    partner_id: int | None = None
    partner_name: str | None = None
    skipped_record_id: int | None = None
    reason: str | None = None
    error: str | None = None


class MavunoChunkImportResult(BaseModel):
    chunk_index: int
    requested: int
    processed: int
    succeeded: int
    skipped: int = 0
    queued: int = 0
    failed: int
    results: list[MavunoRecordImportResult]


class MavunoBatchImportResponse(BaseModel):
    source: Literal["mavuno"] = "mavuno"
    batch_reference: str | None = None
    import_xmlid: str
    importer_id: int | None = None
    storage_table: str
    total_records: int
    chunk_size: int
    chunk_count: int
    processed: int
    succeeded: int
    skipped: int = 0
    queued: int = 0
    failed: int
    image_actions_queued: int = 0
    image_actions_processed: int = 0
    image_actions_pending: int = 0
    image_actions_skipped: int = 0
    image_actions_failed: int = 0
    chunks: list[MavunoChunkImportResult]


class MavunoImportTemplateResponse(BaseModel):
    source: Literal["mavuno"] = "mavuno"
    import_xmlid: str
    batch_request_template: dict[str, Any]
    record_payload_template: dict[str, Any]
    farmer_template: dict[str, Any]
    additional_farmer_template: dict[str, Any]
    notes: list[str]
