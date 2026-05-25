"""Resume output format validation."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


REQUIRED_SECTIONS = (
    "PROFESSIONAL SUMMARY",
    "TECHNICAL SKILLS",
    "PROFESSIONAL EXPERIENCE",
    "EDUCATION",
)

CHATGPT_NOTE_PATTERNS = (
    "here is your resume",
    "here's your resume",
    "below is",
    "sure,",
    "i can help",
    "let me know",
    "i hope this helps",
)


@dataclass
class FormatValidationResult:
    passed: bool
    final_text: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class FormatValidationConfig:
    min_chars: int = 1000
    max_chars: int = 12000
    require_code_block: bool = False
    required_sections: tuple[str, ...] = REQUIRED_SECTIONS
    min_bullet_count: int = 6
    min_separator_count: int = 3


def validate_resume_format(
    raw_output: str,
    *,
    candidate_name: str | None = None,
    config: FormatValidationConfig | None = None,
) -> FormatValidationResult:
    config = config or FormatValidationConfig()
    errors: list[str] = []
    warnings: list[str] = []

    final_text, code_block_details = extract_resume_text(raw_output)
    text = final_text.strip()
    lower = text.lower()

    if not text:
        errors.append("Output is empty.")
        return FormatValidationResult(False, text, errors, warnings, code_block_details)

    if config.require_code_block and not code_block_details["used_code_block"]:
        errors.append("Output is not wrapped in one fenced code block.")
    elif not code_block_details["used_code_block"]:
        warnings.append("Output did not include a fenced code block; accepted as plain terminal text.")

    if code_block_details["outside_text"]:
        errors.append("Output contains text outside the fenced resume code block.")

    if len(text) < config.min_chars:
        errors.append(f"Output is too short: {len(text)} chars, minimum {config.min_chars}.")
    if len(text) > config.max_chars:
        errors.append(f"Output is too long: {len(text)} chars, maximum {config.max_chars}.")

    for pattern in CHATGPT_NOTE_PATTERNS:
        if pattern in lower:
            errors.append(f"Output contains ChatGPT note/explanation text: '{pattern}'.")

    if text.lstrip().startswith(("{", "[")):
        errors.append("Output appears to be JSON instead of a resume.")

    if re.search(r"^\s*\|.+\|\s*$", text, re.MULTILINE) and re.search(
        r"^\s*\|?\s*:?-{3,}:?\s*\|", text, re.MULTILINE
    ):
        errors.append("Output appears to contain a markdown table.")

    if "**" in text or re.search(r"^\s{0,3}#{1,6}\s+", text, re.MULTILINE):
        errors.append("Output contains markdown formatting outside clean terminal text.")

    missing_sections = [section for section in config.required_sections if section not in text]
    if missing_sections:
        errors.append(f"Missing required sections: {', '.join(missing_sections)}.")

    section_positions = [text.find(section) for section in config.required_sections if section in text]
    if section_positions != sorted(section_positions):
        errors.append("Required resume sections are not in the expected order.")

    separator_count = len(re.findall(r"^-{20,}\s*$", text, re.MULTILINE))
    if separator_count < config.min_separator_count:
        errors.append(
            f"Expected at least {config.min_separator_count} section separators, found {separator_count}."
        )

    bullet_count = len(re.findall(r"^\s*-\s+\S+", text, re.MULTILINE))
    if bullet_count < config.min_bullet_count:
        errors.append(f"Expected at least {config.min_bullet_count} hyphen bullets, found {bullet_count}.")

    first_lines = [line.strip() for line in text.splitlines()[:8] if line.strip()]
    if not first_lines:
        errors.append("Resume has no visible first line.")
    elif candidate_name and candidate_name.lower() not in first_lines[0].lower():
        warnings.append("First line does not exactly match candidate name from input.")

    header_block = "\n".join(first_lines)
    if not re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", header_block):
        errors.append("Header is missing an email address.")
    if not re.search(r"(\+?\d[\d\s().-]{7,}\d)", header_block):
        errors.append("Header is missing a phone number.")

    details = {
        **code_block_details,
        "char_count": len(text),
        "bullet_count": bullet_count,
        "separator_count": separator_count,
        "missing_sections": missing_sections,
    }
    return FormatValidationResult(not errors, text, errors, warnings, details)


def extract_resume_text(raw_output: str) -> tuple[str, dict]:
    raw = (raw_output or "").strip()
    fences = list(re.finditer(r"```(?:text)?\s*\n(?P<body>[\s\S]*?)\n```", raw, re.IGNORECASE))
    if len(fences) == 1:
        match = fences[0]
        outside = (raw[: match.start()] + raw[match.end() :]).strip()
        return match.group("body").strip(), {
            "used_code_block": True,
            "code_block_count": 1,
            "outside_text": bool(outside),
        }
    return raw, {
        "used_code_block": False,
        "code_block_count": len(fences),
        "outside_text": False,
    }
