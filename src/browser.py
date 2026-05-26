"""Stealth-oriented Playwright browser helpers."""

from __future__ import annotations

import platform
import random
import re
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Locator, Page, Playwright
from playwright_stealth import Stealth

from src.logging_setup import get_logger, log_debug_step, log_step, log_warning_step

logger = get_logger("browser")

# Detect the real OS platform so stealth patches stay consistent with the
# browser's own UA (e.g. Chrome on macOS reports "MacIntel", not "Win32").
_OS_PLATFORM = "MacIntel" if platform.system() == "Darwin" else "Win32"

_STEALTH = Stealth(
    navigator_platform_override=_OS_PLATFORM,
    # Let the real Chrome installation report its own UA — avoids version
    # mismatch between the UA string and navigator.platform / sec-ch-ua.
    navigator_user_agent_override=None,
    # chrome_runtime is False by default (correct for real Chrome channel).
)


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
    }

    # Only override UA if explicitly set in config. When channel="chrome",
    # Chrome reports its own real version — overriding with a stale hardcoded
    # string triggers bot-detection version checks on ChatGPT.
    if browser_cfg.get("user_agent"):
        kwargs["user_agent"] = browser_cfg["user_agent"]

    if channel:
        kwargs["channel"] = channel

    return kwargs


def _clear_chrome_profile_locks(profile_dir: Path) -> None:
    """Remove stale Chrome singleton lock files left by a previous crash."""
    for name in ("SingletonLock", "SingletonCookie", "SingletonSocket", "lockfile"):
        lock_path = profile_dir / name
        if lock_path.exists():
            try:
                lock_path.unlink()
                log_warning_step(logger, "BROWSER", "Removed stale Chrome profile lock", file=name)
            except Exception as exc:
                log_warning_step(logger, "BROWSER", "Could not remove Chrome lock", file=name, error=str(exc))


def launch_context(playwright: Playwright, browser_cfg: dict[str, Any]) -> BrowserContext:
    profile_dir = Path(browser_cfg["profile_dir"]).resolve()
    profile_dir.mkdir(parents=True, exist_ok=True)
    _clear_chrome_profile_locks(profile_dir)

    kwargs = build_launch_kwargs(browser_cfg, profile_dir)
    context = playwright.chromium.launch_persistent_context(**kwargs)

    _STEALTH.apply_stealth_sync(context)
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


def read_clipboard(page: Page, retries: int = 3) -> str:
    """Read clipboard with retries — focus loss or async timing can return stale/empty data."""
    for attempt in range(retries):
        try:
            result = page.evaluate("async () => await navigator.clipboard.readText()")
            if result is not None:
                return result
        except Exception:
            if attempt < retries - 1:
                page.wait_for_timeout(200)
    return ""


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


def verify_paste(
    composer: Locator,
    expected_text: str,
    min_ratio: float = 0.92,
    page: Page | None = None,
) -> None:
    if page is not None and _prompt_attachment_present(page, expected_text):
        log_step(
            logger,
            "PASTE",
            "Paste verified via ChatGPT text attachment",
            expected_chars=len(expected_text.strip()),
        )
        return

    actual = read_composer_text(composer)
    expected_len = len(expected_text.strip())
    actual_len = len(actual.strip())

    if expected_len == 0:
        raise ValueError("Expected prompt text is empty.")

    ratio = actual_len / expected_len
    if ratio < min_ratio:
        if page is not None and _prompt_attachment_present(page, expected_text):
            log_step(
                logger,
                "PASTE",
                "Paste verified via ChatGPT text attachment",
                expected_chars=expected_len,
                composer_chars=actual_len,
            )
            return
        raise RuntimeError(
            "Paste verification failed: "
            f"expected ~{expected_len} chars, got {actual_len} ({ratio:.0%})."
        )

    # Normalize newlines before comparison.
    # Pasting into a contenteditable div inflates \n to \n\n (Chrome wraps each line
    # in a <div>), so \n\n in the original becomes \n\n\n\n\n in innerText.
    # Collapsing all runs of newlines to a single \n makes both sides comparable.
    def _norm(t: str) -> str:
        return re.sub(r"[\r\n]+", "\n", t)

    expected_start = _norm(expected_text.strip())[:80]
    actual_norm = _norm(actual)
    if expected_start and expected_start not in actual_norm:
        raise RuntimeError(
            f"Paste verification failed: expected start not found in composer. "
            f"Expected[:80]={expected_start!r}  Actual[:120]={actual[:120]!r}"
        )

    log_step(
        logger,
        "PASTE",
        "Paste verified",
        expected_chars=expected_len,
        actual_chars=actual_len,
        ratio=f"{ratio:.0%}",
    )


