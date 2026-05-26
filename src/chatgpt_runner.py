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
    verify_paste,
    wait_for_page_ready,
    write_clipboard,
)
from src.auth_flow import is_login_required, wait_for_manual_login
from src.db import RunRecord, RunStore, utc_now_iso
from src.logging_setup import (
    attach_run_log_handler,
    detach_run_log_handler,
    get_logger,
    log_debug_step,
    log_error_step,
    log_step,
    log_warning_step,
    set_run_context,
    step_timer,
)

logger = get_logger("runner")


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
    min_output_chars: int = 200
    paste_min_ratio: float = 0.92
    stable_checks: int = 3
    login_wait_seconds: int = 300


class ChatGPTRunner:
    STABLE_TEXT_SECONDS = 2.0
    POLL_INTERVAL_SECONDS = 0.4

    ASSISTANT_SELECTOR = '[data-message-author-role="assistant"]'
    STOP_SELECTOR = (
        '#composer-submit-button[data-testid="stop-button"], '
        '#composer-submit-button[aria-label="Stop answering"], '
        'button[data-testid="stop-button"], '
        'button[aria-label*="Stop"]'
    )
    SEND_SELECTOR = (
        '#composer-submit-button:not([data-testid="stop-button"]):not([aria-label="Stop answering"]), '
        'button[data-testid="send-button"], '
        'button[aria-label*="Send prompt"], '
        'button[aria-label*="Send"]'
    )
    # Matches ChatGPT UI: button[type=button][aria-label=Copy].rounded-full.size-9
    COPY_SELECTORS = (
        'button[type="button"][aria-label="Copy"]',
        'button[aria-label="Copy"]',
        'button.rounded-full[aria-label="Copy"]',
    )
    ASSISTANT_TURN_SELECTORS = (
        "xpath=ancestor::article[1]",
        "xpath=ancestor::div[@data-testid='conversation-turn'][1]",
        "xpath=ancestor::div[contains(@class,'agent-turn')][1]",
        "xpath=ancestor::div[contains(@class,'group')][1]",
    )

    ERROR_BANNER_PATTERNS = re.compile(
        r"(rate limit|too many requests|verify you are human|"
        r"just a moment\.\.\.|access denied|usage limit reached|"
        r"something went wrong\. please try again)",
        re.I,
    )

    PROMPT_SECTION_MARKERS = (
        "## JOB DESCRIPTION",
        "## BASE RESUME",
        "## OUTPUT FORMAT",
    )

    CLIPBOARD_SENTINEL = "__CHATGEN_CLIPBOARD_EMPTY__"
    READING_DOCUMENTS_RE = re.compile(r"reading documents", re.I)

    def __init__(
        self,
        config: ChatGPTConfig,
        store: RunStore,
        project_root: Path | None = None,
        logging_config: dict[str, Any] | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.project_root = project_root or Path.cwd()
        self.logging_config = logging_config or {}
        self.profile_path = Path(config.profile_dir).resolve()
        self.profile_path.mkdir(parents=True, exist_ok=True)
        self.screenshot_dir = Path("output/screenshots")
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self._active_run_id: int | None = None
        self._interrupted = False

    def run(self, record: RunRecord) -> RunRecord:
        run_id = self.store.create_run(record)
        self._active_run_id = run_id
        self._interrupted = False
        record.id = run_id
        set_run_context(run_id)

        run_log_path = attach_run_log_handler(
            self.project_root,
            run_id,
            {"logging": self.logging_config},
        )
        record.metrics["log_file"] = str(run_log_path)

        started = time.time()
        record.started_at = utc_now_iso()
        self.store.update_run(run_id, started_at=record.started_at, status="running")

        log_step(
            logger,
            "RUN",
            "Automation run started",
            project=self.config.project_name,
            prompt_chars=len(record.prompt_text),
            capture_method=self.config.capture_method,
        )

        try:
            for attempt in range(1, self.config.max_retries + 2):
                set_run_context(run_id, attempt)
                log_step(logger, "RUN", "Attempt started", attempt=attempt)
                try:
                    output = self._run_once(record.prompt_text, attempt)
                    record.output_text = output["text"]
                    record.chat_url = output.get("chat_url")
                    record.chat_title = output.get("chat_title")
                    record.status = "success"
                    record.metrics.update(output.get("metrics", {}))
                    record.metrics["attempts"] = attempt
                    log_step(
                        logger,
                        "RUN",
                        "Attempt succeeded",
                        attempt=attempt,
                        output_chars=len(record.output_text or ""),
                        capture_method=record.metrics.get("capture_method"),
                    )
                    break
                except Exception as exc:  # noqa: BLE001
                    record.metrics["last_attempt_error"] = str(exc)
                    record.metrics["attempts"] = attempt
                    log_error_step(logger, "RUN", "Attempt failed", attempt=attempt, error=str(exc))

                    if attempt <= self.config.max_retries:
                        delay = self.config.retry_delay_seconds * attempt
                        log_warning_step(
                            logger,
                            "RUN",
                            "Retry scheduled",
                            attempt=attempt,
                            delay_s=delay,
                        )
                        time.sleep(delay)
                        continue

                    record.status = "failed"
                    record.error_message = str(exc)
                    raise
        finally:
            elapsed = round(time.time() - started, 2)
            record.completed_at = utc_now_iso()
            record.duration_seconds = elapsed
            final_status = "interrupted" if self._interrupted else record.status
            record.status = final_status
            self.store.update_run(
                run_id,
                completed_at=record.completed_at,
                duration_seconds=elapsed,
                status=final_status,
                output_text=record.output_text,
                error_message=record.error_message,
                chat_url=record.chat_url,
                chat_title=record.chat_title,
                output_word_count=len((record.output_text or "").split()),
                output_char_count=len(record.output_text or ""),
                metrics=record.metrics,
            )
            log_step(
                logger,
                "RUN",
                "Automation run finished",
                run_id=run_id,
                status=final_status,
                duration_s=elapsed,
                chat_url=record.chat_url,
            )
            detach_run_log_handler()
            set_run_context(None)
            self._active_run_id = None

        return record

    def mark_interrupted(self, message: str = "Interrupted by user") -> None:
        if self._active_run_id is None:
            return
        self._interrupted = True
        log_warning_step(logger, "RUN", "Run interrupted", message=message)
        self.store.update_run(
            self._active_run_id,
            status="interrupted",
            completed_at=utc_now_iso(),
            error_message=message,
        )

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
                        log_warning_step(
                            logger,
                            "DEBUG",
                            "Failure screenshot saved",
                            path=str(shot),
                            attempt=attempt,
                        )
                    except Exception as shot_exc:
                        log_error_step(logger, "DEBUG", "Screenshot failed", error=str(shot_exc))
                raise exc
            finally:
                context.close()

    def _execute_chat(self, page: Page, prompt_text: str) -> dict[str, Any]:
        with step_timer(logger, "NAV", "Open fresh Resume_GEN project chat"):
            self._ensure_fresh_project_chat(page)

        if is_login_required(page):
            if not self.config.headed:
                raise RuntimeError("ChatGPT login required. Run: python3 run.py --login")
            wait_for_manual_login(
                page,
                self.config.project_url,
                self.config.project_name,
                timeout_seconds=self.config.login_wait_seconds,
            )

        log_step(logger, "NAV", "Session check passed", url=page.url)
        self._dismiss_overlays(page)
        self._check_error_banners(page)

        assistant_count_before = page.locator(self.ASSISTANT_SELECTOR).count()
        log_debug_step(logger, "NAV", "Assistant message baseline", count=assistant_count_before)
        if assistant_count_before > 0:
            raise RuntimeError(
                f"Fresh chat check failed: found {assistant_count_before} existing assistant messages."
            )

        with step_timer(logger, "PASTE", "Paste combined prompt"):
            composer = self._find_composer(page)
            composer.scroll_into_view_if_needed()
            human_pause(150, 350)
            composer.click()
            human_pause(120, 280)
            paste_text(page, prompt_text, composer=composer)
            verify_paste(composer, prompt_text, min_ratio=self.config.paste_min_ratio, page=page)

        self._check_error_banners(page)

        with step_timer(logger, "SEND", "Submit prompt to ChatGPT"):
            self._click_send(page)

        with step_timer(logger, "WAIT", "Wait for ChatGPT response"):
            self._wait_for_generation_to_start(page, assistant_count_before)
            self._wait_for_new_response(page)
            self._wait_for_copy_button(page)

        chat_url = page.url
        chat_title = self._extract_chat_title(page)
        log_step(logger, "CAPTURE", "Chat metadata captured", chat_url=chat_url, chat_title=chat_title)

        with step_timer(logger, "CAPTURE", "Extract assistant output"):
            output_text, capture_method = self._extract_latest_assistant_message(page, prompt_text)

        if len(output_text.strip()) < self.config.min_output_chars:
            raise RuntimeError(
                f"Output too short ({len(output_text.strip())} chars). "
                f"Minimum required: {self.config.min_output_chars}."
            )

        log_step(
            logger,
            "CAPTURE",
            "Output captured successfully",
            method=capture_method,
            chars=len(output_text.strip()),
            lines=len(output_text.splitlines()),
        )

        return {
            "text": output_text.strip(),
            "chat_url": chat_url,
            "chat_title": chat_title,
            "metrics": {
                "capture_method": capture_method,
                "response_lines": len(output_text.splitlines()),
                "response_paragraphs": len([p for p in output_text.split("\n\n") if p.strip()]),
                "prompt_char_count": len(prompt_text),
                "output_char_count": len(output_text.strip()),
                "fresh_chat_verified": True,
                "paste_verified": True,
            },
        }

    def _ensure_fresh_project_chat(self, page: Page) -> None:
        log_step(logger, "NAV", "Navigating to project URL", url=self.config.project_url)
        page.goto(self.config.project_url, wait_until="domcontentloaded", timeout=60000)
        wait_for_page_ready(page)
        log_debug_step(logger, "NAV", "Initial page loaded", current_url=page.url)

        if self._is_chat_conversation_url(page.url):
            log_warning_step(logger, "NAV", "Redirected to old chat, returning to project page")
            page.goto(self.config.project_url, wait_until="domcontentloaded", timeout=60000)
            wait_for_page_ready(page)

        self._click_new_chat_if_available(page)

        if page.locator(self.ASSISTANT_SELECTOR).count() > 0:
            log_warning_step(logger, "NAV", "Existing assistant messages found, reloading project page")
            page.goto(self.config.project_url, wait_until="domcontentloaded", timeout=60000)
            wait_for_page_ready(page)
            self._click_new_chat_if_available(page)

        assistant_count = page.locator(self.ASSISTANT_SELECTOR).count()
        log_step(logger, "NAV", "Fresh chat verified", assistant_messages=assistant_count, url=page.url)
        if assistant_count > 0:
            raise RuntimeError(
                "Could not open a fresh project chat. "
                "Close other ChatGPT tabs using the same profile and retry."
            )

    def _is_chat_conversation_url(self, url: str) -> bool:
        return bool(re.search(r"/c/[a-z0-9-]+", url, re.I))

    def _click_new_chat_if_available(self, page: Page) -> None:
        patterns = [
            re.compile(rf"new chat in {re.escape(self.config.project_name)}", re.I),
            re.compile(r"new chat", re.I),
        ]
        for pattern in patterns:
            button = page.get_by_role("button", name=pattern)
            if button.count() > 0:
                try:
                    candidate = button.first
                    if candidate.is_visible():
                        candidate.click()
                        human_pause(300, 600)
                        log_step(logger, "NAV", "Clicked new chat button", pattern=pattern.pattern)
                        return
                except Exception:
                    continue

    def _check_error_banners(self, page: Page) -> None:
        selectors = [
            '[role="alert"]',
            '[data-testid*="error"]',
            ".text-red-500",
            ".text-danger",
        ]
        for selector in selectors:
            locator = page.locator(selector)
            if locator.count() == 0:
                continue
            for i in range(min(locator.count(), 3)):
                try:
                    text = locator.nth(i).inner_text(timeout=1000).strip()
                except Exception:
                    continue
                if text and self.ERROR_BANNER_PATTERNS.search(text):
                    log_error_step(logger, "GUARD", "ChatGPT error banner detected", banner=text[:200])
                    raise RuntimeError(f"ChatGPT error banner detected: {text[:200]}")

        try:
            title = page.title().lower()
        except Exception:
            title = ""
        if "just a moment" in title or "attention required" in title:
            log_error_step(logger, "GUARD", "Cloudflare challenge detected", page_title=title)
            raise RuntimeError("ChatGPT challenge page detected (Cloudflare).")

    def _needs_login(self, page: Page) -> bool:
        needs_login = is_login_required(page)
        if needs_login:
            log_warning_step(logger, "AUTH", "Login required", url=page.url)
        return needs_login

    def _dismiss_overlays(self, page: Page) -> None:
        for name in ("Close", "Dismiss", "Got it", "Continue", "OK", "Not now"):
            button = page.get_by_role("button", name=re.compile(rf"^{re.escape(name)}$", re.I))
            if button.count() > 0:
                try:
                    if button.first.is_visible():
                        button.first.click()
                        human_pause(200, 400)
                        log_debug_step(logger, "UI", "Dismissed overlay", button=name)
                except Exception:
                    pass

    def _find_composer(self, page: Page):
        selectors = [
            f'textarea[placeholder*="New chat in {self.config.project_name}"]',
            f'div[contenteditable="true"][data-placeholder*="New chat in {self.config.project_name}"]',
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
                            log_step(logger, "UI", "Composer found", selector=selector)
                            return locator
                    except Exception:
                        continue
            human_pause(250, 500)

        raise RuntimeError("Could not find ChatGPT prompt input on project page.")

    def _click_send(self, page: Page) -> None:
        self._wait_until_send_ready(page)
        human_pause(200, 400)

        for selector in (
            '#composer-submit-button:not([data-testid="stop-button"]):not([aria-label="Stop answering"])',
            'button[data-testid="send-button"]',
            'button[aria-label*="Send prompt"]',
            'button[aria-label*="Send"]',
        ):
            send = page.locator(selector).last
            if send.count() == 0:
                continue
            try:
                if send.is_visible() and send.is_enabled():
                    send.click()
                    log_step(logger, "SEND", "Clicked ChatGPT submit button", selector=selector)
                    human_pause(300, 700)
                    return
            except Exception:
                continue

        page.keyboard.press("Enter")
        human_pause(400, 800)
        log_step(logger, "SEND", "Pressed Enter as send fallback")

    def _wait_until_send_ready(self, page: Page) -> None:
        deadline = time.time() + 30
        while time.time() < deadline:
            if self._visible_stop_button(page):
                raise RuntimeError("Cannot send while ChatGPT is already generating.")
            send = page.locator(self.SEND_SELECTOR).last
            if send.count() > 0:
                try:
                    if send.is_visible() and send.is_enabled():
                        log_step(logger, "UI_STATE", "READY_TO_SEND")
                        return
                except Exception:
                    pass
            self._check_error_banners(page)
            human_pause(250, 500)
        raise RuntimeError("Send button did not become ready.")

    def _wait_for_generation_to_start(self, page: Page, assistant_count_before: int) -> None:
        deadline = time.time() + 45
        while time.time() < deadline:
            if self._visible_stop_button(page):
                log_step(logger, "UI_STATE", "GENERATION_RUNNING")
                return
            if self._reading_documents_visible(page):
                log_step(logger, "UI_STATE", "READING_DOCUMENTS")
                return
            if page.locator(self.ASSISTANT_SELECTOR).count() > assistant_count_before:
                log_step(logger, "UI_STATE", "ASSISTANT_STARTED")
                return
            self._check_error_banners(page)
            human_pause(300, 600)
        raise RuntimeError("Prompt was submitted, but ChatGPT generation did not start.")

    def _visible_stop_button(self, page: Page) -> bool:
        stop = page.locator(self.STOP_SELECTOR).first
        if stop.count() == 0:
            return False
        try:
            return stop.is_visible()
        except Exception:
            return False

    def _reading_documents_visible(self, page: Page) -> bool:
        try:
            return page.get_by_text(self.READING_DOCUMENTS_RE).count() > 0
        except Exception:
            return False

    def _wait_for_new_response(self, page: Page) -> None:
        timeout_seconds = self.config.timeout_ms / 1000
        deadline = time.time() + timeout_seconds
        saw_assistant = False
        last_progress_log = 0.0
        stop_was_visible = False
        stop_clear_since: float | None = None

        while time.time() < deadline:
            if self._visible_stop_button(page) or self._reading_documents_visible(page):
                stop_was_visible = True
                stop_clear_since = None
                now = time.time()
                if now - last_progress_log >= 15:
                    log_debug_step(logger, "WAIT", "ChatGPT still generating or reading documents")
                    last_progress_log = now
                human_pause(400, 800)
                continue

            if stop_was_visible and stop_clear_since is None:
                stop_clear_since = time.time()
                log_step(logger, "UI_STATE", "GENERATION_STOP_BUTTON_CLEARED")
                human_pause(700, 1200)
                continue

            assistant = page.locator(self.ASSISTANT_SELECTOR).last
            if assistant.count() > 0:
                saw_assistant = True
                if self._assistant_text_stable(page, assistant):
                    text = assistant.inner_text().strip()
                    if len(text) >= self.config.min_output_chars:
                        log_step(
                            logger,
                            "WAIT",
                            "Response complete",
                            chars=len(text),
                            min_required=self.config.min_output_chars,
                        )
                        log_step(logger, "UI_STATE", "GENERATION_DONE")
                        return
                    log_debug_step(
                        logger,
                        "WAIT",
                        "Response stable but too short so far",
                        chars=len(text),
                    )

            human_pause(int(self.POLL_INTERVAL_SECONDS * 1000), int(self.POLL_INTERVAL_SECONDS * 1000) + 120)

        if not saw_assistant:
            raise TimeoutError("Timed out waiting for ChatGPT to start responding.")
        raise TimeoutError("Timed out waiting for ChatGPT response to finish.")

    def _assistant_text_stable(self, page: Page, assistant) -> bool:
        samples: list[str] = []

        for _ in range(self.config.stable_checks):
            text = assistant.inner_text().strip()
            if not text:
                return False
            samples.append(text)
            page.wait_for_timeout(int(self.STABLE_TEXT_SECONDS * 1000))

        return len(set(samples)) == 1

    def _wait_for_copy_button(self, page: Page) -> None:
        deadline = time.time() + 60
        while time.time() < deadline:
            if self._visible_stop_button(page) or self._reading_documents_visible(page):
                human_pause(400, 700)
                continue
            button = self._copy_button_for_latest_assistant(page)
            if button is not None:
                log_step(logger, "UI_STATE", "COPY_READY")
                return
            human_pause(300, 500)
        raise RuntimeError("Copy button did not appear on latest assistant message.")

    def _latest_assistant_turn(self, page: Page):
        assistant = page.locator(self.ASSISTANT_SELECTOR).last
        if assistant.count() == 0:
            return None, None

        for turn_selector in self.ASSISTANT_TURN_SELECTORS:
            turn = assistant.locator(turn_selector)
            if turn.count() > 0:
                return assistant, turn.first
        return assistant, assistant

    def _copy_button_for_latest_assistant(self, page: Page):
        assistant, turn = self._latest_assistant_turn(page)
        if assistant is None:
            return None

        try:
            turn.scroll_into_view_if_needed()
            turn.hover()
            human_pause(250, 450)
        except Exception:
            assistant.hover()
            human_pause(250, 450)

        search_roots = [turn, assistant]
        for root in search_roots:
            for selector in self.COPY_SELECTORS:
                button = root.locator(selector).first
                if button.count() == 0:
                    continue
                try:
                    if button.is_enabled():
                        log_debug_step(logger, "CAPTURE", "Copy button located", selector=selector)
                        return button
                except Exception:
                    continue
        return None

    def _extract_latest_assistant_message(self, page: Page, prompt_text: str) -> tuple[str, str]:
        assistant_messages = page.locator(self.ASSISTANT_SELECTOR)
        if assistant_messages.count() == 0:
            raise RuntimeError("Assistant message node not found.")

        if self.config.capture_method == "copy_button":
            copied = self._extract_via_copy_button(page, assistant_messages.last, prompt_text)
            if copied:
                log_step(logger, "CAPTURE", "Copied output from ChatGPT Copy button", chars=len(copied))
                return copied, "copy_button"

        log_warning_step(logger, "CAPTURE", "Copy button capture failed, falling back to DOM scrape")
        dom_text = self._extract_via_dom(assistant_messages.last)
        if dom_text:
            self._verify_captured_output(dom_text, prompt_text)
            log_step(logger, "CAPTURE", "Captured output via DOM fallback", chars=len(dom_text))
            return dom_text, "dom_fallback"

        raise RuntimeError("Could not capture assistant output via Copy button or DOM.")

    def _extract_via_copy_button(self, page: Page, assistant, prompt_text: str) -> str:
        _, turn = self._latest_assistant_turn(page)
        target = turn if turn is not None else assistant
        target.scroll_into_view_if_needed()
        human_pause(250, 500)
        target.hover()
        human_pause(350, 650)

        write_clipboard(page, self.CLIPBOARD_SENTINEL)
        human_pause(100, 200)
        log_debug_step(logger, "CAPTURE", "Clipboard cleared with sentinel")

        button = self._copy_button_for_latest_assistant(page)
        if button is None:
            target.hover()
            human_pause(200, 350)
            button = self._copy_button_for_latest_assistant(page)

        if button is None:
            log_warning_step(logger, "CAPTURE", "Copy button not found after hover")
            return ""

        try:
            button.click()
        except Exception:
            log_warning_step(logger, "CAPTURE", "Normal copy click failed, forcing click")
            button.click(force=True)

        human_pause(300, 600)

        copied = read_clipboard(page).strip()
        if copied == self.CLIPBOARD_SENTINEL:
            human_pause(200, 400)
            copied = read_clipboard(page).strip()

        if not copied or copied == self.CLIPBOARD_SENTINEL:
            log_warning_step(logger, "CAPTURE", "Clipboard unchanged after Copy click")
            return ""

        log_debug_step(logger, "CAPTURE", "Clipboard read after Copy click", chars=len(copied))
        self._verify_captured_output(copied, prompt_text)
        return copied

    def _verify_captured_output(self, captured: str, prompt_text: str) -> None:
        captured = captured.strip()
        prompt_text = prompt_text.strip()

        if not captured:
            raise RuntimeError("Captured output is empty.")

        if captured == prompt_text:
            raise RuntimeError("Captured output matches prompt text — likely copied wrong content.")

        marker_hits = sum(1 for marker in self.PROMPT_SECTION_MARKERS if marker in captured)
        if marker_hits >= 2:
            raise RuntimeError(
                "Captured output looks like the input prompt (section markers detected), not the resume."
            )

        if len(prompt_text) > 500:
            prompt_prefix = prompt_text[:300]
            if captured.startswith(prompt_prefix[:200]):
                raise RuntimeError("Captured output appears to start with the pasted prompt.")

        overlap_ratio = len(captured) / max(len(prompt_text), 1)
        if overlap_ratio > 0.95 and prompt_text[:400] in captured:
            raise RuntimeError("Captured output is too similar to prompt text.")

    def _extract_via_dom(self, assistant) -> str:
        markdown = assistant.locator(".markdown, .prose, [class*='markdown']").last
        if markdown.count() > 0:
            text = markdown.inner_text().strip()
            if text:
                return text

        text = assistant.inner_text().strip()
        if text.startswith("Thought for "):
            lines = text.splitlines()
            if len(lines) > 1:
                return "\n".join(lines[1:]).strip()
        return text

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
