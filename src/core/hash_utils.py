"""Hash helpers for repeatable run auditing."""

from __future__ import annotations

import hashlib
from pathlib import Path


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_input_hashes(
    *,
    base_resume: str,
    job_description: str,
    output_format: str,
    prompt_text: str,
) -> dict[str, str]:
    return {
        "base_resume_hash": sha256_text(base_resume),
        "jd_hash": sha256_text(job_description),
        "output_format_hash": sha256_text(output_format),
        "prompt_hash": sha256_text(prompt_text),
    }


def build_duplicate_key(
    *,
    project_id: str | None,
    consultant_id: str,
    job_id: str,
    base_resume_hash: str,
    jd_hash: str,
    output_format_hash: str,
    prompt_version: str | None,
    output_format_profile: str | None,
) -> str:
    parts = [
        project_id or "",
        consultant_id,
        job_id,
        base_resume_hash,
        jd_hash,
        output_format_hash,
        prompt_version or "",
        output_format_profile or "",
    ]
    return sha256_text("\n".join(parts))
