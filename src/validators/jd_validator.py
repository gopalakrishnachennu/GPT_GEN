"""Job description validation and lightweight parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.core.status_manager import FailureType
from src.validators.input_validator import ValidationIssue
from src.validators.locked_facts_validator import KNOWN_TOOLS


RESPONSIBILITY_MARKERS = ("duties", "responsibilities", "what you will do", "role", "job description")
REQUIREMENT_MARKERS = ("requirements", "qualifications", "required", "must have", "experience")
LEGAL_MARKERS = ("equal opportunity", "disability", "veteran", "reasonable accommodation", "fraudulent")


@dataclass
class JDValidationResult:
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


def validate_job_description(job_description: str) -> JDValidationResult:
    text = (job_description or "").strip()
    lower = text.lower()
    issues: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    title = _extract_field(text, ("job title", "title"))
    location = _extract_field(text, ("location",))
    company = _extract_company(text)
    tools = _extract_known_tools(text)

    if re.fullmatch(r"https?://\S+", text):
        issues.append(_issue("job_description", "JD contains only a URL."))
    if not any(marker in lower for marker in RESPONSIBILITY_MARKERS):
        warnings.append(_warning("job_description", "JD responsibilities are unclear or missing."))
    if not any(marker in lower for marker in REQUIREMENT_MARKERS):
        warnings.append(_warning("job_description", "JD requirements/qualifications are unclear or missing."))
    if not tools:
        warnings.append(_warning("job_description", "No known tools/skills detected in JD."))

    legal_hits = sum(lower.count(marker) for marker in LEGAL_MARKERS)
    if legal_hits >= 3 and len(text) > 1500:
        warnings.append(_warning("job_description", "JD contains heavy legal/EEO boilerplate."))

    title_count = len(re.findall(r"\bjob title\b|\btitle\s*:", lower))
    if title_count > 2:
        warnings.append(_warning("job_description", "JD may contain multiple job postings or repeated titles."))

    details = {
        "job_title": title,
        "company": company,
        "location": location,
        "detected_tools": tools,
        "char_count": len(text),
    }
    return JDValidationResult(passed=not issues, issues=issues, warnings=warnings, details=details)


def _extract_field(text: str, labels: tuple[str, ...]) -> str | None:
    for label in labels:
        match = re.search(rf"(?im)^\s*{re.escape(label)}\s*:?\s*(.+)$", text)
        if match:
            return match.group(1).strip()
    return None


def _extract_company(text: str) -> str | None:
    match = re.search(r"(?im)^\s*(?:employer|company)\s*:?\s*(.+)$", text)
    if match:
        return match.group(1).strip()
    # Common pattern: "at Company"
    match = re.search(r"\bat\s+([A-Z][A-Za-z0-9&.,\s-]{2,80})", text)
    return match.group(1).strip() if match else None


def _extract_known_tools(text: str) -> list[str]:
    lower = text.lower()
    found = []
    for tool in KNOWN_TOOLS:
        if re.search(rf"(?<![A-Za-z0-9+#.-]){re.escape(tool.lower())}(?![A-Za-z0-9+#.-])", lower):
            found.append(tool)
    return sorted(set(found), key=str.lower)


def _issue(field: str, message: str) -> ValidationIssue:
    return ValidationIssue(field, message, severity="error", failure_type=FailureType.JD_INVALID.value)


def _warning(field: str, message: str) -> ValidationIssue:
    return ValidationIssue(field, message, severity="warning", failure_type=FailureType.JD_INVALID.value)
