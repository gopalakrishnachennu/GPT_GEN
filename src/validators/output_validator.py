"""Aggregate resume output validation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.contracts.output_contract import ValidationSummary
from src.core.status_manager import FailureType
from src.validators.format_validator import FormatValidationConfig, validate_resume_format
from src.validators.incomplete_output_validator import validate_incomplete_output


@dataclass
class ValidatorRecord:
    validator_name: str
    passed: bool
    severity: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "validator_name": self.validator_name,
            "passed": self.passed,
            "severity": self.severity,
            "message": self.message,
            "details": self.details,
        }


@dataclass
class OutputValidationResult:
    passed: bool
    final_output: str
    summary: ValidationSummary
    failure_type: str | None = None
    records: list[ValidatorRecord] = field(default_factory=list)

    def to_report(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "failure_type": self.failure_type,
            "summary": self.summary.to_dict(),
            "validators": [record.to_dict() for record in self.records],
        }


@dataclass(frozen=True)
class OutputValidationConfig:
    min_chars: int = 1000
    max_chars: int = 12000
    require_code_block: bool = False
    min_bullet_count: int = 6
    min_separator_count: int = 3


def validate_resume_output(
    raw_output: str,
    *,
    candidate_name: str | None = None,
    config: OutputValidationConfig | None = None,
) -> OutputValidationResult:
    config = config or OutputValidationConfig()
    format_result = validate_resume_format(
        raw_output,
        candidate_name=candidate_name,
        config=FormatValidationConfig(
            min_chars=config.min_chars,
            max_chars=config.max_chars,
            require_code_block=config.require_code_block,
            min_bullet_count=config.min_bullet_count,
            min_separator_count=config.min_separator_count,
        ),
    )
    incomplete_result = validate_incomplete_output(format_result.final_text)

    records: list[ValidatorRecord] = [
        ValidatorRecord(
            "format_validator",
            format_result.passed,
            "error" if not format_result.passed else "info",
            "Format validation passed" if format_result.passed else "; ".join(format_result.errors),
            format_result.details,
        ),
        ValidatorRecord(
            "incomplete_output_validator",
            incomplete_result.passed,
            "error" if not incomplete_result.passed else "info",
            (
                "Incomplete-output validation passed"
                if incomplete_result.passed
                else "; ".join(incomplete_result.errors)
            ),
            incomplete_result.details,
        ),
    ]

    warnings = [*format_result.warnings, *incomplete_result.warnings]
    errors = [*format_result.errors, *incomplete_result.errors]
    passed = not errors
    failure_type = None
    if incomplete_result.errors:
        failure_type = FailureType.OUTPUT_INCOMPLETE.value
    elif format_result.errors:
        failure_type = FailureType.FORMAT_INVALID.value

    summary = ValidationSummary(
        input_passed=True,
        format_passed=format_result.passed,
        locked_facts_passed=False,
        ats_passed=False,
        incomplete_output=not incomplete_result.passed,
        warnings=[
            *warnings,
            "ATS validator is not implemented yet.",
        ],
        errors=errors,
    )

    return OutputValidationResult(
        passed=passed,
        final_output=format_result.final_text,
        summary=summary,
        failure_type=failure_type,
        records=records,
    )
