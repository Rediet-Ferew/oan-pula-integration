"""Why a record was turned away."""
from dataclasses import asdict, dataclass
from enum import StrEnum


class Code(StrEnum):
    CONTRACT_INVALID = "contract_invalid"
    CODE_UNMAPPED = "code_unmapped"
    LOCATION_UNMAPPED = "location_unmapped"
    ID_INVALID = "id_invalid"
    ID_DUPLICATE = "id_duplicate"
    MEDIA_FETCH_FAILED = "media_fetch_failed"
    MEDIA_EXPIRED = "media_expired"
    MEDIA_TOO_LARGE = "media_too_large"
    MEDIA_INVALID = "media_invalid"
    HEAD_NOT_REGISTERED = "head_not_registered"
    FARMER_NOT_FOUND = "farmer_not_found"
    FARMER_MISMATCH = "farmer_mismatch"
    SUPERSEDED = "superseded"
    IN_REGISTRY_REVIEW = "in_registry_review"
    REGISTRY_REJECTED = "registry_rejected"
    REVIEWER_REJECTED = "reviewer_rejected"
    NEEDS_COMPLETION = "needs_completion"
    TRANSIENT = "transient"


@dataclass(frozen=True)
class Issue:
    code: Code
    field: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {**asdict(self), "code": self.code.value}
