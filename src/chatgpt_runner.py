"""Playwright automation for ChatGPT Resume_GEN project."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from playwright.sync_api import Page, sync_playwright

from src.browser import (
    get_or_create_page,
    human_pause,
    launch_context,
    paste_text,
    read_clipboard,
    wait_for_page_ready,
)
from src.db import RunRecord, RunStore, utc_now_iso


@dataclass
class ChatGPTConfig:
    project_url: str
    project_name: str
    headed: bool
    slow_mo_ms: int
    profile_dir: str
    timeout_ms: int
    max_retries: int = 2
    retry_delay_seconds: int = 8
    browser_channel: str | None = "chrome"
    screenshot_on_error: bool = True
    capture_method: str = "copy_button"


class ChatGPTRunner:
    STABLE_TEXT_SECONDS = 2.0
    POLL_INTERVAL_SECONDS = 0.4

    ASSISTANT_SELECTOR = '[data-message-author-role="assistant"]'
    STOP_SELECTOR = 'button[data-testid="stop-button"], button[aria-label*="Stop"]'
    SEND_SELECTOR = (
        'button[data-testid="send-button"], '
        'button[aria-label*="Send prompt"], '
        'button[aria-label*="Send"]'
    )

    BLOCKED_PATTERNS = re.compile(
        r"(rate limit|too many requests|something went wrong|"
        r"verify you are human|just a moment|access denied|"
        r"unable to load|please try again later)",
        re.I,
    )

    def __init__(self, config: ChatGPTConfig, store: RunStore) -> None:
        self.config = config
        self.store = store
        self.profile_path = Path(config.profile_dir).resolve()
        self.profile_path.mkdir(parents=True, exist_ok=True)
        self.screenshot_dir = Path("output/screenshots")
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)

    def run(self, record: RunRecord) -> RunRecord:
        run_id = self.store.create_run(record)
        record.id = run_id
        started = time.time()
        record.started_at = utc_now_iso()
        self.store.update_run(run_id, started_at=record.started_at, status="running")

        last_error: Exception | None = None

        for attempt in range(1, self.config.max_retries + 2):
            try:
                output = self._run_once(record.prompt_text, attempt)
                record.output_text = output["text"]
                record.chat_url = output.get("chat_url")
                record.chat_title = output.get("chat_title")
                record.status = "success"
                record.metrics.update(output.get("metrics", {}))
                record.metrics["attempts"] = attempt
                last_error = None
                break
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                record.metrics["last_attempt_error"] = str(exc)
                record.metrics["attempts"] = attempt

                if attempt <= self.config.max_retries:
                    delay = self.config.retry_delay_seconds * attempt
                    print(f"Attempt {attempt} failed: {exc}. Retrying in {delay}s...")
                    time.sleep(delay)
                    continue

                record.status = "failed"
                record.error_message = str(exc)
                raise

        elapsed = round(time.time() - started, 2)
        record.completed_at = utc_now_iso()
        record.duration_seconds = elapsed
        self.store.update_run(
            run_id,
            completed_at=record.completed_at,
            duration_seconds=elapsed,
            status=record.status,
            output_text=record.output_text,
            error_message=record.error_message,
            chat_url=record.chat_url,
            chat_title=record.chat_title,
            output_word_count=len((record.output_text or "").split()),
            output_char_count=len(record.output_text or ""),
            metrics=record.metrics,
        )

        if last_error:
            raise last_error

        return record

    def _run_once(self, prompt_text: str, attempt: int) -> dict[str, Any]:
        browser_cfg = {
            "headed": self.config.headed,
            "slow_mo_ms": self.config.slow_mo_ms,
            "profile_dir": self.config.profile_dir,
            "channel": self.config.browser_channel,
        }

        with sync_playwright() as playwright:
            context = launch_context(playwright, browser_cfg)
            page = get_or_create_page(context)

            try:
                return self._execute_chat(page, prompt_text)
            except Exception as exc:
                if self.config.screenshot_on_error:
                    shot = self.screenshot_dir / f"run_fail_attempt_{attempt}_{int(time.time())}.png"
                    try:
                        page.screenshot(path=str(shot), full_page=True)
                        print(f"Saved debug screenshot: {shot}")
                    except Exception:
                        pass
                raise exc
            finally:
                context.close()

    def _execute_chat(self, page: Page, prompt_text: str) -> dict[str, Any]:
        page.goto(self.config.project_url, wait_until="domcontentloaded", timeout=60000)
        wait_for_page_ready(page)

        self._guard_against_blocks(page)

        if self._needs_login(page):
            raise RuntimeError(
                "ChatGPT login required. Run: python3 run.py --login"
            )

        self._dismiss_overlays(page)

        assistant_count_before = page.locator(self.ASSISTANT_SELECTOR).count()

        composer = self._find_composer(page)
        composer.scroll_into_view_if_needed()
        human_pause(150, 350)
        composer.click()
        human_pause(120, 280)
        paste_text(page, prompt_text)

        self._guard_against_blocks(page)
        self._click_send(page)
        self._wait_for_new_response(page, assistant_count_before)

        chat_url = page.url
        chat_title = self._extract_chat_title(page)
        output_text, capture_method = self._extract_latest_assistant_message(page)

        if not output_text.strip():
            raise RuntimeError("No assistant output captured from ChatGPT UI.")

        if self.BLOCKED_PATTERNS.search(output_text):
            raise RuntimeError(f"ChatGPT returned a blocked/error response: {output_text[:240]}")

        return {
            "text": output_text.strip(),
            "chat_url": chat_url,
            "chat_title": chat_title,
            "metrics": {
                "capture_method": capture_method,
                "response_lines": len(output_text.splitlines()),
                "response_paragraphs": len([p for p in output_text.split("\n\n") if p.strip()]),
                "prompt_char_count": len(prompt_text),
            },
        }

    def _guard_against_blocks(self, page: Page) -> None:
        body_text = page.locator("body").inner_text(timeout=5000)
        if self.BLOCKED_PATTERNS.search(body_text):
            raise RuntimeError(
                "ChatGPT page shows a block/challenge/rate-limit message. "
                "Use headed mode, log in manually, wait, then retry."
            )

    def _needs_login(self, page: Page) -> bool:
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

    def _dismiss_overlays(self, page: Page) -> None:
        for name in ("Close", "Dismiss", "Got it", "Continue", "OK"):
            button = page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$", re.I))
            if button.count() > 0:
                try:
                    if button.first.is_visible():
                        button.first.click()
                        human_pause(200, 400)
                except Exception:
                    pass

    def _find_composer(self, page: Page):
        selectors = [
            f'textarea[placeholder*="New chat in {self.config.project_name}"]',
            'div[contenteditable="true"]#prompt-textarea',
            'div[contenteditable="true"][data-testid="prompt-textarea"]',
            'textarea#prompt-textarea',
            'div[contenteditable="true"][translate="no"]',
            'div[contenteditable="true"]',
            "textarea",
        ]

        deadline = time.time() + 30
        while time.time() < deadline:
            for selector in selectors:
                locator = page.locator(selector).last
                if locator.count() > 0:
                    try:
                        if locator.is_visible() and locator.is_enabled():
                            return locator
                    except Exception:
                        continue
            human_pause(250, 500)

        raise RuntimeError("Could not find ChatGPT prompt input on project page.")

    def _click_send(self, page: Page) -> None:
        human_pause(300, 700)

        send = page.locator(self.SEND_SELECTOR).last
        if send.count() > 0:
            try:
                if send.is_visible() and send.is_enabled():
                    send.click()
                    human_pause(300, 600)
                    if self._generation_started(page):
                        return
            except Exception:
                pass

        page.keyboard.press("Enter")
        human_pause(400, 800)
        if self._generation_started(page):
            return

        raise RuntimeError("Could not send prompt — send button disabled or not found.")

    def _generation_started(self, page: Page) -> bool:
        if page.locator(self.STOP_SELECTOR).count() > 0:
            return True
        if page.locator('[data-message-author-role="user"]').count() > 0:
            return True
        return False

    def _wait_for_new_response(self, page: Page, assistant_count_before: int) -> None:
        timeout_seconds = self.config.timeout_ms / 1000
        deadline = time.time() + timeout_seconds
        saw_new_assistant = False

        while time.time() < deadline:
            stop = page.locator(self.STOP_SELECTOR).first
            if stop.count() > 0:
                try:
                    if stop.is_visible():
                        saw_new_assistant = True
                        human_pause(400, 800)
                        continue
                except Exception:
                    pass

            assistant_count = page.locator(self.ASSISTANT_SELECTOR).count()
            if assistant_count > assistant_count_before:
                saw_new_assistant = True

            if saw_new_assistant:
                assistant = page.locator(self.ASSISTANT_SELECTOR).last
                if assistant.count() > 0 and self._assistant_text_stable(page, assistant):
                    return

            human_pause(int(self.POLL_INTERVAL_SECONDS * 1000), int(self.POLL_INTERVAL_SECONDS * 1000) + 120)

        raise TimeoutError("Timed out waiting for ChatGPT response to finish.")

    def _assistant_text_stable(self, page: Page, assistant) -> bool:
        first = assistant.inner_text().strip()
        if not first:
            return False

        page.wait_for_timeout(int(self.STABLE_TEXT_SECONDS * 1000))
        second = assistant.inner_text().strip()
        if first != second:
            return False

        page.wait_for_timeout(800)
        third = assistant.inner_text().strip()
        return second == third and bool(third)

    def _extract_latest_assistant_message(self, page: Page) -> tuple[str, str]:
        assistant_messages = page.locator(self.ASSISTANT_SELECTOR)
        if assistant_messages.count() == 0:
            raise RuntimeError("Assistant message node not found.")

        if self.config.capture_method == "copy_button":
            copied = self._extract_via_copy_button(page, assistant_messages.last)
            if copied:
                return copied, "copy_button"

        dom_text = self._extract_via_dom(assistant_messages.last)
        if dom_text:
            return dom_text, "dom_fallback"

        raise RuntimeError("Could not capture assistant output via Copy button or DOM.")

    def _extract_via_copy_button(self, page: Page, assistant) -> str:
        assistant.scroll_into_view_if_needed()
        human_pause(250, 500)
        assistant.hover()
        human_pause(350, 650)

        copy_selectors = [
            'button[aria-label="Copy"]',
            'button[aria-label*="Copy"]',
            'button[data-testid*="copy"]',
            'button[data-testid*="Copy"]',
        ]

        search_roots = [
            assistant.locator("xpath=ancestor::article[1]"),
            assistant.locator("xpath=ancestor::div[contains(@class,'group')][1]"),
            page.locator('[data-message-author-role="assistant"]').last.locator(
                "xpath=ancestor::div[contains(@class,'group')][1]"
            ),
        ]

        for root in search_roots:
            if root.count() == 0:
                continue
            for selector in copy_selectors:
                button = root.locator(selector).first
                if button.count() == 0:
                    continue
                try:
                    if not button.is_visible():
                        root.hover()
                        human_pause(200, 350)
                    if button.is_visible() and button.is_enabled():
                        button.click()
                        human_pause(250, 500)
                        copied = read_clipboard(page).strip()
                        if copied:
                            return copied
                except Exception:
                    continue

        return ""

    def _extract_via_dom(self, assistant) -> str:
        text = assistant.inner_text().strip()
        if text:
            return text

        markdown = assistant.locator(".markdown, .prose, [class*='markdown']").last
        if markdown.count() > 0:
            return markdown.inner_text().strip()

        return ""

    def _extract_chat_title(self, page: Page) -> str | None:
        title_selectors = [
            '[data-testid="conversation-title"]',
            "header h1",
            "h1",
        ]
        for selector in title_selectors:
            locator = page.locator(selector).first
            if locator.count() > 0:
                try:
                    text = locator.inner_text().strip()
                except Exception:
                    continue
                if text and text.lower() != self.config.project_name.lower():
                    return text
        return None
