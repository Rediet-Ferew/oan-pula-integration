from dataclasses import dataclass, field
from typing import Any

from ..errors import Code, Issue


def compact(record: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in record.items() if value is not None and value != ""}


@dataclass(frozen=True)
class MediaSpec:
    """A file to fetch or decode. Sections hold {"__media_ref": ref} in its place."""

    ref: str
    kind: str
    source: str  # url | base64
    value: str
    filename: str | None = None
    required: bool = False  # a file that cannot be used fails the record, not just itself


@dataclass
class MappedFarmer:
    pula_id: str
    role: str
    member_index: int
    head_pula_id: str | None
    foundational_id: str | None
    payload: dict[str, Any]
    media: list[MediaSpec] = field(default_factory=list)
    reference_id: str | None = None


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)

    def error(self, code: Code, path: str, message: str) -> None:
        self.issues.append(Issue(code, path, message))

    def warn(self, code: Code, path: str, message: str) -> None:
        self.warnings.append(Issue(code, path, message))


@dataclass
class MappedRecord:
    report: Report
    farmers: list[MappedFarmer] = field(default_factory=list)
