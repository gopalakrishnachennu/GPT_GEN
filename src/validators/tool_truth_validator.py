"""Validate that output tools/skills are supported by the base resume."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.core.status_manager import FailureType
from src.validators.locked_facts_validator import _extract_tools
from src.validators.output_validator import ValidatorRecord


MAJOR_TOOL_KEYWORDS = {
    "AWS",
    "Azure",
    "GCP",
    "Google Cloud",
    "Kubernetes",
    "Docker",
    "Terraform",
    "Python",
    "PowerShell",
    "PostgreSQL",
    "Kafka",
    "RabbitMQ",
}


@dataclass
class ToolTruthValidationResult:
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


def validate_tool_truth(
    *,
    base_resume: str,
    generated_resume: str,
    strict_tools: bool = False,
) -> ToolTruthValidationResult:
    base_tools = set(_extract_tools(base_resume))
    output_tools = set(_extract_tools(generated_resume))
    new_tools = sorted(output_tools - base_tools, key=str.lower)
    new_major_tools = [tool for tool in new_tools if tool in MAJOR_TOOL_KEYWORDS]

    errors: list[str] = []
    warnings: list[str] = []
    if new_major_tools and strict_tools:
        errors.append(f"Unsupported major tool(s) added: {', '.join(new_major_tools)}")
    elif new_tools:
        warnings.append(f"Tool(s) in output but not base resume: {', '.join(new_tools)}")

    passed = not errors
    details = {
        "base_tools": sorted(base_tools, key=str.lower),
        "output_tools": sorted(output_tools, key=str.lower),
        "new_tools": new_tools,
        "new_major_tools": new_major_tools,
        "strict_tools": strict_tools,
    }
    records = [
        ValidatorRecord(
            "tool_truth_validator",
            passed,
            "error" if errors else ("warning" if warnings else "info"),
            "Tool truth validation passed" if passed else "; ".join(errors),
            details,
        )
    ]
    return ToolTruthValidationResult(
        passed=passed,
        records=records,
        warnings=warnings,
        errors=errors,
        failure_type=None if passed else FailureType.TOOL_TRUTH_VIOLATION.value,
        details=details,
    )
