#!/usr/bin/env python3
"""Run ChatGPT Resume_GEN automation and store results locally."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.auth_flow import wait_for_manual_login
from src.browser import get_or_create_page, launch_context, wait_for_page_ready
from src.chatgpt_runner import ChatGPTConfig, ChatGPTRunner
from src.contracts.input_contract import ResumeGenerationInput
from src.contracts.output_contract import ValidationSummary
from src.core.run_manager import RunManager, RunPackage, first_failure_type
from src.core.status_manager import FailureType, RunStatus
from src.core.worker_lock import WorkerLock, WorkerLockError
from src.db import RunRecord, RunStore
from src.logging_setup import get_logger, log_step, setup_logging
from src.prompt_builder import build_prompt, build_prompt_from_package, load_config, validate_inputs
from src.validators.input_validator import InputLimits, validate_generation_input

_ACTIVE_RUNNER: ChatGPTRunner | None = None
logger = get_logger("cli")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Automate ChatGPT Resume_GEN project runs.")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--list", action="store_true", help="List recent stored runs")
    parser.add_argument("--show", help="Show one run by DB id or run_id")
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

    if args.show:
        run = store.get_run(int(args.show)) if args.show.isdigit() else store.get_run_by_uid(args.show)
        if run is None:
            print(f"Run not found: {args.show}")
            return 1
        print(json.dumps(run, indent=2, ensure_ascii=False))
        return 0

    if args.login:
        login_only(config)
        return 0

    if not args.input:
        validate_inputs(config)

    input_package = _load_input_package(config, args.input)
    prompt_text = build_prompt_from_package(input_package)
    validation = validate_generation_input(
        input_package,
        combined_prompt=prompt_text,
        limits=_limits_from_config(config),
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
        with WorkerLock(ROOT, input_package.run_id):
            _register_artifacts(store, run_package)
            result = runner.run(record)
            raw_output = result.output_text or ""
            save_result = run_manager.save_success(
                run_package,
                raw_output=raw_output,
                final_output=raw_output,
                metrics=result.metrics,
                validation=ValidationSummary(
                    input_passed=True,
                    format_passed=True,
                    locked_facts_passed=False,
                    ats_passed=False,
                    incomplete_output=False,
                    warnings=[
                        "Phase 1 only: strict output, locked-facts, and ATS validators are not implemented yet."
                    ],
                    errors=[],
                ),
            )
            result.status = RunStatus.VALIDATION_PASSED.value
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
                    failure_type=None,
                    metrics=result.metrics,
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

    return 0 if result.status == RunStatus.VALIDATION_PASSED.value else 1


if __name__ == "__main__":
    raise SystemExit(main())
