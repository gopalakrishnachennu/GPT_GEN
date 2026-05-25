"""Output contract returned by the local resume worker."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ValidationSummary:
    input_passed: bool = False
    format_passed: bool = False
    locked_facts_passed: bool = False
    tool_truth_passed: bool = False
    quality_passed: bool = False
    ats_passed: bool = False
    ats_score: int | None = None
    incomplete_output: bool = False
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResumeGenerationOutput:
    run_id: str
    consultant_id: str
    job_id: str
    status: str
    resume_text: str | None = None
    raw_output: str | None = None
    validation: ValidationSummary = field(default_factory=ValidationSummary)
    metrics: dict[str, Any] = field(default_factory=dict)
    artifacts: dict[str, str] = field(default_factory=dict)
    error: str | None = None
    completed_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["validation"] = self.validation.to_dict()
        return data

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)
