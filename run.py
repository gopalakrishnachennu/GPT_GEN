#!/usr/bin/env python3
"""Run ChatGPT Resume_GEN automation and store results locally."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import signal
import sys
import uuid
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.auth_flow import wait_for_manual_login
from src.browser import get_or_create_page, launch_context, wait_for_page_ready
from src.chatgpt_runner import ChatGPTConfig, ChatGPTRunner
from src.contracts.input_contract import ResumeGenerationInput
from src.core.run_manager import RunManager, RunPackage, first_failure_type
from src.core.hash_utils import build_input_hashes
from src.core.status_manager import FailureType, RunStatus
from src.core.worker_lock import WorkerLock, WorkerLockError
from src.db import RunRecord, RunStore
from src.logging_setup import get_logger, log_step, setup_logging
from src.prompt_builder import build_prompt, build_prompt_from_package, load_config, validate_inputs
from src.validators.ats_validator import validate_ats_alignment
from src.validators.base_resume_validator import validate_base_resume
from src.validators.input_validator import InputLimits, validate_generation_input
from src.validators.jd_validator import validate_job_description
from src.validators.locked_facts_validator import (
    LockedFactsConfig,
    validate_locked_facts,
)
from src.validators.output_validator import OutputValidationConfig, validate_resume_output
from src.validators.tool_truth_validator import validate_tool_truth

_ACTIVE_RUNNER: ChatGPTRunner | None = None
logger = get_logger("cli")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Automate ChatGPT Resume_GEN project runs.")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--list", action="store_true", help="List recent stored runs")
    parser.add_argument("--show", help="Show one run by DB id or run_id")
    parser.add_argument("--export", help="Export final resume for DB id or run_id")
    parser.add_argument("--retry", help="Retry a previous run by DB id or run_id")
    parser.add_argument("--doctor", action="store_true", help="Check local worker dependencies and folders")
    parser.add_argument("--force-unlock", action="store_true", help="Remove local worker lock file and exit")
    parser.add_argument("--login", action="store_true", help="Open browser for one-time login only")
    parser.add_argument("--run", action="store_true", help="Run full generation flow")
    parser.add_argument("--input", help="Path to structured input.json")
    parser.add_argument("--dry-run", action="store_true", help="Build prompt and validate inputs only")
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Override console log level",
    )
    return parser.parse_args()


def _limits_from_config(config: dict[str, Any]) -> InputLimits:
    limits = config.get("limits", {})
    return InputLimits(
        min_base_resume_chars=limits.get("min_base_resume_chars", 300),
        min_jd_chars=limits.get("min_jd_chars", 1000),
        min_output_format_chars=limits.get("min_output_format_chars", 200),
        max_base_resume_chars=limits.get("max_base_resume_chars", 40000),
        max_jd_chars=limits.get("max_jd_chars", 30000),
        max_output_format_chars=limits.get("max_output_format_chars", 20000),
        max_prompt_chars=limits.get("max_prompt_chars", 90000),
    )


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


def _apply_preflight_validators(input_package: ResumeGenerationInput, validation) -> dict[str, Any]:
    base_result = validate_base_resume(input_package.base_resume)
    jd_result = validate_job_description(input_package.job_description)
    validation.issues.extend(base_result.issues)
    validation.warnings.extend(base_result.warnings)
    validation.issues.extend(jd_result.issues)
    validation.warnings.extend(jd_result.warnings)
    validation.passed = not validation.issues
    return {
        "base_resume_validator": base_result.to_dict(),
        "jd_validator": jd_result.to_dict(),
    }


def _load_input_package(config: dict[str, Any], input_path: str | None) -> ResumeGenerationInput:
    if input_path:
        package = ResumeGenerationInput.from_json_file(input_path)
        if not package.project_name:
            package.project_name = config["chatgpt"]["project_name"]
        return package

    _, jd_text, resume_text, output_format_text = build_prompt(config)
    return ResumeGenerationInput.from_local_files(
        base_resume=resume_text,
        job_description=jd_text,
        output_format=output_format_text,
        project_name=config["chatgpt"]["project_name"],
        prompt_version=config.get("prompt", {}).get("version", "resume_prompt_v2"),
    )


def _build_record(
    *,
    config: dict[str, Any],
    run_package: RunPackage,
    status: str,
    failure_type: str | None = None,
    error_message: str | None = None,
) -> RunRecord:
    package = run_package.input
    hashes = run_package.hashes
    return RunRecord(
        run_uid=package.run_id,
        consultant_id=package.consultant_id,
        consultant_name=package.consultant_name,
        market_role=package.market_role,
        job_id=package.job_id,
        job_title=package.job_title,
        job_company=package.job_company,
        job_location=package.job_location,
        prompt_version=package.prompt_version,
        project_url=config["chatgpt"]["project_url"],
        project_name=config["chatgpt"]["project_name"],
        jd_text=package.job_description,
        base_resume_text=package.base_resume,
        output_format_text=package.output_format,
        prompt_text=run_package.prompt_text,
        status=status,
        failure_type=failure_type,
        error_message=error_message,
        base_resume_hash=hashes.get("base_resume_hash"),
        jd_hash=hashes.get("jd_hash"),
        output_format_hash=hashes.get("output_format_hash"),
        prompt_hash=hashes.get("prompt_hash"),
        resume_version=int(package.metadata.get("resume_version", 1)),
        is_latest=bool(package.metadata.get("is_latest", True)),
        previous_run_uid=package.metadata.get("previous_run_id"),
        generation_reason=package.metadata.get("generation_reason", "new"),
        metrics={
            "run_dir": str(run_package.paths.run_dir),
            "artifacts": run_package.paths.as_artifacts(),
            "input_validation": run_package.validation.to_dict(),
        },
    )


def _register_artifacts(store: RunStore, run_package: RunPackage) -> None:
    for artifact_type, path in run_package.paths.as_artifacts().items():
        store.add_artifact(run_package.input.run_id, artifact_type, path)


def _print_run_summary(result: RunRecord, store_path: Path) -> None:
    print("\n" + "-" * 60)
    print("RUN COMPLETE" if result.status == RunStatus.VALIDATION_PASSED.value else "RUN FINISHED")
    print("-" * 60)
    print(f"DB ID: {result.id}")
    print(f"Run ID: {result.run_uid}")
    print(f"Consultant ID: {result.consultant_id}")
    print(f"Job ID: {result.job_id}")
    print(f"Status: {result.status}")
    if result.failure_type:
        print(f"Failure Type: {result.failure_type}")
    print(f"Duration: {result.duration_seconds}s")
    print(f"Attempts: {result.metrics.get('attempts', 1)}")
    print(f"Capture: {result.metrics.get('capture_method', 'unknown')}")
    print(f"Chat URL: {result.chat_url}")
    print(f"Stored in: {store_path}")
    artifacts = result.metrics.get("artifacts", {})
    if artifacts.get("final_output_txt"):
        print(f"Output File: {artifacts['final_output_txt']}")
    if artifacts.get("validation_report_json"):
        print(f"Validation Report: {artifacts['validation_report_json']}")
    if result.metrics.get("log_file"):
        print(f"Run log: {result.metrics['log_file']}")
    print("-" * 60)


def _find_run(store: RunStore, run_ref: str) -> dict[str, Any] | None:
    return store.get_run(int(run_ref)) if run_ref.isdigit() else store.get_run_by_uid(run_ref)


def _export_run(store: RunStore, run_ref: str, root: Path) -> int:
    run = _find_run(store, run_ref)
    if run is None:
        print(f"Run not found: {run_ref}")
        return 1
    metrics = json.loads(run.get("metrics_json") or "{}")
    artifacts = metrics.get("artifacts", {})
    source = Path(artifacts.get("final_output_txt", ""))
    text = ""
    if source.exists():
        text = source.read_text(encoding="utf-8")
    else:
        text = run.get("output_text") or ""
    if not text.strip():
        print(f"No final output available for run: {run_ref}")
        return 1
    export_dir = root / "output" / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    run_uid = run.get("run_uid") or str(run.get("id"))
    export_path = export_dir / f"resume_{run_uid}.txt"
    export_path.write_text(text, encoding="utf-8")
    print(f"Exported: {export_path}")
    return 0


def _doctor(config: dict[str, Any], root: Path, store: RunStore) -> int:
    checks: list[tuple[str, bool, str]] = []
    checks.append(("Python version", sys.version_info >= (3, 11), platform.python_version()))
    try:
        import playwright  # noqa: F401

        checks.append(("Playwright import", True, "installed"))
    except Exception as exc:
        checks.append(("Playwright import", False, str(exc)))
    chrome_app = Path("/Applications/Google Chrome.app")
    checks.append(("Chrome app", chrome_app.exists() or shutil.which("google-chrome") is not None, "channel=chrome"))
    checks.append(("Browser profile folder", Path(config["browser"]["profile_dir"]).exists(), config["browser"]["profile_dir"]))
    checks.append(("ChatGPT project URL", bool(config["chatgpt"].get("project_url")), config["chatgpt"].get("project_url", "")))
    checks.append(("SQLite DB reachable", store.db_path.exists(), str(store.db_path)))
    checks.append(("inputs folder", (root / "inputs").exists(), str(root / "inputs")))
    checks.append(("runs folder", (root / config["storage"].get("runs_dir", "runs")).exists(), config["storage"].get("runs_dir", "runs")))
    checks.append(("logs folder", Path(config["logging"]["dir"]).exists(), config["logging"]["dir"]))
    lock_path = root / config["storage"].get("runtime_dir", ".runtime") / "chatgen.lock"
    checks.append(("worker lock clear", not lock_path.exists(), str(lock_path)))

    critical = {"Python version", "Playwright import", "Chrome app", "ChatGPT project URL", "SQLite DB reachable"}
    failed = False
    for name, passed, detail in checks:
        marker = "OK" if passed else "WARN"
        print(f"[{marker}] {name}: {detail}")
        failed = failed or (not passed and name in critical)
    return 1 if failed else 0


def _force_unlock(config: dict[str, Any], root: Path) -> int:
    lock_path = root / config["storage"].get("runtime_dir", ".runtime") / "chatgen.lock"
    lock = WorkerLock(root, "force-unlock", lock_path=lock_path)
    if not lock_path.exists():
        print(f"No lock file found: {lock_path}")
        return 0
    lock.force_release()
    print(f"Removed lock file: {lock_path}")
    return 0


def _handle_interrupt(signum: int, _frame) -> None:
    global _ACTIVE_RUNNER
    log_step(logger, "CLI", "Interrupt received", signal=signum)
    if _ACTIVE_RUNNER is not None:
        _ACTIVE_RUNNER.mark_interrupted(f"Interrupted by signal {signum}")
        _ACTIVE_RUNNER = None
    raise SystemExit(130)


def login_only(config: dict) -> None:
    from playwright.sync_api import sync_playwright

    browser_cfg = config["browser"]
    project = config["chatgpt"]
    wait_seconds = browser_cfg.get("login_setup_wait_seconds", 600)

    log_step(
        logger,
        "LOGIN",
        "Opening browser for manual login",
        project_url=project["project_url"],
        wait_seconds=wait_seconds,
    )

    with sync_playwright() as playwright:
        context = launch_context(playwright, browser_cfg)
        page = get_or_create_page(context)
        page.goto(project["project_url"], wait_until="domcontentloaded", timeout=60000)
        wait_for_page_ready(page)

        wait_for_manual_login(
            page,
            project["project_url"],
            project["project_name"],
            timeout_seconds=wait_seconds,
        )

        print("Login session saved. You can now run: python3 run.py")
        page.wait_for_timeout(3000)
        context.close()
        log_step(logger, "LOGIN", "Login session saved", profile=browser_cfg["profile_dir"])


def main() -> int:
    global _ACTIVE_RUNNER

    args = parse_args()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = ROOT / config_path
    config = load_config(config_path)

    setup_logging(ROOT, config, cli_level=args.log_level)

    signal.signal(signal.SIGINT, _handle_interrupt)
    signal.signal(signal.SIGTERM, _handle_interrupt)

    store_path = Path(config["storage"]["db_path"])
    store = RunStore(store_path)

    if args.list:
        runs = store.list_runs()
        print(json.dumps(runs, indent=2))
        return 0

    if args.doctor:
        return _doctor(config, ROOT, store)

    if args.force_unlock:
        return _force_unlock(config, ROOT)

    if args.show:
        run = _find_run(store, args.show)
        if run is None:
            print(f"Run not found: {args.show}")
            return 1
        print(json.dumps(run, indent=2, ensure_ascii=False))
        return 0

    if args.export:
        return _export_run(store, args.export, ROOT)

    if args.login:
        login_only(config)
        return 0

    if not args.input:
        validate_inputs(config)

    if args.retry:
        previous = _find_run(store, args.retry)
        if previous is None:
            print(f"Run not found: {args.retry}")
            return 1
        previous_metrics = json.loads(previous.get("metrics_json") or "{}")
        input_json = previous_metrics.get("artifacts", {}).get("input_json")
        if not input_json or not Path(input_json).exists():
            print(f"Previous run has no input.json artifact: {args.retry}")
            return 1
        input_package = ResumeGenerationInput.from_json_file(input_json)
        input_package.run_id = str(uuid.uuid4())
        input_package.metadata["previous_run_id"] = previous.get("run_uid") or previous.get("id")
        input_package.metadata["generation_reason"] = "retry"
    else:
        input_package = _load_input_package(config, args.input)
    prompt_text = build_prompt_from_package(input_package)
    validation = validate_generation_input(
        input_package,
        combined_prompt=prompt_text,
        limits=_limits_from_config(config),
    )
    preflight_details = _apply_preflight_validators(input_package, validation)
    planned_hashes = build_input_hashes(
        base_resume=input_package.base_resume,
        job_description=input_package.job_description,
        output_format=input_package.output_format,
        prompt_text=prompt_text,
    )
    if args.dry_run:
        print("Input validation passed." if validation.passed else "Input validation failed.")
        print(f"Run ID: {input_package.run_id}")
        print(f"JD chars: {len(input_package.job_description)}")
        print(f"Resume chars: {len(input_package.base_resume)}")
        print(f"Output format chars: {len(input_package.output_format)}")
        print(f"Combined prompt chars: {len(prompt_text)}")
        if validation.issues:
            print("\nValidation errors:")
            for issue in validation.issues:
                print(f"- {issue.field}: {issue.message}")
        if validation.warnings:
            print("\nValidation warnings:")
            for warning in validation.warnings:
                print(f"- {warning.field}: {warning.message}")
        log_step(logger, "CLI", "Dry run completed")
        return 0 if validation.passed else 1

    duplicate = None
    if not args.retry and config.get("duplicates", {}).get("reuse_existing_success", True):
        duplicate = store.find_duplicate_success(
            consultant_id=input_package.consultant_id,
            job_id=input_package.job_id,
            base_resume_hash=planned_hashes["base_resume_hash"],
            jd_hash=planned_hashes["jd_hash"],
            output_format_hash=planned_hashes["output_format_hash"],
            prompt_version=input_package.prompt_version,
        )
    if duplicate:
        print("Duplicate successful generation found. Reusing existing run.")
        print(json.dumps(
            {
                "existing_db_id": duplicate["id"],
                "existing_run_id": duplicate["run_uid"],
                "status": duplicate["status"],
                "output_hash": duplicate["output_hash"],
            },
            indent=2,
        ))
        return 0

    input_package.metadata["resume_version"] = store.next_resume_version(
        input_package.consultant_id,
        input_package.job_id,
    )
    input_package.metadata.setdefault("generation_reason", "new")
    input_package.metadata["is_latest"] = True

    run_manager = RunManager(ROOT, config.get("storage", {}).get("runs_dir", "runs"))
    run_package = run_manager.create_package(
        package=input_package,
        prompt_text=prompt_text,
        validation=validation,
    )

    if not validation.passed:
        failure_type = first_failure_type(validation)
        record = _build_record(
            config=config,
            run_package=run_package,
            status=RunStatus.INPUT_VALIDATION_FAILED.value,
            failure_type=failure_type,
            error_message="Input validation failed",
        )
        record.metrics["preflight"] = preflight_details
        record.id = store.create_run(record)
        _register_artifacts(store, run_package)
        for issue in validation.issues:
            store.add_validation_result(
                run_uid=input_package.run_id,
                validator_name="input_validator",
                passed=False,
                severity=issue.severity,
                message=issue.message,
                details=issue.to_dict(),
            )
        run_manager.save_failure(
            run_package,
            status=RunStatus.INPUT_VALIDATION_FAILED.value,
            failure_type=failure_type,
            error="Input validation failed",
            metrics=record.metrics,
        )
        _print_run_summary(record, store_path)
        return 1

    record = _build_record(
        config=config,
        run_package=run_package,
        status=RunStatus.PROMPT_READY.value,
    )
    record.metrics["preflight"] = preflight_details

    browser_cfg = config["browser"]
    runner_cfg = ChatGPTConfig(
        project_url=config["chatgpt"]["project_url"],
        project_name=config["chatgpt"]["project_name"],
        headed=browser_cfg.get("headed", True),
        slow_mo_ms=browser_cfg.get("slow_mo_ms", 40),
        profile_dir=str(ROOT / browser_cfg["profile_dir"]),
        timeout_ms=browser_cfg.get("timeout_ms", 300000),
        max_retries=browser_cfg.get("max_retries", 2),
        retry_delay_seconds=browser_cfg.get("retry_delay_seconds", 8),
        browser_channel=browser_cfg.get("channel", "chrome"),
        screenshot_on_error=browser_cfg.get("screenshot_on_error", True),
        capture_method=browser_cfg.get("capture_method", "copy_button"),
        min_output_chars=browser_cfg.get("min_output_chars", 200),
        paste_min_ratio=browser_cfg.get("paste_min_ratio", 0.92),
        stable_checks=browser_cfg.get("stable_checks", 3),
        login_wait_seconds=browser_cfg.get("login_wait_seconds", 300),
    )

    runner = ChatGPTRunner(
        runner_cfg,
        store,
        project_root=ROOT,
        logging_config=config.get("logging", {}),
    )
    _ACTIVE_RUNNER = runner

    try:
        lock_path = ROOT / config["storage"].get("runtime_dir", ".runtime") / "chatgen.lock"
        with WorkerLock(
            ROOT,
            input_package.run_id,
            lock_path=lock_path,
            stale_after_seconds=config["storage"].get("lock_stale_after_seconds", 3600),
        ):
            _register_artifacts(store, run_package)
            result = runner.run(record)
            raw_output = result.output_text or ""
            output_validation = validate_resume_output(
                raw_output,
                candidate_name=input_package.consultant_name,
                config=_output_validation_config(config),
            )
            locked_validation = None
            if output_validation.passed:
                locked_validation = validate_locked_facts(
                    base_resume=input_package.base_resume,
                    generated_resume=output_validation.final_output,
                    config=_locked_facts_config(config),
                )
                output_validation.summary.locked_facts_passed = locked_validation.passed
                output_validation.summary.warnings.extend(locked_validation.warnings)
                output_validation.summary.errors.extend(locked_validation.errors)

            tool_truth_validation = None
            ats_validation = None
            if output_validation.passed:
                validation_cfg = config.get("validation", {})
                tool_truth_validation = validate_tool_truth(
                    base_resume=input_package.base_resume,
                    generated_resume=output_validation.final_output,
                    strict_tools=validation_cfg.get("strict_tool_facts", False),
                )
                output_validation.summary.tool_truth_passed = tool_truth_validation.passed
                output_validation.summary.warnings.extend(tool_truth_validation.warnings)
                output_validation.summary.errors.extend(tool_truth_validation.errors)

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

            if not output_validation.passed:
                final_status = RunStatus.OUTPUT_VALIDATION_FAILED.value
                failure_type = output_validation.failure_type
            elif locked_validation and not locked_validation.passed:
                final_status = RunStatus.LOCKED_FACTS_FAILED.value
                failure_type = locked_validation.failure_type
            elif tool_truth_validation and not tool_truth_validation.passed:
                final_status = RunStatus.LOCKED_FACTS_FAILED.value
                failure_type = tool_truth_validation.failure_type
            elif ats_validation and ats_validation.errors:
                final_status = RunStatus.ATS_VALIDATION_FAILED.value
                failure_type = ats_validation.failure_type
            elif ats_validation and ats_validation.warnings:
                final_status = RunStatus.NEEDS_REVIEW.value
                failure_type = None
            else:
                final_status = RunStatus.VALIDATION_PASSED.value
                failure_type = None
            error_message = "; ".join(output_validation.summary.errors) if output_validation.summary.errors else None
            output_validation_report = output_validation.to_report()
            if locked_validation is not None:
                output_validation_report["locked_facts_validation"] = locked_validation.to_report()
            if tool_truth_validation is not None:
                output_validation_report["tool_truth_validation"] = tool_truth_validation.to_report()
            if ats_validation is not None:
                output_validation_report["ats_validation"] = ats_validation.to_report()
            save_result = run_manager.save_success(
                run_package,
                raw_output=raw_output,
                final_output=output_validation.final_output,
                metrics=result.metrics,
                validation=output_validation.summary,
                status=final_status,
                failure_type=failure_type,
                error=error_message,
                output_validation_report=output_validation_report,
            )
            validation_records = list(output_validation.records)
            if locked_validation is not None:
                validation_records.extend(locked_validation.records)
            if tool_truth_validation is not None:
                validation_records.extend(tool_truth_validation.records)
            if ats_validation is not None:
                validation_records.extend(ats_validation.records)
            for record_result in validation_records:
                store.add_validation_result(
                    run_uid=input_package.run_id,
                    validator_name=record_result.validator_name,
                    passed=record_result.passed,
                    severity=record_result.severity,
                    message=record_result.message,
                    details=record_result.details,
                )
            result.status = final_status
            result.failure_type = failure_type
            result.error_message = error_message
            result.output_text = output_validation.final_output
            result.output_hash = save_result["hashes"].get("output_hash")
            result.metrics.update(
                {
                    "artifacts": run_package.paths.as_artifacts(),
                    "hashes": save_result["hashes"],
                    "validation_report": save_result["validation_report"],
                }
            )
            if result.id is not None:
                store.update_run(
                    result.id,
                    status=result.status,
                    output_hash=result.output_hash,
                    failure_type=result.failure_type,
                    error_message=result.error_message,
                    output_text=result.output_text,
                    output_word_count=len((result.output_text or "").split()),
                    output_char_count=len(result.output_text or ""),
                    metrics=result.metrics,
                )
                store.mark_previous_not_latest(
                    input_package.consultant_id,
                    input_package.job_id,
                    input_package.run_id,
                )
    except WorkerLockError as exc:
        record.status = RunStatus.FAILED.value
        record.failure_type = FailureType.WORKER_LOCKED.value
        record.error_message = str(exc)
        record.id = store.create_run(record)
        _register_artifacts(store, run_package)
        run_manager.save_failure(
            run_package,
            status=record.status,
            failure_type=record.failure_type,
            error=record.error_message,
            metrics=record.metrics,
        )
        _print_run_summary(record, store_path)
        return 1
    except Exception as exc:
        record.status = RunStatus.FAILED.value
        record.failure_type = FailureType.UNKNOWN_ERROR.value
        record.error_message = str(exc)
        run_manager.save_failure(
            run_package,
            status=record.status,
            failure_type=record.failure_type,
            error=record.error_message,
            metrics=record.metrics,
        )
        if record.id is not None:
            store.update_run(
                record.id,
                status=record.status,
                failure_type=record.failure_type,
                error_message=record.error_message,
                metrics=record.metrics,
            )
        _print_run_summary(record, store_path)
        raise
    finally:
        _ACTIVE_RUNNER = None

    _print_run_summary(result, store_path)
    print("\n=== OUTPUT PREVIEW ===")
    preview = (result.output_text or "")[:1200]
    print(preview)
    if result.output_text and len(result.output_text) > 1200:
        print("\n... (truncated preview; full output saved in DB)")

    return 0 if result.status in {RunStatus.VALIDATION_PASSED.value, RunStatus.NEEDS_REVIEW.value} else 1


if __name__ == "__main__":
    raise SystemExit(main())
