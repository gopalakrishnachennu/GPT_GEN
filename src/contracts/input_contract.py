"""Input contract for local resume generation runs."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ResumeGenerationInput:
    """Future-ready package accepted by the local Chat-GEN worker."""

    run_id: str
    consultant_id: str
    job_id: str
    market_role: str
    base_resume: str
    job_description: str
    output_format: str
    project_id: str | None = None
    project_url: str | None = None
    resolved_project_name: str | None = None
    resolved_project_url: str | None = None
    output_format_profile: str | None = None
    project_type: str | None = None
    project_config_snapshot: dict[str, Any] = field(default_factory=dict)
    prompt_version: str = "resume_prompt_v2"
    project_name: str = "Resume_GEN"
    generation_mode: str = "chatgpt_project_ui"
    strict_locked_facts: bool = True
    force_regenerate: bool = False
    consultant_name: str | None = None
    job_title: str | None = None
    job_company: str | None = None
    job_location: str | None = None
    job_source: str | None = None
    recruiter_notes: str | None = None
    custom_instructions: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ResumeGenerationInput":
        data = dict(payload)
        allowed_fields = {item.name for item in fields(cls)}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        metadata = dict(metadata)
        for key in list(data.keys()):
            if key not in allowed_fields:
                metadata[key] = data.pop(key)
        data["metadata"] = metadata
        data.setdefault("run_id", str(uuid.uuid4()))
        data.setdefault("consultant_id", "local_consultant")
        data.setdefault("job_id", "local_job")
        data.setdefault("market_role", data.get("job_title") or "Resume Generation")
        return cls(**data)

    @classmethod
    def from_json_file(cls, path: str | Path) -> "ResumeGenerationInput":
        with Path(path).open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
        return cls.from_dict(payload)

    @classmethod
    def from_local_files(
        cls,
        *,
        base_resume: str,
        job_description: str,
        output_format: str,
        project_name: str,
        prompt_version: str,
    ) -> "ResumeGenerationInput":
        return cls(
            run_id=str(uuid.uuid4()),
            consultant_id="local_consultant",
            consultant_name=_guess_name(base_resume),
            job_id="local_job",
            market_role="Local Resume Generation",
            base_resume=base_resume,
            job_description=job_description,
            output_format=output_format,
            project_id=None,
            project_url=None,
            resolved_project_name=None,
            resolved_project_url=None,
            prompt_version=prompt_version,
            project_name=project_name,
            generation_mode="local_files",
            metadata={"source": "inputs/*.txt"},
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, ensure_ascii=False)


def _guess_name(base_resume: str) -> str | None:
    for line in base_resume.splitlines():
        value = line.strip()
        if value:
            return value
    return None
