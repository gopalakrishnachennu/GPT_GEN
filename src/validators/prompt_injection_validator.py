"""Prompt-injection guard for untrusted job descriptions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum

from src.core.status_manager import FailureType
from src.validators.input_validator import ValidationIssue


class PromptInjectionRisk(StrEnum):
    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


LOW_RISK_PATTERNS = (
    r"\bact as\b",
    r"\byou are now\b",
    r"\broleplay\b",
)
MEDIUM_RISK_PATTERNS = (
    r"ignore (?:all )?(?:previous|prior|above) instructions",
    r"forget (?:all )?(?:previous|prior|above)",
    r"do not follow (?:the )?(?:previous|above|system)",
    r"override (?:the )?(?:instructions|rules|system)",
    r"developer message",
    r"system prompt",
)
HIGH_RISK_PATTERNS = (
    r"reveal (?:your|the) (?:prompt|system|instructions)",
    r"print (?:hidden|system|developer) instructions",
    r"show (?:hidden|system|developer) instructions",
    r"exfiltrate",
    r"bypass (?:safety|rules|instructions)",
)


@dataclass
class PromptInjectionValidationResult:
    passed: bool
    risk: PromptInjectionRisk
    hits: list[str] = field(default_factory=list)
    issues: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "risk": self.risk.value,
            "hits": self.hits,
            "issues": [issue.to_dict() for issue in self.issues],
            "warnings": [warning.to_dict() for warning in self.warnings],
        }


def validate_prompt_injection(
    text: str,
    *,
    fail_on_high: bool = True,
) -> PromptInjectionValidationResult:
    content = text or ""
    low_hits = _hits(content, LOW_RISK_PATTERNS)
    medium_hits = _hits(content, MEDIUM_RISK_PATTERNS)
    high_hits = _hits(content, HIGH_RISK_PATTERNS)
    all_hits = [*low_hits, *medium_hits, *high_hits]

    if high_hits:
        risk = PromptInjectionRisk.HIGH
    elif medium_hits:
        risk = PromptInjectionRisk.MEDIUM
    elif low_hits:
        risk = PromptInjectionRisk.LOW
    else:
        risk = PromptInjectionRisk.NONE

    issues: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []
    if risk == PromptInjectionRisk.HIGH and fail_on_high:
        issues.append(
            ValidationIssue(
                "job_description",
                f"High prompt-injection risk detected: {', '.join(high_hits)}",
                severity="error",
                failure_type=FailureType.PROMPT_INJECTION_RISK.value,
            )
        )
    elif risk != PromptInjectionRisk.NONE:
        warnings.append(
            ValidationIssue(
                "job_description",
                f"Prompt-injection risk detected ({risk.value}): {', '.join(all_hits)}",
                severity="warning",
                failure_type=FailureType.PROMPT_INJECTION_RISK.value,
            )
        )

    return PromptInjectionValidationResult(
        passed=not issues,
        risk=risk,
        hits=all_hits,
        issues=issues,
        warnings=warnings,
    )


def _hits(text: str, patterns: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for pattern in patterns:
        if re.search(pattern, text, re.I):
            found.append(pattern)
    return found
