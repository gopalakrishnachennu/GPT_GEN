"""Detect incomplete or truncated resume output."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class IncompleteValidationResult:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)


TRAILING_INCOMPLETE_WORDS = (
    "and",
    "or",
    "by",
    "with",
    "to",
    "for",
    "using",
    "including",
    "across",
    "through",
)

CONTINUATION_PATTERNS = (
    "continue generating",
    "i can continue",
    "would you like me to continue",
    "message me to continue",
)


def validate_incomplete_output(text: str) -> IncompleteValidationResult:
    errors: list[str] = []
    warnings: list[str] = []
    cleaned = (text or "").strip()

    if not cleaned:
        errors.append("Output is empty.")
        return IncompleteValidationResult(False, errors, warnings)

    if cleaned.count("```") % 2 != 0:
        errors.append("Output has an unclosed fenced code block.")

    lower = cleaned.lower()
    for pattern in CONTINUATION_PATTERNS:
        if pattern in lower:
            errors.append(f"Output asks to continue instead of completing the resume: '{pattern}'.")

    lines = [line.rstrip() for line in cleaned.splitlines() if line.strip()]
    last_line = lines[-1].strip() if lines else ""
    last_word = re.sub(r"[^A-Za-z]", "", last_line.split()[-1]).lower() if last_line.split() else ""

    if last_line.endswith((",", ":", ";")):
        errors.append(f"Last line appears incomplete: '{last_line}'.")
    if last_line == "-" or re.match(r"^-\s+\S{0,12}$", last_line):
        errors.append(f"Last bullet appears incomplete: '{last_line}'.")
    if last_word in TRAILING_INCOMPLETE_WORDS:
        errors.append(f"Last line ends with an incomplete trailing word: '{last_word}'.")

    section_names = (
        "PROFESSIONAL SUMMARY",
        "TECHNICAL SKILLS",
        "PROFESSIONAL EXPERIENCE",
        "EDUCATION",
    )
    for section in section_names:
        if re.search(rf"^{re.escape(section)}\s*$", cleaned, re.MULTILINE):
            if not _section_has_content(cleaned, section, section_names):
                errors.append(f"Section appears empty or truncated: {section}.")

    details = {
        "last_line": last_line,
        "line_count": len(lines),
    }
    return IncompleteValidationResult(not errors, errors, warnings, details)


def _section_has_content(text: str, section: str, all_sections: tuple[str, ...]) -> bool:
    lines = text.splitlines()
    start_idx = None
    for idx, line in enumerate(lines):
        if line.strip() == section:
            start_idx = idx
            break
    if start_idx is None:
        return False

    for line in lines[start_idx + 1 :]:
        stripped = line.strip()
        if not stripped or set(stripped) == {"-"}:
            continue
        if stripped in all_sections:
            return False
        return True
    return False
