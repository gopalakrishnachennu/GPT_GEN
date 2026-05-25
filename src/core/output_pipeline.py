"""Central output validation pipeline for generated resumes."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from src.contracts.input_contract import ResumeGenerationInput
from src.contracts.output_contract import ValidationSummary
from src.core.status_manager import RunStatus
from src.validators.ats_validator import validate_ats_alignment
from src.validators.locked_facts_validator import LockedFactsConfig, validate_locked_facts
from src.validators.output_validator import OutputValidationConfig, ValidatorRecord, validate_resume_output
from src.validators.quality_validator import QualityValidationConfig, validate_resume_quality
from src.validators.tool_truth_validator import validate_tool_truth


@dataclass
class OutputPipelineResult:
    """Decision package from all post-generation validators."""

    status: str
    failure_type: str | None
    error_message: str | None
    final_output: str
    summary: ValidationSummary
    report: dict[str, Any]
    records: list[ValidatorRecord] = field(default_factory=list)


def _output_validation_config(config: dict[str, Any]) -> OutputValidationConfig:
    validation = config.get("validation", {})
    return OutputValidationConfig(
        min_chars=validation.get("min_final_output_chars", 1000),
        max_chars=validation.get("max_final_output_chars", 12000),
        require_code_block=validation.get("require_fenced_code_block", False),
        min_bullet_count=validation.get("min_bullet_count", 6),
        min_separator_count=validation.get("min_separator_count", 3),
    )


def _locked_facts_config(config: dict[str, Any]) -> LockedFactsConfig:
    validation = config.get("validation", {})
    return LockedFactsConfig(
        strict_contact=validation.get("strict_contact_facts", True),
        strict_experience=validation.get("strict_experience_facts", True),
        strict_education=validation.get("strict_education_facts", True),
        strict_certifications=validation.get("strict_certifications", True),
        strict_tools=validation.get("strict_tool_facts", False),
    )


def _quality_config(config: dict[str, Any]) -> QualityValidationConfig:
    validation = config.get("validation", {})
    return QualityValidationConfig(
        max_same_bullet_start=validation.get("max_same_bullet_start", 3),
        max_generic_bullets=validation.get("max_generic_bullets", 2),
        max_weak_starts=validation.get("max_weak_starts", 2),
        max_buzzword_hits=validation.get("max_buzzword_hits", 0),
        max_inflated_claims=validation.get("max_inflated_claims", 0),
    )


def validate_generated_resume(
    *,
    input_package: ResumeGenerationInput,
    raw_output: str,
    config: dict[str, Any],
) -> OutputPipelineResult:
    """Run every post-generation validator and make one status decision."""

    output_validation = validate_resume_output(
        raw_output,
        candidate_name=input_package.consultant_name,
        config=_output_validation_config(config),
    )

    report = output_validation.to_report()
    records = list(output_validation.records)
    locked_validation = None
    tool_truth_validation = None
    ats_validation = None
    quality_validation = None

    if output_validation.passed:
        locked_validation = validate_locked_facts(
            base_resume=input_package.base_resume,
            generated_resume=output_validation.final_output,
            config=_locked_facts_config(config),
        )
        output_validation.summary.locked_facts_passed = locked_validation.passed
        output_validation.summary.warnings.extend(locked_validation.warnings)
        output_validation.summary.errors.extend(locked_validation.errors)
        records.extend(locked_validation.records)
        report["locked_facts_validation"] = locked_validation.to_report()

        validation_cfg = config.get("validation", {})
        tool_truth_validation = validate_tool_truth(
            base_resume=input_package.base_resume,
            generated_resume=output_validation.final_output,
            strict_tools=validation_cfg.get("strict_tool_facts", False),
        )
        output_validation.summary.tool_truth_passed = tool_truth_validation.passed
        output_validation.summary.warnings.extend(tool_truth_validation.warnings)
        output_validation.summary.errors.extend(tool_truth_validation.errors)
        records.extend(tool_truth_validation.records)
        report["tool_truth_validation"] = tool_truth_validation.to_report()

        ats_validation = validate_ats_alignment(
            job_description=input_package.job_description,
            generated_resume=output_validation.final_output,
            min_score=validation_cfg.get("min_ats_score", 75),
            needs_review_score=validation_cfg.get("needs_review_ats_score", 65),
        )
        output_validation.summary.ats_passed = ats_validation.passed
        output_validation.summary.ats_score = ats_validation.score
        output_validation.summary.warnings.extend(ats_validation.warnings)
        output_validation.summary.errors.extend(ats_validation.errors)
        records.extend(ats_validation.records)
        report["ats_validation"] = ats_validation.to_report()

        quality_validation = validate_resume_quality(
            output_validation.final_output,
            config=_quality_config(config),
        )
        output_validation.summary.quality_passed = quality_validation.passed
        output_validation.summary.warnings.extend(quality_validation.warnings)
        output_validation.summary.errors.extend(quality_validation.errors)
        records.extend(quality_validation.records)
        report["quality_validation"] = quality_validation.to_report()

    if not output_validation.passed:
        status = RunStatus.OUTPUT_VALIDATION_FAILED.value
        failure_type = output_validation.failure_type
    elif locked_validation and not locked_validation.passed:
        status = RunStatus.LOCKED_FACTS_FAILED.value
        failure_type = locked_validation.failure_type
    elif tool_truth_validation and not tool_truth_validation.passed:
        status = RunStatus.LOCKED_FACTS_FAILED.value
        failure_type = tool_truth_validation.failure_type
    elif ats_validation and ats_validation.errors:
        status = RunStatus.ATS_VALIDATION_FAILED.value
        failure_type = ats_validation.failure_type
    elif quality_validation and not quality_validation.passed:
        status = RunStatus.OUTPUT_VALIDATION_FAILED.value
        failure_type = quality_validation.failure_type
    elif ats_validation and ats_validation.warnings:
        status = RunStatus.NEEDS_REVIEW.value
        failure_type = None
    elif quality_validation and quality_validation.warnings:
        status = RunStatus.NEEDS_REVIEW.value
        failure_type = None
    elif input_package.metadata.get("prompt_injection_risk") == "medium":
        status = RunStatus.NEEDS_REVIEW.value
        failure_type = None
    else:
        status = RunStatus.VALIDATION_PASSED.value
        failure_type = None

    error_message = "; ".join(output_validation.summary.errors) if output_validation.summary.errors else None
    report["summary"] = output_validation.summary.to_dict()

    return OutputPipelineResult(
        status=status,
        failure_type=failure_type,
        error_message=error_message,
        final_output=output_validation.final_output,
        summary=output_validation.summary,
        report=report,
        records=records,
    )
