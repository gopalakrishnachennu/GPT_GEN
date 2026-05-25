from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.db import RunRecord, RunStore


class DBQueueTests(unittest.TestCase):
    def test_queue_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chatgen.db"
            store = RunStore(db_path)
            queue_id = store.enqueue_run(run_uid="run-1", input_json_path="/tmp/input.json", priority=10, max_attempts=2)
            queued = store.get_next_queued()
            self.assertIsNotNone(queued)
            self.assertEqual(queued["id"], queue_id)
            store.update_queue_status(queue_id, status="RUNNING")
            running = store.list_queue()[0]
            self.assertEqual(running["attempts"], 1)
            store.update_queue_status(queue_id, status="DONE")
            rows = store.list_queue()
            self.assertEqual(rows[0]["status"], "DONE")

    def test_requeue_failed_until_max_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chatgen.db"
            store = RunStore(db_path)
            queue_id = store.enqueue_run(run_uid="run-1", input_json_path="/tmp/input.json", max_attempts=2)
            store.update_queue_status(queue_id, status="RUNNING")
            store.update_queue_status(queue_id, status="FAILED", error_message="temporary")

            self.assertEqual(store.requeue_retryable_failed(), 1)
            self.assertEqual(store.get_next_queued()["id"], queue_id)

            store.update_queue_status(queue_id, status="RUNNING")
            store.update_queue_status(queue_id, status="FAILED", error_message="permanent")
            self.assertEqual(store.requeue_retryable_failed(), 0)
            self.assertEqual(store.list_queue()[0]["status"], "DEAD")

    def test_callback_delivery_retry_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chatgen.db"
            store = RunStore(db_path)
            delivery_id = store.enqueue_callback(
                run_uid="run-1",
                callback_url="http://localhost/callback",
                payload_json='{"run_id":"run-1"}',
                max_attempts=2,
                error_message="first failure",
            )
            due = store.get_next_callback_due()
            self.assertIsNotNone(due)
            self.assertEqual(due["id"], delivery_id)

            store.update_callback_delivery(delivery_id, delivered=False, error_message="still down", retry_delay_seconds=0)
            due = store.get_next_callback_due()
            self.assertIsNotNone(due)
            self.assertEqual(due["status"], "RETRYING")

            store.update_callback_delivery(delivery_id, delivered=True, status_code=200)
            self.assertIsNone(store.get_next_callback_due())
            self.assertEqual(store.list_callbacks()[0]["status"], "DELIVERED")

    def test_duplicate_success_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chatgen.db"
            store = RunStore(db_path)
            record = RunRecord(
                run_uid="run-1",
                consultant_id="c1",
                job_id="j1",
                project_id="resume_gen",
                prompt_version="v1",
                project_url="u",
                project_name="p",
                jd_text="jd",
                base_resume_text="resume",
                output_format_text="fmt",
                prompt_text="prompt",
                status="NEEDS_REVIEW",
                base_resume_hash="bh",
                jd_hash="jh",
                output_format_hash="oh",
                output_format_profile="devops_terminal",
                duplicate_key="dup-1",
            )
            store.create_run(record)
            dup = store.find_duplicate_success(
                consultant_id="c1",
                job_id="j1",
                base_resume_hash="bh",
                jd_hash="jh",
                output_format_hash="oh",
                prompt_version="v1",
                project_id="resume_gen",
                output_format_profile="devops_terminal",
                duplicate_key="dup-1",
            )
            self.assertIsNotNone(dup)
            self.assertEqual(dup["duplicate_key"], "dup-1")

    def test_duplicate_success_lookup_is_project_aware(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chatgen.db"
            store = RunStore(db_path)
            store.create_run(
                RunRecord(
                    run_uid="run-1",
                    consultant_id="c1",
                    job_id="j1",
                    project_id="resume_gen",
                    prompt_version="v1",
                    project_url="u",
                    project_name="p",
                    jd_text="jd",
                    base_resume_text="resume",
                    output_format_text="fmt",
                    prompt_text="prompt",
                    status="VALIDATION_PASSED",
                    base_resume_hash="bh",
                    jd_hash="jh",
                    output_format_hash="oh",
                    output_format_profile="devops_terminal",
                    duplicate_key="dup-1",
                )
            )
            dup = store.find_duplicate_success(
                consultant_id="c1",
                job_id="j1",
                base_resume_hash="bh",
                jd_hash="jh",
                output_format_hash="oh",
                prompt_version="v1",
                project_id="other_project",
                output_format_profile="devops_terminal",
                duplicate_key="dup-other",
            )
            self.assertIsNone(dup)

    def test_duplicate_success_lookup_is_output_profile_aware(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chatgen.db"
            store = RunStore(db_path)
            store.create_run(
                RunRecord(
                    run_uid="run-1",
                    consultant_id="c1",
                    job_id="j1",
                    project_id="resume_gen",
                    prompt_version="v1",
                    project_url="u",
                    project_name="p",
                    jd_text="jd",
                    base_resume_text="resume",
                    output_format_text="fmt",
                    prompt_text="prompt",
                    status="VALIDATION_PASSED",
                    base_resume_hash="bh",
                    jd_hash="jh",
                    output_format_hash="oh",
                    output_format_profile="devops_terminal",
                    duplicate_key="devops-key",
                )
            )
            dup = store.find_duplicate_success(
                consultant_id="c1",
                job_id="j1",
                base_resume_hash="bh",
                jd_hash="jh",
                output_format_hash="oh",
                prompt_version="v1",
                project_id="resume_gen",
                output_format_profile="sales_terminal",
                duplicate_key="sales-key",
            )
            self.assertIsNone(dup)

    def test_run_stores_project_audit_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "chatgen.db"
            store = RunStore(db_path)
            run_id = store.create_run(
                RunRecord(
                    run_uid="run-1",
                    consultant_id="c1",
                    job_id="j1",
                    project_id="resume_gen",
                    prompt_version="v1",
                    project_url="https://chatgpt.com/g/g-p-resume/project",
                    project_name="Resume_GEN",
                    output_format_profile="devops_terminal",
                    project_type="resume",
                    project_config_snapshot_json='{"project_id":"resume_gen"}',
                    duplicate_key="dup-1",
                    jd_text="jd",
                    base_resume_text="resume",
                    output_format_text="fmt",
                    prompt_text="prompt",
                    status="VALIDATION_PASSED",
                )
            )
            row = store.get_run(run_id)
            self.assertEqual(row["project_id"], "resume_gen")
            self.assertEqual(row["output_format_profile"], "devops_terminal")
            self.assertEqual(row["project_type"], "resume")
            self.assertEqual(row["duplicate_key"], "dup-1")


if __name__ == "__main__":
    unittest.main()
