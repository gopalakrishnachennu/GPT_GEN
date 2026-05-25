"""Lightweight ATS alignment scoring."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.core.status_manager import FailureType
from src.validators.locked_facts_validator import _extract_tools
from src.validators.output_validator import ValidatorRecord


@dataclass
class ATSValidationResult:
    passed: bool
    score: int
    records: list[ValidatorRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    failure_type: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_report(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "score": self.score,
            "failure_type": self.failure_type,
            "warnings": self.warnings,
            "errors": self.errors,
            "details": self.details,
            "validators": [record.to_dict() for record in self.records],
        }


def validate_ats_alignment(
    *,
    job_description: str,
    generated_resume: str,
    min_score: int = 75,
    needs_review_score: int = 65,
) -> ATSValidationResult:
    jd_tools = set(_extract_tools(job_description))
    output_lower = generated_resume.lower()
    matched_tools = sorted([tool for tool in jd_tools if tool.lower() in output_lower], key=str.lower)
    missing_tools = sorted(jd_tools - set(matched_tools), key=str.lower)

    tool_score = int((len(matched_tools) / len(jd_tools)) * 70) if jd_tools else 35
    section_bonus = 0
    for section in ("PROFESSIONAL SUMMARY", "TECHNICAL SKILLS", "PROFESSIONAL EXPERIENCE", "EDUCATION"):
        if section in generated_resume:
            section_bonus += 5
    keyword_bonus = 10 if any(word in output_lower for word in ("cloud", "automation", "ci/cd", "deployment")) else 0
    score = min(100, tool_score + section_bonus + keyword_bonus)

    warnings: list[str] = []
    errors: list[str] = []
    passed = score >= min_score
    if not passed:
        message = f"ATS score {score} is below minimum {min_score}."
        if score >= needs_review_score:
            warnings.append(message)
        else:
            errors.append(message)

    details = {
        "jd_tools": sorted(jd_tools, key=str.lower),
        "matched_tools": matched_tools,
        "missing_tools": missing_tools,
        "min_score": min_score,
        "needs_review_score": needs_review_score,
    }
    records = [
        ValidatorRecord(
            "ats_validator",
            passed,
            "info" if passed else ("warning" if warnings else "error"),
            f"ATS score: {score}",
            details,
        )
    ]
    return ATSValidationResult(
        passed=passed,
        score=score,
        records=records,
        warnings=warnings,
        errors=errors,
        failure_type=None if passed or warnings else FailureType.ATS_ALIGNMENT_LOW.value,
        details=details,
    )