# ChatGPT has changed this label before — check all known variants.
_ATTACHMENT_LABEL_VARIANTS = (
    "Show in text field",
    "View text",
    "Text attachment",
    "text file",
    "Expand",
)


def _prompt_attachment_present(page: Page, expected_text: str) -> bool:
    """ChatGPT may convert long pasted prompts into a text attachment card."""
    first_line = next((line.strip() for line in expected_text.splitlines() if line.strip()), "")
    if not first_line:
        return False
    try:
        label_found = any(
            page.get_by_text(label, exact=False).count() > 0
            for label in _ATTACHMENT_LABEL_VARIANTS
        )
        first_line_present = page.get_by_text(first_line[:80], exact=False).count() > 0
        return label_found and first_line_present
    except Exception:
        return False


def paste_text(page: Page, text: str, composer: Locator | None = None) -> None:
    """Paste text into ChatGPT composer with multiple UI-compatible fallbacks."""
    log_debug_step(logger, "PASTE", "Writing prompt to clipboard", chars=len(text))
    modifier = "Meta" if platform.system() == "Darwin" else "Control"
    target = composer or page.locator('div[contenteditable="true"], textarea').last

    target.click()
    human_pause(80, 180)
    write_clipboard(page, text)
    human_pause(80, 180)
    target.press(f"{modifier}+A")
    human_pause(40, 100)
    target.press("Backspace")
    human_pause(80, 160)
    target.press(f"{modifier}+V")
    human_pause(400, 700)
    if _composer_has_text(target):
        return
    if _prompt_attachment_present(page, text):
        return

    log_warning_step(logger, "PASTE", "Clipboard paste produced no text, trying direct insert")
    target.click()
    human_pause(80, 180)
    target.press(f"{modifier}+A")
    human_pause(40, 100)
    target.press("Backspace")
    human_pause(80, 160)
    page.keyboard.insert_text(text)
    human_pause(400, 700)
    if _composer_has_text(target):
        return

    log_warning_step(logger, "PASTE", "Direct insert produced no text, trying execCommand fallback")
    try:
        target.click()
        human_pause(80, 160)
        page.evaluate("document.execCommand('selectAll', false, null)")
        human_pause(40, 80)
        page.evaluate("(v) => document.execCommand('insertText', false, v)", text)
        human_pause(400, 700)
        if _composer_has_text(target) or _prompt_attachment_present(page, text):
            log_step(logger, "PASTE", "execCommand insertText succeeded")
            return
    except Exception as exc:
        log_warning_step(logger, "PASTE", "execCommand insert failed", error=str(exc))

    # Last resort: raw DOM inject. React may not detect this so the Send button
    # might stay disabled. _wait_until_send_ready() will surface that as an error.
    log_warning_step(logger, "PASTE", "All standard paste methods failed — attempting raw DOM inject")
    target.evaluate(
        """(el, value) => {
          el.focus();
          if (el instanceof HTMLTextAreaElement || el instanceof HTMLInputElement) {
            el.value = value;
          } else {
            el.textContent = value;
          }
          el.dispatchEvent(new InputEvent('beforeinput', {
            bubbles: true,
            cancelable: true,
            inputType: 'insertText',
            data: value
          }));
          el.dispatchEvent(new InputEvent('input', {
            bubbles: true,
            inputType: 'insertText',
            data: value
          }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        text,
    )
    human_pause(600, 900)


def _composer_has_text(composer: Locator) -> bool:
    try:
        return bool(read_composer_text(composer))
    except Exception:
        return False


def wait_for_page_ready(page: Page, timeout_ms: int = 60000) -> None:
    page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
    try:
        page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 12000))
    except Exception:
        # ChatGPT is a persistent SPA with constant background polling —
        # networkidle never truly fires. Extended pause lets React hydrate.
        pass
    human_pause(800, 1400)
