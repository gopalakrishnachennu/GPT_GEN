"""Locked-facts extraction and validation.

The base resume is the source of truth. This validator protects fixed facts
that ChatGPT must not invent or alter: identity, contact details, companies,
titles, dates, education, and certifications.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from src.core.status_manager import FailureType
from src.validators.output_validator import ValidatorRecord


EMAIL_RE = re.compile(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?(?:\(?\d{3}\)?[\s.-]?)\d{3}[\s.-]?\d{4}(?!\d)")
LINKEDIN_RE = re.compile(r"(?:https?://)?(?:www\.)?linkedin\.com/[A-Za-z0-9_./-]+", re.I)
DATE_RANGE_RE = re.compile(
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4}\s*-\s*"
    r"(?:Present|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})",
    re.I,
)
CERT_RE = re.compile(
    r"\b(?:AWS Certified|Azure Certified|Google Cloud Certified|GCP Certified|"
    r"Certified Kubernetes|CKA|CKAD|PMP|Scrum Master|Security\+|CompTIA|ITIL|"
    r"Terraform Associate|Solutions Architect)\b",
    re.I,
)

KNOWN_TOOLS = (
    "AWS",
    "Azure",
    "GCP",
    "Google Cloud",
    "Kubernetes",
    "Docker",
    "Terraform",
    "Helm",
    "ArgoCD",
    "Argo Workflows",
    "Jenkins",
    "GitLab",
    "GitLab CI/CD",
    "GitHub Actions",
    "Kafka",
    "Confluent",
    "RabbitMQ",
    "Traefik",
    "Vault",
    "HashiCorp Vault",
    "Rundeck",
    "Python",
    "PowerShell",
    "Linux",
    "Shell",
    "Swagger",
    "Postman",
    "PostgreSQL",
    "pgAdmin",
    "Datadog",
    "Prometheus",
    "OpenTelemetry",
    "Open Telemetry",
    "Grafana",
)


@dataclass
class JobFact:
    title: str
    company: str
    dates: str
    source_line: str

    def to_dict(self) -> dict[str, str]:
        return {
            "title": self.title,
            "company": self.company,
            "dates": self.dates,
            "source_line": self.source_line,
        }


@dataclass
class LockedFacts:
    candidate_name: str | None = None
    email: str | None = None
    phone: str | None = None
    linkedin: str | None = None
    location: str | None = None
    jobs: list[JobFact] = field(default_factory=list)
    education_lines: list[str] = field(default_factory=list)
    certifications: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_name": self.candidate_name,
            "email": self.email,
            "phone": self.phone,
            "linkedin": self.linkedin,
            "location": self.location,
            "jobs": [job.to_dict() for job in self.jobs],
            "education_lines": self.education_lines,
            "certifications": self.certifications,
            "tools": self.tools,
        }


@dataclass(frozen=True)
class LockedFactsConfig:
    strict_contact: bool = True
    strict_experience: bool = True
    strict_education: bool = True
    strict_certifications: bool = True
    strict_tools: bool = False


@dataclass
class LockedFactsValidationResult:
    passed: bool
    locked_facts: LockedFacts
    records: list[ValidatorRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    failure_type: str | None = None

    def to_report(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "failure_type": self.failure_type,
            "locked_facts": self.locked_facts.to_dict(),
            "warnings": self.warnings,
            "errors": self.errors,
            "validators": [record.to_dict() for record in self.records],
        }


def extract_locked_facts(base_resume: str) -> LockedFacts:
    lines = [line.strip() for line in base_resume.splitlines()]
    non_empty = [line for line in lines if line]
    facts = LockedFacts()

    facts.candidate_name = non_empty[0] if non_empty else None
    facts.email = _first_match(EMAIL_RE, base_resume)
    facts.phone = _normalize_phone(_first_match(PHONE_RE, base_resume))
    facts.linkedin = _first_match(LINKEDIN_RE, base_resume)
    facts.location = _extract_location(non_empty, facts)
    facts.jobs = _extract_jobs(lines)
    facts.education_lines = _extract_section_lines(lines, "EDUCATION")
    facts.certifications = _extract_certifications(lines)
    facts.tools = _extract_tools(base_resume)
    return facts


def validate_locked_facts(
    *,
    base_resume: str,
    generated_resume: str,
    config: LockedFactsConfig | None = None,
) -> LockedFactsValidationResult:
    config = config or LockedFactsConfig()
    facts = extract_locked_facts(base_resume)
    output = generated_resume or ""
    normalized_output = _norm(output)
    errors: list[str] = []
    warnings: list[str] = []
    records: list[ValidatorRecord] = []

    _validate_contact(facts, output, normalized_output, config, errors, warnings)
    _validate_experience(facts, output, config, errors, warnings)
    _validate_education(facts, normalized_output, config, errors, warnings)
    _validate_certifications(facts, output, config, errors, warnings)
    _validate_tools(facts, output, config, errors, warnings)

    passed = not errors
    records.append(
        ValidatorRecord(
            "locked_facts_validator",
            passed,
            "error" if not passed else "info",
            "Locked facts validation passed" if passed else "; ".join(errors),
            facts.to_dict(),
        )
    )

    return LockedFactsValidationResult(
        passed=passed,
        locked_facts=facts,
        records=records,
        warnings=warnings,
        errors=errors,
        failure_type=None if passed else FailureType.LOCKED_FACTS_VIOLATION.value,
    )


def _first_match(pattern: re.Pattern, text: str) -> str | None:
    match = pattern.search(text)
    return match.group(0).strip() if match else None


def _normalize_phone(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if digits else None


def _extract_location(non_empty: list[str], facts: LockedFacts) -> str | None:
    for line in non_empty[:6]:
        normalized_line_phone = _normalize_phone(line)
        if line == facts.candidate_name:
            continue
        if facts.email and facts.email in line:
            continue
        if facts.phone and normalized_line_phone and facts.phone in normalized_line_phone:
            continue
        if facts.linkedin and facts.linkedin in line:
            continue
        if "@" in line or "linkedin.com" in line.lower():
            continue
        return line
    return None


def _extract_jobs(lines: list[str]) -> list[JobFact]:
    jobs: list[JobFact] = []
    in_experience = False
    for line in lines:
        stripped = line.strip()
        upper = stripped.upper()
        if upper == "PROFESSIONAL EXPERIENCE":
            in_experience = True
            continue
        if upper == "EDUCATION":
            break
        if not in_experience or "|" not in stripped:
            continue
        parts = [part.strip() for part in stripped.split("|")]
        if len(parts) < 3:
            continue
        dates = parts[-1]
        if not DATE_RANGE_RE.search(dates):
            continue
        jobs.append(
            JobFact(
                title=parts[0],
                company=" | ".join(parts[1:-1]).strip(),
                dates=dates,
                source_line=stripped,
            )
        )
    return jobs


def _extract_section_lines(lines: list[str], section_name: str) -> list[str]:
    values: list[str] = []
    in_section = False
    for line in lines:
        stripped = line.strip()
        upper = stripped.upper()
        if upper == section_name:
            in_section = True
            continue
        if in_section and upper in {
            "PROFESSIONAL SUMMARY",
            "TECHNICAL SKILLS",
            "PROFESSIONAL EXPERIENCE",
            "EDUCATION",
            "CERTIFICATIONS",
            "PROJECTS",
        }:
            break
        if in_section and stripped and set(stripped) != {"-"}:
            values.append(stripped)
    return values


def _extract_certifications(lines: list[str]) -> list[str]:
    cert_lines = _extract_section_lines(lines, "CERTIFICATIONS")
    certs = set(cert_lines)
    for line in lines:
        for match in CERT_RE.findall(line):
            certs.add(match.strip())
    return sorted(certs)


def _extract_tools(text: str) -> list[str]:
    found = set()
    lowered = text.lower()
    for tool in KNOWN_TOOLS:
        if re.search(rf"(?<![A-Za-z0-9+#.-]){re.escape(tool.lower())}(?![A-Za-z0-9+#.-])", lowered):
            found.add(tool)
    return sorted(found, key=str.lower)


def _validate_contact(
    facts: LockedFacts,
    output: str,
    normalized_output: str,
    config: LockedFactsConfig,
    errors: list[str],
    warnings: list[str],
) -> None:
    if not config.strict_contact:
        return
    if facts.candidate_name and _norm(facts.candidate_name) not in normalized_output:
        errors.append(f"Candidate name missing or changed: {facts.candidate_name}")
    if facts.email and facts.email.lower() not in output.lower():
        errors.append(f"Email missing or changed: {facts.email}")
    if facts.phone and facts.phone not in _normalize_phone(output):
        errors.append("Phone number missing or changed.")
    if facts.linkedin and _norm(facts.linkedin) not in normalized_output:
        errors.append(f"LinkedIn missing or changed: {facts.linkedin}")
    if facts.location and _norm(facts.location) not in normalized_output:
        errors.append(f"Location missing or changed: {facts.location}")

    output_emails = {match.group(0).lower() for match in EMAIL_RE.finditer(output)}
    if facts.email and any(email != facts.email.lower() for email in output_emails):
        errors.append(f"New or changed email detected: {sorted(output_emails)}")


def _validate_experience(
    facts: LockedFacts,
    output: str,
    config: LockedFactsConfig,
    errors: list[str],
    warnings: list[str],
) -> None:
    if not config.strict_experience:
        return
    output_jobs = _extract_jobs(output.splitlines())
    output_lines_norm = {_norm(job.source_line) for job in output_jobs}
    base_lines_norm = {_norm(job.source_line) for job in facts.jobs}

    for job in facts.jobs:
        if _norm(job.source_line) not in output_lines_norm:
            errors.append(f"Experience line missing or changed: {job.source_line}")

    for job in output_jobs:
        if _norm(job.source_line) not in base_lines_norm:
            errors.append(f"New or altered experience line detected: {job.source_line}")

    base_companies = {_norm(job.company) for job in facts.jobs}
    for job in output_jobs:
        if _norm(job.company) not in base_companies:
            errors.append(f"New company detected: {job.company}")


def _validate_education(
    facts: LockedFacts,
    normalized_output: str,
    config: LockedFactsConfig,
    errors: list[str],
    warnings: list[str],
) -> None:
    if not config.strict_education:
        return
    for edu in facts.education_lines:
        if _norm(edu) not in normalized_output:
            errors.append(f"Education missing or changed: {edu}")


def _validate_certifications(
    facts: LockedFacts,
    output: str,
    config: LockedFactsConfig,
    errors: list[str],
    warnings: list[str],
) -> None:
    output_certs = {match.strip() for match in CERT_RE.findall(output)}
    base_certs = {_norm(cert) for cert in facts.certifications}
    new_certs = [cert for cert in output_certs if _norm(cert) not in base_certs]
    if new_certs and config.strict_certifications:
        errors.append(f"New certification(s) detected: {', '.join(sorted(new_certs))}")
    elif new_certs:
        warnings.append(f"New certification(s) detected: {', '.join(sorted(new_certs))}")


def _validate_tools(
    facts: LockedFacts,
    output: str,
    config: LockedFactsConfig,
    errors: list[str],
    warnings: list[str],
) -> None:
    output_tools = set(_extract_tools(output))
    base_tools = set(facts.tools)
    new_tools = sorted(output_tools - base_tools, key=str.lower)
    if not new_tools:
        return
    message = f"Tool(s) present in output but not base resume: {', '.join(new_tools)}"
    if config.strict_tools:
        errors.append(message)
    else:
        warnings.append(message)


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())
