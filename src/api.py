"""HTTP API for the local resume-generation worker."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.contracts.input_contract import ResumeGenerationInput
from src.core.project_registry import ProjectResolutionError, apply_resolved_project, resolve_project
from src.db import RunStore
from src.prompt_builder import load_config
from src.ui.routes import UI_ROOT, create_ui_router


class GenerateResumeRequest(BaseModel):
    run_id: str | None = None
    project_id: str | None = None
    consultant_id: str
    consultant_name: str | None = None
    market_role: str
    job_id: str
    job_title: str | None = None
    job_company: str | None = None
    job_location: str | None = None
    base_resume: str
    job_description: str
    output_format: str
    strict_locked_facts: bool = True
    force_regenerate: bool = False
    callback_url: str | None = None
    priority: int | None = None
    max_attempts: int | None = None
    metadata: dict[str, Any] | None = None

    model_config = ConfigDict(extra="forbid")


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
    app.mount("/ui/static", StaticFiles(directory=str(UI_ROOT / "static")), name="ui-static")
    app.include_router(create_ui_router(config, store, ROOT))

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "db_path": str(store.db_path)}

    @app.post("/generate-resume")
    def generate_resume(payload: dict[str, Any]) -> dict[str, Any]:
        if "project_url" in payload:
            raise HTTPException(
                status_code=422,
                detail="project_url is not allowed in public API requests. Use project_id.",
            )
        try:
            request = GenerateResumeRequest.model_validate(payload)
            request_payload = request.model_dump(exclude_none=True)
            package = ResumeGenerationInput.from_dict(request_payload)
            apply_resolved_project(package, resolve_project(config, package))
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.errors()) from exc
        except (TypeError, ProjectResolutionError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        package.metadata.setdefault("request_source", "api")
        package.metadata.setdefault("generation_reason", "api")

        input_path = _queue_input_dir(config) / f"input_{package.run_id}.json"
        input_path.write_text(package.to_json(), encoding="utf-8")

        queue_cfg = config.get("worker", {})
        queue_id = store.enqueue_run(
            run_uid=package.run_id,
            input_json_path=str(input_path),
            priority=int(request.priority or queue_cfg.get("default_priority", 100)),
            max_attempts=int(request.max_attempts or queue_cfg.get("max_job_attempts", 1)),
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
            "project_id": run.get("project_id"),
            "project_name": run.get("project_name"),
            "project_url": run.get("project_url"),
            "output_format_profile": run.get("output_format_profile"),
            "project_type": run.get("project_type"),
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
            "project_id": run.get("project_id"),
            "project_name": run.get("project_name"),
            "project_url": run.get("project_url"),
            "output_format_profile": run.get("output_format_profile"),
            "project_type": run.get("project_type"),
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
