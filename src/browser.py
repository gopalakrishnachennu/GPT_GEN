"""Stealth-oriented Playwright browser helpers."""

from __future__ import annotations

import platform
import random
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Locator, Page, Playwright

from src.logging_setup import get_logger, log_debug_step, log_step

logger = get_logger("browser")

STEALTH_INIT_SCRIPT = """
(() => {
  Object.defineProperty(navigator, 'webdriver', { get: () => undefined });

  if (!window.chrome) {
    window.chrome = { runtime: {} };
  }

  Object.defineProperty(navigator, 'languages', {
    get: () => ['en-US', 'en'],
  });

  Object.defineProperty(navigator, 'platform', {
    get: () => 'MacIntel',
  });

  const originalQuery = window.navigator.permissions.query;
  window.navigator.permissions.query = (parameters) => (
    parameters.name === 'notifications'
      ? Promise.resolve({ state: Notification.permission })
      : originalQuery(parameters)
  );
})();
"""


def human_pause(min_ms: int = 120, max_ms: int = 420) -> None:
    time.sleep(random.uniform(min_ms, max_ms) / 1000)


def build_launch_kwargs(browser_cfg: dict[str, Any], profile_dir: Path) -> dict[str, Any]:
    headed = browser_cfg.get("headed", True)
    channel = browser_cfg.get("channel") or None

    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-dev-shm-usage",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-infobars",
    ]

    kwargs: dict[str, Any] = {
        "user_data_dir": str(profile_dir),
        "headless": not headed,
        "slow_mo": browser_cfg.get("slow_mo_ms", 40),
        "viewport": None,
        "locale": browser_cfg.get("locale", "en-US"),
        "timezone_id": browser_cfg.get("timezone", "America/Chicago"),
        "args": args,
        "ignore_default_args": ["--enable-automation"],
        "user_agent": browser_cfg.get(
            "user_agent",
            (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        ),
    }

    if channel:
        kwargs["channel"] = channel

    return kwargs


def launch_context(playwright: Playwright, browser_cfg: dict[str, Any]) -> BrowserContext:
    profile_dir = Path(browser_cfg["profile_dir"]).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)

    kwargs = build_launch_kwargs(browser_cfg, profile_dir)
    context = playwright.chromium.launch_persistent_context(**kwargs)

    context.add_init_script(STEALTH_INIT_SCRIPT)
    context.grant_permissions(
        ["clipboard-read", "clipboard-write"],
        origin="https://chatgpt.com",
    )

    log_step(
        logger,
        "BROWSER",
        "Browser context launched",
        headed=browser_cfg.get("headed", True),
        channel=browser_cfg.get("channel", "chromium"),
        profile=str(profile_dir),
    )
    return context


def get_or_create_page(context: BrowserContext) -> Page:
    if context.pages:
        page = context.pages[0]
        page.bring_to_front()
        return page
    return context.new_page()


def read_clipboard(page: Page) -> str:
    return page.evaluate(
        """async () => {
          return await navigator.clipboard.readText();
        }"""
    )


def write_clipboard(page: Page, text: str) -> None:
    page.evaluate(
        """async (value) => {
          await navigator.clipboard.writeText(value);
        }""",
        text,
    )


def clear_clipboard(page: Page) -> None:
    write_clipboard(page, "")


def read_composer_text(composer: Locator) -> str:
    return composer.evaluate(
        """(el) => {
          if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) {
            return el.value || '';
          }
          return el.innerText || el.textContent || '';
        }"""
    ).strip()


def verify_paste(composer: Locator, expected_text: str, min_ratio: float = 0.92) -> None:
    actual = read_composer_text(composer)
    expected_len = len(expected_text.strip())
    actual_len = len(actual.strip())

    if expected_len == 0:
        raise ValueError("Expected prompt text is empty.")

    ratio = actual_len / expected_len
    if ratio < min_ratio:
        raise RuntimeError(
            "Paste verification failed: "
            f"expected ~{expected_len} chars, got {actual_len} ({ratio:.0%})."
        )

    expected_start = expected_text.strip()[:80]
    if expected_start and expected_start not in actual:
        raise RuntimeError(
            "Paste verification failed: composer text does not start with expected prompt."
        )

    log_step(
        logger,
        "PASTE",
        "Paste verified",
        expected_chars=expected_len,
        actual_chars=actual_len,
        ratio=f"{ratio:.0%}",
    )


def paste_text(page: Page, text: str) -> None:
    """Paste via clipboard + keyboard — works for contenteditable composers."""
    log_debug_step(logger, "PASTE", "Writing prompt to clipboard", chars=len(text))
    write_clipboard(page, text)
    human_pause(80, 180)

    modifier = "Meta" if platform.system() == "Darwin" else "Control"
    page.keyboard.press(f"{modifier}+KeyA")
    human_pause(40, 100)
    page.keyboard.press("Backspace")
    human_pause(80, 160)
    page.keyboard.press(f"{modifier}+KeyV")
    human_pause(200, 450)


def wait_for_page_ready(page: Page, timeout_ms: int = 60000) -> None:
    page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
    try:
        page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 20000))
    except Exception:
        pass
    human_pause(400, 900)
