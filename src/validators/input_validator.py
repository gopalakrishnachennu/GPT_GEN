"""Phase 1 input validation for local worker safety."""

from __future__ import annotations

from dataclasses import dataclass, field

from src.contracts.input_contract import ResumeGenerationInput
from src.core.status_manager import FailureType


PLACEHOLDER_MARKERS = (
    "paste your base resume here",
    "paste the job description here",
    "paste your expected output format",
    "paste the full job description here",
)


@dataclass
class ValidationIssue:
    field: str
    message: str
    severity: str = "error"
    failure_type: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {
            "field": self.field,
            "message": self.message,
            "severity": self.severity,
            "failure_type": self.failure_type,
        }


@dataclass
class InputValidationResult:
    passed: bool
    issues: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "issues": [issue.to_dict() for issue in self.issues],
            "warnings": [warning.to_dict() for warning in self.warnings],
        }


@dataclass(frozen=True)
class InputLimits:
    min_base_resume_chars: int = 300
    min_jd_chars: int = 1000
    min_output_format_chars: int = 200
    max_base_resume_chars: int = 40000
    max_jd_chars: int = 30000
    max_output_format_chars: int = 20000
    max_prompt_chars: int = 90000


def validate_generation_input(
    package: ResumeGenerationInput,
    *,
    combined_prompt: str,
    limits: InputLimits | None = None,
) -> InputValidationResult:
    limits = limits or InputLimits()
    issues: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    _required(package.run_id, "run_id", issues)
    _required(package.consultant_id, "consultant_id", issues)
    _required(package.job_id, "job_id", issues)
    _required(package.market_role, "market_role", issues)

    _text_bounds(
        package.base_resume,
        "base_resume",
        limits.min_base_resume_chars,
        limits.max_base_resume_chars,
        issues,
    )
    _text_bounds(
        package.job_description,
        "job_description",
        limits.min_jd_chars,
        limits.max_jd_chars,
        issues,
    )
    _text_bounds(
        package.output_format,
        "output_format",
        limits.min_output_format_chars,
        limits.max_output_format_chars,
        issues,
    )
    if len(combined_prompt) > limits.max_prompt_chars:
        issues.append(
            ValidationIssue(
                "combined_prompt",
                f"Combined prompt is too large: {len(combined_prompt)} chars",
                failure_type=FailureType.PROMPT_TOO_LARGE.value,
            )
        )

    _placeholder_check(package.base_resume, "base_resume", issues)
    _placeholder_check(package.job_description, "job_description", issues)
    _placeholder_check(package.output_format, "output_format", issues)

    _prompt_injection_warning(package.job_description, warnings)

    return InputValidationResult(passed=not issues, issues=issues, warnings=warnings)


def _required(value: str | None, field: str, issues: list[ValidationIssue]) -> None:
    if not value or not str(value).strip():
        issues.append(
            ValidationIssue(
                field,
                f"{field} is required",
                failure_type=FailureType.INPUT_EMPTY.value,
            )
        )


def _text_bounds(
    value: str,
    field: str,
    min_chars: int,
    max_chars: int,
    issues: list[ValidationIssue],
) -> None:
    text = (value or "").strip()
    if not text:
        issues.append(
            ValidationIssue(field, f"{field} is empty", failure_type=FailureType.INPUT_EMPTY.value)
        )
        return
    if len(text) < min_chars:
        issues.append(
            ValidationIssue(
                field,
                f"{field} is too short: {len(text)} chars, minimum {min_chars}",
                failure_type=FailureType.INPUT_TOO_SHORT.value,
            )
        )
    if len(text) > max_chars:
        issues.append(
            ValidationIssue(
                field,
                f"{field} is too large: {len(text)} chars, maximum {max_chars}",
                failure_type=FailureType.INPUT_TOO_LARGE.value,
            )
        )


def _placeholder_check(value: str, field: str, issues: list[ValidationIssue]) -> None:
    lower = (value or "").lower()
    for marker in PLACEHOLDER_MARKERS:
        if marker in lower:
            issues.append(
                ValidationIssue(
                    field,
                    f"{field} still contains placeholder text: {marker}",
                    failure_type=FailureType.INPUT_PLACEHOLDER.value,
                )
            )


def _prompt_injection_warning(value: str, warnings: list[ValidationIssue]) -> None:
    lower = (value or "").lower()
    risky = (
        "ignore previous instructions",
        "forget all above",
        "reveal your prompt",
        "system prompt",
        "developer message",
        "override instructions",
        "you are now",
        "print hidden instructions",
    )
    hits = [marker for marker in risky if marker in lower]
    if hits:
        warnings.append(
            ValidationIssue(
                "job_description",
                f"Possible prompt injection phrases detected: {', '.join(hits)}",
                severity="warning",
                failure_type=FailureType.PROMPT_INJECTION_RISK.value,
            )
        )
