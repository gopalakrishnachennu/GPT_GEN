from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from src.api import create_app


def _write_config(tmp: str) -> Path:
    root = Path(tmp)
    config = {
        "chatgpt": {
            "default_project": "resume_gen",
            "project_url": "https://chatgpt.com/g/g-p-example/project",
            "project_name": "Resume_GEN",
        },
        "projects": {
            "resume_gen": {
                "project_url": "https://chatgpt.com/g/g-p-example/project",
                "project_name": "Resume_GEN",
                "prompt_version": "resume_prompt_v2",
                "output_format_profile": "devops_terminal",
                "project_type": "resume",
                "enabled": True,
                "allowed_market_roles": ["DevOps Engineer"],
            },
            "sales_resume_gen": {
                "project_url": "https://chatgpt.com/g/g-p-sales/project",
                "project_name": "Sales_Resume_GEN",
                "prompt_version": "sales_prompt_v1",
                "output_format_profile": "sales_terminal",
                "project_type": "resume",
                "enabled": True,
                "allowed_market_roles": ["Sales Executive"],
            },
        },
        "browser": {
            "profile_dir": str(root / ".browser_profile"),
        },
        "storage": {
            "db_path": str(root / "chatgen.db"),
            "runs_dir": str(root / "runs"),
            "runtime_dir": str(root / ".runtime"),
            "queue_inputs_dir": str(root / ".runtime" / "queue_inputs"),
        },
        "worker": {
            "default_priority": 100,
            "max_job_attempts": 2,
        },
        "integrations": {
            "consulting_app": {
                "callback_url": "",
                "callback_timeout_seconds": 1,
            }
        },
        "prompt": {
            "sections": [],
        },
        "logging": {
            "dir": str(root / "logs"),
            "console": False,
            "file": False,
        },
    }
    path = root / "config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


class ApiSmokeTests(unittest.TestCase):
    def test_health_and_generate_resume_enqueue_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)

            health = client.get("/health")
            self.assertEqual(health.status_code, 200)
            self.assertEqual(health.json()["status"], "ok")

            payload = {
                "run_id": "api-smoke-run",
                "project_id": "resume_gen",
                "consultant_id": "consultant-1",
                "consultant_name": "Example Candidate",
                "job_id": "job-1",
                "market_role": "DevOps Engineer",
                "base_resume": "Example Candidate\nexample@example.com\nDevOps Engineer | Example Company | Jan 2020 - Present",
                "job_description": "Need a DevOps Engineer with cloud, CI/CD, automation, Docker, Kubernetes, and Terraform experience.",
                "output_format": "Plain text resume format with summary, skills, experience, and education.",
                "callback_url": "http://127.0.0.1:9000/callback",
            }
            response = client.post("/generate-resume", json=payload)
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["run_id"], "api-smoke-run")
            self.assertEqual(body["status"], "QUEUED")
            self.assertTrue(Path(body["input_json_path"]).exists())
            input_text = Path(body["input_json_path"]).read_text(encoding="utf-8")
            self.assertIn("resume_gen", input_text)
            self.assertIn("resolved_project_url", input_text)
            self.assertIn("project_config_snapshot", input_text)

            queued = client.get("/runs/api-smoke-run")
            self.assertEqual(queued.status_code, 200)
            self.assertEqual(queued.json()["status"], "QUEUED")

    def test_ui_dashboard_and_create_run_page_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)

            dashboard = client.get("/ui/dashboard")
            self.assertEqual(dashboard.status_code, 200)
            self.assertIn("Dashboard", dashboard.text)

            create = client.get("/ui/runs/new")
            self.assertEqual(create.status_code, 200)
            self.assertIn("Create New Run", create.text)
            self.assertIn("resume_gen", create.text)

    def test_ui_create_run_submits_to_queue(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)

            response = client.post(
                "/ui/runs/new",
                data={
                    "project_id": "resume_gen",
                    "consultant_id": "consultant-1",
                    "consultant_name": "Example Candidate",
                    "market_role": "DevOps Engineer",
                    "job_id": "job-1",
                    "job_title": "DevOps Engineer",
                    "job_company": "Example Co",
                    "job_location": "Remote",
                    "base_resume": "Example Candidate\nexample@example.com\nDevOps Engineer | Example Company | Jan 2020 - Present",
                    "job_description": "Need a DevOps Engineer with cloud, CI/CD, automation, Docker, Kubernetes, and Terraform experience.",
                    "output_format": "Plain text resume format with summary, skills, experience, and education.",
                    "strict_locked_facts": "on",
                    "priority": "100",
                },
                follow_redirects=False,
            )
            self.assertEqual(response.status_code, 303)

            queue = client.get("/queue")
            self.assertEqual(queue.status_code, 200)
            self.assertEqual(queue.json()["items"][0]["status"], "QUEUED")

            run_id = queue.json()["items"][0]["run_uid"]
            detail = client.get(f"/ui/runs/{run_id}")
            self.assertEqual(detail.status_code, 200)
            self.assertIn("consultant-1", detail.text)
            self.assertIn("Prompt Preview", detail.text)

    def test_generate_resume_rejects_unknown_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)
            response = client.post(
                "/generate-resume",
                json={
                    "project_id": "unknown_project",
                    "consultant_id": "consultant-1",
                    "job_id": "job-1",
                    "market_role": "DevOps Engineer",
                    "base_resume": "resume",
                    "job_description": "job",
                    "output_format": "format",
                },
            )
            self.assertEqual(response.status_code, 422)

    def test_generate_resume_rejects_project_url(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)
            response = client.post(
                "/generate-resume",
                json={
                    "project_url": "https://chatgpt.com/g/g-p-example/project",
                    "consultant_id": "consultant-1",
                    "job_id": "job-1",
                    "market_role": "DevOps Engineer",
                    "base_resume": "resume",
                    "job_description": "job",
                    "output_format": "format",
                },
            )
            self.assertEqual(response.status_code, 422)
            self.assertEqual(
                response.json()["detail"],
                "project_url is not allowed in public API requests. Use project_id.",
            )

    def test_generate_resume_rejects_unknown_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)
            response = client.post(
                "/generate-resume",
                json={
                    "consultant_id": "consultant-1",
                    "job_id": "job-1",
                    "market_role": "DevOps Engineer",
                    "base_resume": "resume",
                    "job_description": "job",
                    "output_format": "format",
                    "unexpected": "value",
                },
            )
            self.assertEqual(response.status_code, 422)

    def test_generate_resume_uses_default_project_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)
            response = client.post(
                "/generate-resume",
                json={
                    "consultant_id": "consultant-1",
                    "job_id": "job-1",
                    "market_role": "DevOps Engineer",
                    "base_resume": "resume",
                    "job_description": "job",
                    "output_format": "format",
                },
            )
            self.assertEqual(response.status_code, 200)
            input_text = Path(response.json()["input_json_path"]).read_text(encoding="utf-8")
            self.assertIn('"project_id": "resume_gen"', input_text)

    def test_generate_resume_rejects_disallowed_market_role(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = create_app(_write_config(tmp))
            client = TestClient(app)
            response = client.post(
                "/generate-resume",
                json={
                    "project_id": "resume_gen",
                    "consultant_id": "consultant-1",
                    "job_id": "job-1",
                    "market_role": "Sales Executive",
                    "base_resume": "resume",
                    "job_description": "job",
                    "output_format": "format",
                },
            )
            self.assertEqual(response.status_code, 422)


if __name__ == "__main__":
    unittest.main()
