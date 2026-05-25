"""Writing-quality validation for generated resumes."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from src.core.status_manager import FailureType
from src.validators.output_validator import ValidatorRecord


WEAK_STARTS = {
    "responsible",
    "worked",
    "helped",
    "assisted",
    "participated",
    "involved",
    "handled",
}
GENERIC_PHRASES = (
    "responsible for",
    "worked on",
    "helped with",
    "various tasks",
    "etc.",
    "as needed",
    "day-to-day",
    "multiple projects",
)
BUZZWORDS = (
    "rockstar",
    "ninja",
    "guru",
    "world-class",
    "cutting-edge",
    "synergy",
    "game-changing",
)
INFLATED_CLAIMS = (
    "expert in",
    "thought leader",
    "executive leadership",
    "led a team",
    "managed a team",
    "owned the strategy",
)


@dataclass(frozen=True)
class QualityValidationConfig:
    max_same_bullet_start: int = 3
    max_generic_bullets: int = 2
    max_weak_starts: int = 2
    max_buzzword_hits: int = 0
    max_inflated_claims: int = 0


@dataclass
class QualityValidationResult:
    passed: bool
    records: list[ValidatorRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    failure_type: str | None = None
    details: dict[str, Any] = field(default_factory=dict)

    def to_report(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "failure_type": self.failure_type,
            "warnings": self.warnings,
            "errors": self.errors,
            "details": self.details,
            "validators": [record.to_dict() for record in self.records],
        }


def validate_resume_quality(
    generated_resume: str,
    *,
    config: QualityValidationConfig | None = None,
) -> QualityValidationResult:
    config = config or QualityValidationConfig()
    bullets = _extract_bullets(generated_resume)
    bullet_starts = [_first_word(bullet) for bullet in bullets if _first_word(bullet)]
    start_counts = Counter(bullet_starts)
    repeated_starts = {
        word: count
        for word, count in start_counts.items()
        if count > config.max_same_bullet_start
    }

    generic_hits = _matching_bullets(bullets, GENERIC_PHRASES)
    weak_start_hits = [bullet for bullet in bullets if _first_word(bullet) in WEAK_STARTS]
    buzzword_hits = _phrase_hits(generated_resume, BUZZWORDS)
    inflated_hits = _phrase_hits(generated_resume, INFLATED_CLAIMS)

    warnings: list[str] = []
    errors: list[str] = []

    if repeated_starts:
        errors.append(f"Repeated bullet starts exceed limit: {repeated_starts}")
    if len(generic_hits) > config.max_generic_bullets:
        errors.append(f"Too many generic bullets: {len(generic_hits)}")
    elif generic_hits:
        warnings.append(f"Generic bullet wording detected: {len(generic_hits)} bullet(s)")

    if len(weak_start_hits) > config.max_weak_starts:
        warnings.append(f"Weak bullet starts detected: {len(weak_start_hits)}")
    if len(buzzword_hits) > config.max_buzzword_hits:
        warnings.append(f"Buzzword wording detected: {', '.join(buzzword_hits)}")
    if len(inflated_hits) > config.max_inflated_claims:
        warnings.append(f"Potentially inflated claims detected: {', '.join(inflated_hits)}")

    details = {
        "bullet_count": len(bullets),
        "start_counts": dict(start_counts),
        "repeated_starts": repeated_starts,
        "generic_bullets": generic_hits,
        "weak_start_count": len(weak_start_hits),
        "buzzword_hits": buzzword_hits,
        "inflated_claim_hits": inflated_hits,
    }
    passed = not errors
    records = [
        ValidatorRecord(
            "quality_validator",
            passed,
            "error" if errors else ("warning" if warnings else "info"),
            "Quality validation passed" if passed else "; ".join(errors),
            details,
        )
    ]
    return QualityValidationResult(
        passed=passed,
        records=records,
        warnings=warnings,
        errors=errors,
        failure_type=None if passed else FailureType.QUALITY_LOW.value,
        details=details,
    )


def _extract_bullets(text: str) -> list[str]:
    return [
        match.group(1).strip()
        for match in re.finditer(r"^\s*-\s+(.+)$", text or "", re.MULTILINE)
    ]


def _first_word(value: str) -> str:
    match = re.match(r"([A-Za-z]+)", value.strip().lower())
    return match.group(1) if match else ""


def _matching_bullets(bullets: list[str], phrases: tuple[str, ...]) -> list[str]:
    hits = []
    for bullet in bullets:
        lower = bullet.lower()
        if any(phrase in lower for phrase in phrases):
            hits.append(bullet)
    return hits


def _phrase_hits(text: str, phrases: tuple[str, ...]) -> list[str]:
    lower = (text or "").lower()
    return [phrase for phrase in phrases if phrase in lower]
