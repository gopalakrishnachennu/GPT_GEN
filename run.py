#!/usr/bin/env python3
"""Run ChatGPT Resume_GEN automation and store results locally."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.browser import get_or_create_page, launch_context, wait_for_page_ready
from src.chatgpt_runner import ChatGPTConfig, ChatGPTRunner
from src.db import RunRecord, RunStore
from src.prompt_builder import build_prompt, load_config, validate_inputs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Automate ChatGPT Resume_GEN project runs.")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--list", action="store_true", help="List recent stored runs")
    parser.add_argument("--login", action="store_true", help="Open browser for one-time login only")
    parser.add_argument("--dry-run", action="store_true", help="Build prompt and validate inputs only")
    return parser.parse_args()


def login_only(config: dict) -> None:
    from playwright.sync_api import sync_playwright

    browser_cfg = config["browser"]

    with sync_playwright() as playwright:
        context = launch_context(playwright, browser_cfg)
        page = get_or_create_page(context)
        page.goto(config["chatgpt"]["project_url"], wait_until="domcontentloaded", timeout=60000)
        wait_for_page_ready(page)
        print("Browser opened with saved profile.")
        print("1. Log in to ChatGPT if prompted")
        print("2. Confirm you see the Resume_GEN project page")
        print("3. Press Enter here to save session and close")
        input("> ")
        context.close()
        print("Login session saved in .browser_profile/")


def main() -> int:
    args = parse_args()
    config = load_config(args.config)

    store = RunStore(config["storage"]["db_path"])

    if args.list:
        runs = store.list_runs()
        print(json.dumps(runs, indent=2))
        return 0

    validate_inputs(config)

    if args.dry_run:
        prompt_text, jd_text, resume_text, output_format_text = build_prompt(config)
        print("Input validation passed.")
        print(f"JD chars: {len(jd_text)}")
        print(f"Resume chars: {len(resume_text)}")
        print(f"Output format chars: {len(output_format_text)}")
        print(f"Combined prompt chars: {len(prompt_text)}")
        return 0

    if args.login:
        login_only(config)
        return 0

    prompt_text, jd_text, resume_text, output_format_text = build_prompt(config)

    record = RunRecord(
        project_url=config["chatgpt"]["project_url"],
        project_name=config["chatgpt"]["project_name"],
        jd_text=jd_text,
        base_resume_text=resume_text,
        output_format_text=output_format_text,
        prompt_text=prompt_text,
        status="pending",
    )

    browser_cfg = config["browser"]
    runner_cfg = ChatGPTConfig(
        project_url=config["chatgpt"]["project_url"],
        project_name=config["chatgpt"]["project_name"],
        headed=browser_cfg.get("headed", True),
        slow_mo_ms=browser_cfg.get("slow_mo_ms", 40),
        profile_dir=browser_cfg["profile_dir"],
        timeout_ms=browser_cfg.get("timeout_ms", 300000),
        max_retries=browser_cfg.get("max_retries", 2),
        retry_delay_seconds=browser_cfg.get("retry_delay_seconds", 8),
        browser_channel=browser_cfg.get("channel", "chrome"),
        screenshot_on_error=browser_cfg.get("screenshot_on_error", True),
        capture_method=browser_cfg.get("capture_method", "copy_button"),
    )

    result = ChatGPTRunner(runner_cfg, store).run(record)

    print("\n=== RUN COMPLETE ===")
    print(f"Run ID: {result.id}")
    print(f"Status: {result.status}")
    print(f"Duration: {result.duration_seconds}s")
    print(f"Attempts: {result.metrics.get('attempts', 1)}")
    print(f"Chat URL: {result.chat_url}")
    print(f"Stored in: {config['storage']['db_path']}")
    print("\n=== OUTPUT PREVIEW ===")
    preview = (result.output_text or "")[:1200]
    print(preview)
    if result.output_text and len(result.output_text) > 1200:
        print("\n... (truncated preview; full output saved in DB)")

    return 0 if result.status == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
