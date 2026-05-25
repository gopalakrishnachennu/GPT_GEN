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
            "project_url": "https://chatgpt.com/example/project",
            "project_name": "Resume_GEN",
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

            queued = client.get("/runs/api-smoke-run")
            self.assertEqual(queued.status_code, 200)
            self.assertEqual(queued.json()["status"], "QUEUED")


if __name__ == "__main__":
    unittest.main()
