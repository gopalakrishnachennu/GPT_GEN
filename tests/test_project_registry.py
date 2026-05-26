from __future__ import annotations

import unittest

from src.contracts.input_contract import ResumeGenerationInput
from src.core.project_registry import (
    ProjectResolutionError,
    apply_resolved_project,
    resolve_project,
)


CONFIG = {
    "chatgpt": {
        "default_project": "resume_gen",
        "project_url": "https://chatgpt.com/legacy/project",
        "project_name": "Legacy Resume_GEN",
    },
    "projects": {
        "resume_gen": {
            "project_name": "Resume_GEN",
            "project_url": "https://chatgpt.com/g/g-p-resume-gen/project",
            "prompt_version": "resume_prompt_v2",
            "output_format_profile": "devops_terminal",
            "project_type": "resume",
            "enabled": True,
            "allowed_market_roles": ["DevOps Engineer", "Cloud Engineer"],
        },
        "sales_resume_gen": {
            "project_name": "Sales_Resume_GEN",
            "project_url": "https://chatgpt.com/g/g-p-sales-gen/project",
            "prompt_version": "sales_prompt_v1",
            "output_format_profile": "sales_terminal",
            "project_type": "resume",
            "enabled": True,
            "allowed_market_roles": ["Sales Executive"],
        },
        "disabled_gen": {
            "project_name": "Disabled_GEN",
            "project_url": "https://chatgpt.com/g/g-p-disabled-gen/project",
            "prompt_version": "disabled_prompt_v1",
            "output_format_profile": "disabled_terminal",
            "project_type": "resume",
            "enabled": False,
        },
    },
}


def _package(project_id: str | None = None, market_role: str = "DevOps Engineer") -> ResumeGenerationInput:
    return ResumeGenerationInput(
        run_id="run-1",
        consultant_id="c1",
        job_id="j1",
        market_role=market_role,
        base_resume="resume",
        job_description="job",
        output_format="format",
        project_id=project_id,
    )


class ProjectRegistryTests(unittest.TestCase):
    def test_resolves_default_project(self) -> None:
        package = _package()
        resolved = resolve_project(CONFIG, package)
        apply_resolved_project(package, resolved)

        self.assertEqual(package.project_id, "resume_gen")
        self.assertEqual(package.project_name, "Resume_GEN")
        self.assertEqual(package.resolved_project_url, "https://chatgpt.com/g/g-p-resume-gen/project")
        self.assertEqual(package.output_format_profile, "devops_terminal")
        self.assertIn("resolved_at", package.project_config_snapshot)

    def test_resolves_explicit_project(self) -> None:
        package = _package("sales_resume_gen", market_role="Sales Executive")
        resolved = resolve_project(CONFIG, package)

        self.assertEqual(resolved.project_id, "sales_resume_gen")
        self.assertEqual(resolved.project_name, "Sales_Resume_GEN")
        self.assertEqual(resolved.prompt_version, "sales_prompt_v1")

    def test_rejects_unknown_project(self) -> None:
        with self.assertRaises(ProjectResolutionError):
            resolve_project(CONFIG, _package("missing_project"))

    def test_rejects_disabled_project(self) -> None:
        with self.assertRaises(ProjectResolutionError):
            resolve_project(CONFIG, _package("disabled_gen"))

    def test_rejects_market_role_not_allowed(self) -> None:
        with self.assertRaises(ProjectResolutionError):
            resolve_project(CONFIG, _package("sales_resume_gen", market_role="DevOps Engineer"))

    def test_market_role_matching_is_case_insensitive(self) -> None:
        resolved = resolve_project(CONFIG, _package("resume_gen", market_role="Devops Engineer"))
        self.assertEqual(resolved.project_id, "resume_gen")

    def test_rejects_invalid_project_url(self) -> None:
        config = {
            "chatgpt": {"default_project": "bad"},
            "projects": {
                "bad": {
                    "project_name": "Bad",
                    "project_url": "https://evil-site.com/project",
                    "prompt_version": "v1",
                    "output_format_profile": "terminal",
                    "project_type": "resume",
                    "enabled": True,
                }
            },
        }
        with self.assertRaises(ProjectResolutionError):
            resolve_project(config, _package("bad"))

    def test_rejects_missing_output_profile(self) -> None:
        config = {
            "chatgpt": {"default_project": "bad"},
            "projects": {
                "bad": {
                    "project_name": "Bad",
                    "project_url": "https://chatgpt.com/g/g-p-bad/project",
                    "prompt_version": "v1",
                    "project_type": "resume",
                    "enabled": True,
                }
            },
        }
        with self.assertRaises(ProjectResolutionError):
            resolve_project(config, _package("bad"))

    def test_legacy_config_fallback_still_works(self) -> None:
        config = {
            "chatgpt": {
                "project_url": "https://chatgpt.com/g/g-p-legacy/project",
                "project_name": "Legacy",
            }
        }
        resolved = resolve_project(config, _package())
        self.assertEqual(resolved.project_id, "default")
        self.assertEqual(resolved.project_name, "Legacy")


if __name__ == "__main__":
    unittest.main()
