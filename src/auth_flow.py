"""ChatGPT login detection and manual login wait flow."""

from __future__ import annotations

import re
import time

from playwright.sync_api import Page

from src.browser import wait_for_page_ready
from src.logging_setup import get_logger, log_step, log_warning_step

logger = get_logger("auth")


def is_login_required(page: Page) -> bool:
    url = page.url.lower()
    if any(token in url for token in ("auth", "login", "log-in")):
        return True

    login_button = page.get_by_role("button", name=re.compile(r"log in|sign in", re.I))
    if login_button.count() > 0:
        try:
            return login_button.first.is_visible()
        except Exception:
            return True
    return False


def is_project_page_ready(page: Page, project_name: str, project_url: str) -> bool:
    if is_login_required(page):
        return False

    url = page.url.lower()
    project_slug = project_url.lower()
    if "resume-gen" in project_slug or "/project" in url or project_name.lower() in url:
        composer_selectors = [
            f'textarea[placeholder*="New chat in {project_name}"]',
            f'div[contenteditable="true"][data-placeholder*="New chat in {project_name}"]',
            'div[contenteditable="true"]#prompt-textarea',
            'div[contenteditable="true"]',
            "textarea",
        ]
        for selector in composer_selectors:
            locator = page.locator(selector).last
            if locator.count() > 0:
                try:
                    if locator.is_visible():
                        return True
                except Exception:
                    continue
    return not is_login_required(page)


def wait_for_manual_login(
    page: Page,
    project_url: str,
    project_name: str,
    timeout_seconds: int = 300,
) -> None:
    minutes = max(1, timeout_seconds // 60)
    log_step(logger, "AUTH", "Waiting for manual ChatGPT login", timeout_s=timeout_seconds)

    print("\n" + "=" * 62)
    print("  CHATGPT LOGIN REQUIRED")
    print("=" * 62)
    print("  1. Use the Chrome window to log in to ChatGPT")
    print("  2. Complete 2FA / verification if prompted")
    print(f"  3. Wait until you see the '{project_name}' project page")
    print(f"  4. This script will wait up to {minutes} minute(s) for you")
    print("  5. It will continue automatically once login is detected")
    print("=" * 62 + "\n")

    deadline = time.time() + timeout_seconds
    last_status = 0.0

    while time.time() < deadline:
        try:
            if is_project_page_ready(page, project_name, project_url):
                log_step(logger, "AUTH", "Login detected", url=page.url)
                print("\nLogin detected. Continuing automation...\n")
                return

            if not is_login_required(page):
                page.goto(project_url, wait_until="domcontentloaded", timeout=60000)
                wait_for_page_ready(page)
                if is_project_page_ready(page, project_name, project_url):
                    log_step(logger, "AUTH", "Login detected after project reload", url=page.url)
                    print("\nLogin detected. Continuing automation...\n")
                    return
        except Exception as exc:
            log_warning_step(logger, "AUTH", "Login wait check failed", error=str(exc))

        now = time.time()
        if now - last_status >= 30:
            remaining = max(0, int(deadline - now))
            print(f"  ... waiting for login ({remaining}s remaining)")
            last_status = now

        page.wait_for_timeout(2000)

    raise RuntimeError(
        f"Login timeout after {timeout_seconds}s. "
        "Run: python3 run.py --login and sign in before retrying."
    )
