"""Base resume validation before browser generation."""

from __future__ import annotations

from dataclasses import dataclass, field

from src.core.status_manager import FailureType
from src.validators.input_validator import ValidationIssue
from src.validators.locked_facts_validator import extract_locked_facts


@dataclass
class BaseResumeValidationResult:
    passed: bool
    issues: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "issues": [issue.to_dict() for issue in self.issues],
            "warnings": [warning.to_dict() for warning in self.warnings],
            "details": self.details,
        }


def validate_base_resume(base_resume: str) -> BaseResumeValidationResult:
    facts = extract_locked_facts(base_resume)
    issues: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    if not facts.candidate_name:
        issues.append(_issue("base_resume", "Candidate name is missing."))
    if not facts.email:
        issues.append(_issue("base_resume", "Email is missing."))
    if not facts.phone:
        issues.append(_issue("base_resume", "Phone number is missing."))
    if not facts.location:
        warnings.append(_warning("base_resume", "Location is missing or unclear."))
    if not facts.jobs:
        issues.append(_issue("base_resume", "Professional experience entries are missing."))
    if not facts.education_lines:
        issues.append(_issue("base_resume", "Education entry is missing."))

    seen_companies: set[str] = set()
    for job in facts.jobs:
        key = job.company.lower()
        if key in seen_companies:
            warnings.append(_warning("base_resume", f"Duplicate company entry detected: {job.company}"))
        seen_companies.add(key)
        if not job.title or not job.company or not job.dates:
            issues.append(_issue("base_resume", f"Invalid experience line: {job.source_line}"))

    non_empty_lines = [line for line in base_resume.splitlines() if line.strip()]
    if len([line for line in non_empty_lines if "@" in line]) > 1:
        warnings.append(_warning("base_resume", "Multiple email-looking lines found; check for multiple candidates."))

    return BaseResumeValidationResult(
        passed=not issues,
        issues=issues,
        warnings=warnings,
        details={"locked_facts": facts.to_dict()},
    )


def _issue(field: str, message: str) -> ValidationIssue:
    return ValidationIssue(
        field,
        message,
        severity="error",
        failure_type=FailureType.BASE_RESUME_INVALID.value,
    )


def _warning(field: str, message: str) -> ValidationIssue:
    return ValidationIssue(
        field,
        message,
        severity="warning",
        failure_type=FailureType.BASE_RESUME_INVALID.value,
    )
