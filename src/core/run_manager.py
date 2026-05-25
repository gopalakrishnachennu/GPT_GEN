"""Phase 1 run package orchestration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.contracts.input_contract import ResumeGenerationInput
from src.contracts.output_contract import ResumeGenerationOutput, ValidationSummary
from src.core.file_manager import RunFileManager, RunPaths
from src.core.hash_utils import build_input_hashes, sha256_text
from src.core.status_manager import FailureType, RunStatus
from src.logging_setup import get_logger, log_step
from src.validators.input_validator import InputValidationResult

logger = get_logger("run_manager")


@dataclass
class RunPackage:
    input: ResumeGenerationInput
    prompt_text: str
    paths: RunPaths
    hashes: dict[str, str]
    validation: InputValidationResult


class RunManager:
    def __init__(self, root_dir: str | Path, runs_dir: str | Path = "runs") -> None:
        self.root_dir = Path(root_dir)
        self.files = RunFileManager(self.root_dir, runs_dir)

    def create_package(
        self,
        *,
        package: ResumeGenerationInput,
        prompt_text: str,
        validation: InputValidationResult,
    ) -> RunPackage:
        paths = self.files.create_run_paths(package.run_id)
        hashes = build_input_hashes(
            base_resume=package.base_resume,
            job_description=package.job_description,
            output_format=package.output_format,
            prompt_text=prompt_text,
        )

        self.files.write_json(paths.input_json, package.to_dict())
        self.files.write_text(paths.prompt_txt, prompt_text)
        self.files.write_text(paths.raw_output_txt, "")
        self.files.write_text(paths.final_output_txt, "")
        self.files.write_json(
            paths.result_json,
            ResumeGenerationOutput(
                run_id=package.run_id,
                consultant_id=package.consultant_id,
                job_id=package.job_id,
                status=RunStatus.PROMPT_READY.value if validation.passed else RunStatus.INPUT_VALIDATION_FAILED.value,
                validation=ValidationSummary(
                    input_passed=validation.passed,
                    warnings=[warning.message for warning in validation.warnings],
                    errors=[issue.message for issue in validation.issues],
                ),
                artifacts=paths.as_artifacts(),
            ).to_dict(),
        )
        self.files.write_json(
            paths.validation_report_json,
            {
                "run_id": package.run_id,
                "status": (
                    RunStatus.PROMPT_READY.value
                    if validation.passed
                    else RunStatus.INPUT_VALIDATION_FAILED.value
                ),
                "input_validation": validation.to_dict(),
                "output_validation": None,
            },
        )
        self.files.write_json(
            paths.metadata_json,
            self.build_metadata(
                package=package,
                status=RunStatus.PROMPT_READY.value if validation.passed else RunStatus.INPUT_VALIDATION_FAILED.value,
                hashes=hashes,
                artifacts=paths.as_artifacts(),
            ),
        )

        log_step(
            logger,
            "RUN",
            "Run package created",
            run_id=package.run_id,
            run_dir=str(paths.run_dir),
            validation_passed=validation.passed,
        )
        return RunPackage(package, prompt_text, paths, hashes, validation)

    @staticmethod
    def build_metadata(
        *,
        package: ResumeGenerationInput,
        status: str,
        hashes: dict[str, str],
        artifacts: dict[str, str],
        metrics: dict[str, Any] | None = None,
        failure_type: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        return {
            "run_id": package.run_id,
            "consultant_id": package.consultant_id,
            "consultant_name": package.consultant_name,
            "job_id": package.job_id,
            "job_title": package.job_title,
            "job_company": package.job_company,
            "market_role": package.market_role,
            "prompt_version": package.prompt_version,
            "project_name": package.project_name,
            "generation_mode": package.generation_mode,
            "status": status,
            "failure_type": failure_type,
            "error": error,
            "hashes": hashes,
            "artifacts": artifacts,
            "metrics": metrics or {},
        }

    def save_failure(
        self,
        run_package: RunPackage,
        *,
        status: str,
        failure_type: str,
        error: str,
        metrics: dict[str, Any] | None = None,
    ) -> None:
        paths = run_package.paths
        payload = {
            "run_id": run_package.input.run_id,
            "status": status,
            "failure_type": failure_type,
            "error": error,
            "input_validation": run_package.validation.to_dict(),
            "output_validation": None,
        }
        self.files.write_json(paths.validation_report_json, payload)
        summary = ValidationSummary(
            input_passed=run_package.validation.passed,
            warnings=[warning.message for warning in run_package.validation.warnings],
            errors=[issue.message for issue in run_package.validation.issues] or ([error] if error else []),
        )
        self.files.write_json(
            paths.result_json,
            ResumeGenerationOutput(
                run_id=run_package.input.run_id,
                consultant_id=run_package.input.consultant_id,
                job_id=run_package.input.job_id,
                status=status,
                validation=summary,
                metrics=metrics or {},
                artifacts=paths.as_artifacts(),
                error=error,
            ).to_dict(),
        )
        self.files.write_json(
            paths.metadata_json,
            self.build_metadata(
                package=run_package.input,
                status=status,
                hashes=run_package.hashes,
                artifacts=paths.as_artifacts(),
                metrics=metrics,
                failure_type=failure_type,
                error=error,
            ),
        )

    def save_success(
        self,
        run_package: RunPackage,
        *,
        raw_output: str,
        final_output: str,
        metrics: dict[str, Any],
        validation: ValidationSummary | None = None,
        status: str = RunStatus.VALIDATION_PASSED.value,
        failure_type: str | None = None,
        error: str | None = None,
        output_validation_report: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        validation = validation or ValidationSummary(input_passed=True)
        paths = run_package.paths
        output_hash = sha256_text(final_output)
        hashes = {**run_package.hashes, "output_hash": output_hash}

        self.files.write_text(paths.raw_output_txt, raw_output)
        self.files.write_text(paths.final_output_txt, final_output)
        report = {
            "run_id": run_package.input.run_id,
            "status": status,
            "failure_type": failure_type,
            "error": error,
            "input_validation": run_package.validation.to_dict(),
            "output_validation": output_validation_report or validation.to_dict(),
        }
        self.files.write_json(paths.validation_report_json, report)
        self.files.write_json(
            paths.result_json,
            ResumeGenerationOutput(
                run_id=run_package.input.run_id,
                consultant_id=run_package.input.consultant_id,
                job_id=run_package.input.job_id,
                status=status,
                resume_text=final_output,
                raw_output=raw_output,
                validation=validation,
                metrics=metrics,
                artifacts=paths.as_artifacts(),
                error=error,
            ).to_dict(),
        )
        metadata = self.build_metadata(
            package=run_package.input,
            status=status,
            hashes=hashes,
            artifacts=paths.as_artifacts(),
            metrics=metrics,
            failure_type=failure_type,
            error=error,
        )
        self.files.write_json(paths.metadata_json, metadata)
        return {"hashes": hashes, "metadata": metadata, "validation_report": report}


def first_failure_type(validation: InputValidationResult) -> str:
    if validation.issues:
        return validation.issues[0].failure_type or FailureType.UNKNOWN_ERROR.value
    return FailureType.UNKNOWN_ERROR.value
