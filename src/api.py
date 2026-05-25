"""HTTP API for the local resume-generation worker."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.contracts.input_contract import ResumeGenerationInput
from src.db import RunStore
from src.prompt_builder import load_config


def _load_store(config: dict[str, Any]) -> RunStore:
    return RunStore(Path(config["storage"]["db_path"]))


def _queue_input_dir(config: dict[str, Any]) -> Path:
    queue_dir = Path(config.get("storage", {}).get("queue_inputs_dir", ".runtime/queue_inputs"))
    if not queue_dir.is_absolute():
        queue_dir = ROOT / queue_dir
    queue_dir.mkdir(parents=True, exist_ok=True)
    return queue_dir


def _run_artifacts(run: dict[str, Any]) -> dict[str, str]:
    metrics = json.loads(run.get("metrics_json") or "{}")
    artifacts = metrics.get("artifacts", {})
    return artifacts if isinstance(artifacts, dict) else {}


def _load_result_json(run: dict[str, Any]) -> dict[str, Any] | None:
    artifacts = _run_artifacts(run)
    result_path = artifacts.get("result_json")
    if result_path and Path(result_path).exists():
        return json.loads(Path(result_path).read_text(encoding="utf-8"))
    return None


def create_app(config_path: str | Path = ROOT / "config.yaml") -> FastAPI:
    config = load_config(Path(config_path))
    store = _load_store(config)
    app = FastAPI(title="Chat-GEN Local Worker API", version="1.0")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "db_path": str(store.db_path)}

    @app.post("/generate-resume")
    def generate_resume(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            package = ResumeGenerationInput.from_dict(payload)
        except TypeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not package.project_name:
            package.project_name = config["chatgpt"]["project_name"]
        package.metadata.setdefault("request_source", "api")
        package.metadata.setdefault("generation_reason", "api")

        input_path = _queue_input_dir(config) / f"input_{package.run_id}.json"
        input_path.write_text(package.to_json(), encoding="utf-8")

        queue_cfg = config.get("worker", {})
        queue_id = store.enqueue_run(
            run_uid=package.run_id,
            input_json_path=str(input_path),
            priority=int(payload.get("priority", queue_cfg.get("default_priority", 100))),
            max_attempts=int(payload.get("max_attempts", queue_cfg.get("max_job_attempts", 1))),
        )
        return {
            "run_id": package.run_id,
            "queue_id": queue_id,
            "status": "QUEUED",
            "input_json_path": str(input_path),
        }

    @app.get("/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        run = store.get_run(int(run_id)) if run_id.isdigit() else store.get_run_by_uid(run_id)
        if run is None:
            queued = next((item for item in store.list_queue(limit=200) if item["run_uid"] == run_id), None)
            if queued:
                return {"run_id": run_id, "status": queued["status"], "queue": queued}
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

        result_payload = _load_result_json(run)
        return {
            "run_id": run.get("run_uid"),
            "db_id": run.get("id"),
            "status": run.get("status"),
            "failure_type": run.get("failure_type"),
            "error_message": run.get("error_message"),
            "consultant_id": run.get("consultant_id"),
            "job_id": run.get("job_id"),
            "artifacts": _run_artifacts(run),
            "result": result_payload,
        }

    @app.get("/runs/{run_id}/output")
    def get_run_output(run_id: str) -> dict[str, Any]:
        run = store.get_run(int(run_id)) if run_id.isdigit() else store.get_run_by_uid(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

        result_payload = _load_result_json(run)
        if result_payload:
            return result_payload
        return {
            "run_id": run.get("run_uid"),
            "consultant_id": run.get("consultant_id"),
            "job_id": run.get("job_id"),
            "status": run.get("status"),
            "resume_text": run.get("output_text"),
            "error": run.get("error_message"),
            "artifacts": _run_artifacts(run),
        }

    @app.get("/queue")
    def list_queue() -> dict[str, Any]:
        return {"items": store.list_queue(limit=200)}

    @app.get("/callbacks")
    def list_callbacks() -> dict[str, Any]:
        return {"items": store.list_callbacks(limit=200)}

    return app


app = create_app()
