"""Jinja-based internal UI routes for Chat-GEN."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from src.contracts.input_contract import ResumeGenerationInput
from src.core.project_registry import ProjectResolutionError, apply_resolved_project, resolve_project
from src.db import RunStore
from src.prompt_builder import build_prompt_from_package

UI_ROOT = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(UI_ROOT / "templates"))


def create_ui_router(config: dict[str, Any], store: RunStore, root: Path) -> APIRouter:
    router = APIRouter(prefix="/ui", tags=["ui"])

    @router.get("/")
    def ui_root() -> RedirectResponse:
        return RedirectResponse("/ui/dashboard", status_code=303)

    @router.get("/dashboard")
    def dashboard(request: Request):
        runs = store.list_runs(limit=50)
        queue = store.list_queue(limit=100)
        callbacks = store.list_callbacks(limit=20)
        stats = _build_stats(runs, queue)
        return _render(
            request,
            "dashboard.html",
            {
                "request": request,
                "stats": stats,
                "recent_runs": runs[:10],
                "queue": queue[:10],
                "callbacks": callbacks[:5],
            },
        )

    @router.get("/runs")
    def runs(request: Request):
        return _render(request, "runs.html", {"runs": store.list_runs(limit=200)})

    @router.get("/runs/new")
    def new_run(request: Request):
        return _render(
            request,
            "create_run.html",
            {
                "projects": _project_options(config),
                "market_roles": _market_role_options(config),
                "defaults": _default_output_format(root),
                "error": None,
            },
        )

    @router.post("/runs/new")
    async def create_run(
        request: Request,
        project_id: str = Form(""),
        consultant_id: str = Form(...),
        consultant_name: str = Form(""),
        market_role: str = Form(...),
        job_id: str = Form(...),
        job_title: str = Form(""),
        job_company: str = Form(""),
        job_location: str = Form(""),
        base_resume: str = Form(...),
        job_description: str = Form(...),
        output_format: str = Form(...),
        strict_locked_facts: str | None = Form(None),
        force_regenerate: str | None = Form(None),
        priority: int = Form(100),
    ):
        package = ResumeGenerationInput.from_dict(
            {
                "run_id": str(uuid.uuid4()),
                "project_id": project_id or None,
                "consultant_id": consultant_id,
                "consultant_name": consultant_name or None,
                "market_role": market_role,
                "job_id": job_id,
                "job_title": job_title or None,
                "job_company": job_company or None,
                "job_location": job_location or None,
                "base_resume": base_resume,
                "job_description": job_description,
                "output_format": output_format,
                "strict_locked_facts": strict_locked_facts == "on",
                "force_regenerate": force_regenerate == "on",
                "metadata": {"request_source": "ui", "generation_reason": "ui"},
            }
        )
        try:
            apply_resolved_project(package, resolve_project(config, package))
        except ProjectResolutionError as exc:
            return _render(
                request,
                "create_run.html",
                {
                    "projects": _project_options(config),
                    "market_roles": _market_role_options(config),
                    "defaults": {
                        "base_resume": base_resume,
                        "job_description": job_description,
                        "output_format": output_format,
                    },
                    "error": str(exc),
                },
                status_code=422,
            )

        queue_dir = _queue_input_dir(config, root)
        input_path = queue_dir / f"input_{package.run_id}.json"
        prompt_path = queue_dir / f"prompt_{package.run_id}.txt"
        prompt_text = build_prompt_from_package(package)
        package.metadata["ui_prompt_preview_path"] = str(prompt_path)
        input_path.write_text(package.to_json(), encoding="utf-8")
        prompt_path.write_text(prompt_text, encoding="utf-8")
        queue_cfg = config.get("worker", {})
        store.enqueue_run(
            run_uid=package.run_id,
            input_json_path=str(input_path),
            priority=priority,
            max_attempts=int(queue_cfg.get("max_job_attempts", 1)),
        )
        return RedirectResponse(f"/ui/runs/{package.run_id}", status_code=303)

    @router.get("/queue")
    def queue(request: Request):
        return _render(request, "queue.html", {"items": store.list_queue(limit=200)})

    @router.get("/projects")
    def projects(request: Request):
        return _render(request, "projects.html", {"projects": _project_options(config)})

    @router.get("/runs/{run_id}")
    def run_detail(request: Request, run_id: str):
        context = _run_context(store, run_id)
        return _render(request, "run_detail.html", context)

    @router.get("/runs/{run_id}/output")
    def run_output(request: Request, run_id: str):
        context = _run_context(store, run_id)
        return _render(request, "run_output.html", context)

    @router.get("/runs/{run_id}/progress")
    def run_progress(request: Request, run_id: str):
        context = _run_context(store, run_id)
        return _render(request, "partials/progress.html", context)

    @router.get("/runs/{run_id}/download")
    def download_output(run_id: str):
        run = _find_run(store, run_id)
        if not run:
            raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")
        artifacts = _run_artifacts(run)
        final_path = artifacts.get("final_output_txt")
        if final_path and Path(final_path).exists():
            return FileResponse(final_path, filename=f"resume_{run.get('run_uid') or run_id}.txt")
        if run.get("output_text"):
            return PlainTextResponse(run["output_text"], headers={"Content-Disposition": f"attachment; filename=resume_{run_id}.txt"})
        raise HTTPException(status_code=404, detail=f"No output found for run: {run_id}")

    return router


def _render(request: Request, template_name: str, context: dict[str, Any], status_code: int = 200):
    return templates.TemplateResponse(
        request,
        template_name,
        context,
        status_code=status_code,
    )


def _project_options(config: dict[str, Any]) -> list[dict[str, Any]]:
    projects = config.get("projects") or {}
    return [
        {"project_id": project_id, **(project_cfg or {})}
        for project_id, project_cfg in sorted(projects.items())
    ]


def _market_role_options(config: dict[str, Any]) -> list[str]:
    roles: set[str] = set()
    for project in (config.get("projects") or {}).values():
        roles.update(project.get("allowed_market_roles") or [])
    return sorted(roles, key=str.lower)


def _queue_input_dir(config: dict[str, Any], root: Path) -> Path:
    queue_dir = Path(config.get("storage", {}).get("queue_inputs_dir", ".runtime/queue_inputs"))
    if not queue_dir.is_absolute():
        queue_dir = root / queue_dir
    queue_dir.mkdir(parents=True, exist_ok=True)
    return queue_dir


def _find_run(store: RunStore, run_id: str) -> dict[str, Any] | None:
    return store.get_run(int(run_id)) if run_id.isdigit() else store.get_run_by_uid(run_id)


def _run_context(store: RunStore, run_id: str) -> dict[str, Any]:
    run = _find_run(store, run_id)
    queue_item = None
    if run is None:
        queue_item = next((item for item in store.list_queue(limit=500) if item["run_uid"] == run_id), None)
    if run is None and queue_item is None:
        raise HTTPException(status_code=404, detail=f"Run not found: {run_id}")

    artifacts = _run_artifacts(run) if run else {}
    input_payload = _read_json(artifacts.get("input_json"))
    if input_payload is None and queue_item:
        input_payload = _read_json(queue_item.get("input_json_path"))
    prompt_text = _read_text(artifacts.get("prompt_txt"))
    if not prompt_text and input_payload:
        prompt_text = _read_text((input_payload.get("metadata") or {}).get("ui_prompt_preview_path"))
    return {
        "run_id": run_id,
        "run": run,
        "queue_item": queue_item,
        "artifacts": artifacts,
        "input_payload": input_payload,
        "result_payload": _read_json(artifacts.get("result_json")),
        "validation_report": _read_json(artifacts.get("validation_report_json")),
        "metadata": _read_json(artifacts.get("metadata_json")),
        "prompt_text": prompt_text,
        "raw_output": _read_text(artifacts.get("raw_output_txt")),
        "final_output": _read_text(artifacts.get("final_output_txt")) or (run or {}).get("output_text") or "",
    }


def _run_artifacts(run: dict[str, Any] | None) -> dict[str, str]:
    if not run:
        return {}
    metrics = json.loads(run.get("metrics_json") or "{}")
    artifacts = metrics.get("artifacts", {})
    return artifacts if isinstance(artifacts, dict) else {}


def _read_text(path: str | None) -> str:
    if path and Path(path).exists():
        return Path(path).read_text(encoding="utf-8")
    return ""


def _read_json(path: str | None) -> dict[str, Any] | None:
    if path and Path(path).exists():
        return json.loads(Path(path).read_text(encoding="utf-8"))
    return None


def _build_stats(runs: list[dict[str, Any]], queue: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "total_runs": len(runs),
        "queued": sum(1 for item in queue if item["status"] == "QUEUED"),
        "running": sum(1 for item in queue if item["status"] == "RUNNING"),
        "passed": sum(1 for run in runs if run["status"] == "VALIDATION_PASSED"),
        "needs_review": sum(1 for run in runs if run["status"] == "NEEDS_REVIEW"),
        "failed": sum(1 for run in runs if "FAILED" in (run["status"] or "")),
        "avg_duration": _avg([run.get("duration_seconds") for run in runs if run.get("duration_seconds")]),
    }


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def _default_output_format(root: Path) -> dict[str, str]:
    output_format_path = root / "inputs" / "output_format.txt"
    return {
        "base_resume": "",
        "job_description": "",
        "output_format": output_format_path.read_text(encoding="utf-8") if output_format_path.exists() else "",
    }
