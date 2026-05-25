from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.contracts.input_contract import ResumeGenerationInput
from src.core.output_pipeline import validate_generated_resume
from src.core.run_manager import RunManager
from src.core.status_manager import RunStatus
from src.validators.input_validator import InputValidationResult


BASE_RESUME = """Gopala Krishna Ch
214-837-8170 | chennugopal21@gmail.com | linkedin.com/gchennu
Houston, Texas

PROFESSIONAL EXPERIENCE
DevOps Engineer | United Health Group | Jul 2025 - Present
DevOps Engineer | Walmart, Inc. | Oct 2024 - May 2025

EDUCATION
Master's Degree in Information Technology | Wilmington University | Sep 2023 - May 2025
"""


FINAL_RESUME = """Gopala Krishna Ch
214-837-8170 | chennugopal21@gmail.com | linkedin.com/gchennu
Houston, Texas

PROFESSIONAL SUMMARY
------------------------------------------------------------
DevOps Engineer with experience supporting cloud infrastructure, Kubernetes, Terraform, CI/CD, and automation.

TECHNICAL SKILLS
------------------------------------------------------------
Cloud: AWS, Azure, GCP
DevOps: Kubernetes, Terraform, Docker, Helm, GitLab CI/CD
Observability: Datadog, Prometheus

PROFESSIONAL EXPERIENCE
------------------------------------------------------------
DevOps Engineer | United Health Group | Jul 2025 - Present
- Supported cloud infrastructure operations across automation and deployment workflows.
- Improved release support processes through CI/CD troubleshooting and team collaboration.
- Maintained operational visibility using monitoring and incident response practices.

DevOps Engineer | Walmart, Inc. | Oct 2024 - May 2025
- Supported containerized release workflows for application delivery teams.
- Troubleshot deployment issues across Linux, Docker, and Kubernetes environments.
- Collaborated with release teams to keep delivery processes reliable and repeatable.

EDUCATION
------------------------------------------------------------
Master's Degree in Information Technology | Wilmington University | Sep 2023 - May 2025
"""


CONFIG = {
    "validation": {
        "min_final_output_chars": 100,
        "max_final_output_chars": 5000,
        "require_fenced_code_block": False,
        "min_bullet_count": 4,
        "min_separator_count": 3,
        "strict_contact_facts": True,
        "strict_experience_facts": True,
        "strict_education_facts": True,
        "strict_certifications": True,
        "strict_tool_facts": False,
        "min_ats_score": 60,
        "needs_review_ats_score": 50,
        "max_same_bullet_start": 10,
        "max_generic_bullets": 10,
        "max_weak_starts": 10,
        "max_buzzword_hits": 10,
        "max_inflated_claims": 10,
    }
}


def _input_package() -> ResumeGenerationInput:
    return ResumeGenerationInput(
        run_id="run-test",
        consultant_id="consultant-1",
        job_id="job-1",
        market_role="Senior DevOps Engineer",
        project_id="resume_gen",
        project_name="Resume_GEN",
        project_url="https://chatgpt.com/g/g-p-resume/project",
        resolved_project_name="Resume_GEN",
        resolved_project_url="https://chatgpt.com/g/g-p-resume/project",
        output_format_profile="devops_terminal",
        project_type="resume",
        project_config_snapshot={
            "project_id": "resume_gen",
            "project_name": "Resume_GEN",
            "project_url": "https://chatgpt.com/g/g-p-resume/project",
            "prompt_version": "resume_prompt_v2",
            "output_format_profile": "devops_terminal",
            "project_type": "resume",
        },
        base_resume=BASE_RESUME,
        job_description="Requirements: AWS Azure GCP Kubernetes Terraform Docker GitLab CI/CD Datadog Prometheus.",
        output_format="Plain text resume format.",
        consultant_name="Gopala Krishna Ch",
    )


class PipelineContractTests(unittest.TestCase):
    def test_output_pipeline_returns_single_status_decision(self) -> None:
        result = validate_generated_resume(
            input_package=_input_package(),
            raw_output=FINAL_RESUME,
            config=CONFIG,
        )

        self.assertEqual(result.status, RunStatus.VALIDATION_PASSED.value)
        self.assertIsNone(result.failure_type)
        self.assertTrue(result.summary.locked_facts_passed)
        self.assertGreaterEqual(result.summary.ats_score or 0, 60)

    def test_run_manager_writes_result_contract_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manager = RunManager(tmp, "runs")
            package = manager.create_package(
                package=_input_package(),
                prompt_text="prompt",
                validation=InputValidationResult(passed=True),
            )
            manager.save_success(
                package,
                raw_output=FINAL_RESUME,
                final_output=FINAL_RESUME,
                metrics={"attempts": 1},
                status=RunStatus.VALIDATION_PASSED.value,
            )

            result_payload = json.loads(Path(package.paths.result_json).read_text(encoding="utf-8"))
            self.assertEqual(result_payload["run_id"], "run-test")
            self.assertEqual(result_payload["status"], RunStatus.VALIDATION_PASSED.value)
            self.assertEqual(result_payload["resume_text"], FINAL_RESUME)
            self.assertEqual(result_payload["project"]["project_id"], "resume_gen")
            self.assertEqual(result_payload["project"]["output_format_profile"], "devops_terminal")


if __name__ == "__main__":
    unittest.main()
