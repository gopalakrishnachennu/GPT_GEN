"""Stealth-oriented Playwright browser helpers."""

from __future__ import annotations

import platform
import random
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Page, Playwright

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


def paste_text(page: Page, text: str) -> None:
    """Paste via clipboard + keyboard — works for contenteditable composers."""
    page.evaluate(
        """async (value) => {
          await navigator.clipboard.writeText(value);
        }""",
        text,
    )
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
