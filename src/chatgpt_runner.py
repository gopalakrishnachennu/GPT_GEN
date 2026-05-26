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
from src.progress import RunProgress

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
        'button[aria-label*="Stop"], '
        'button[aria-label*="stop"], '
        'button[aria-label="Pause"], '
        '[data-testid="stop-button"]'
    )
    SEND_SELECTOR = (
        '#composer-submit-button:not([data-testid="stop-button"]):not([aria-label="Stop answering"]), '
        'button[data-testid="send-button"], '
        'button[aria-label*="Send prompt"], '
        'button[aria-label*="Send"]'
    )
    # Copy button selectors — broad to handle ChatGPT UI variations and project pages
    COPY_SELECTORS = (
        'button[aria-label="Copy"]',
        'button[aria-label="Copy response"]',
        'button[aria-label="Copy message"]',
        'button[aria-label="Copy to clipboard"]',
        'button[type="button"][aria-label="Copy"]',
        'button.rounded-full[aria-label="Copy"]',
        # Case-insensitive partial — catches any remaining variants
        'button[aria-label*="opy"]',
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
        progress: RunProgress | None = None,
        external_context=None,
    ) -> None:
        self.config = config
        self.store = store
        self.project_root = project_root or Path.cwd()
        self.logging_config = logging_config or {}
        self.progress = progress
        self.profile_path = Path(config.profile_dir).resolve()
        self.profile_path.mkdir(parents=True, exist_ok=True)
        self.screenshot_dir = Path("output/screenshots")
        self.screenshot_dir.mkdir(parents=True, exist_ok=True)
        self._active_run_id: int | None = None
        self._interrupted = False
        # When set, the runner reuses this browser context and switches tabs
        # instead of launching a new browser window for every run.
        self._external_context = external_context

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
        if self.progress:
            self.progress.start()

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
                        if self.progress:
                            self.progress.attempt_failed(
                                attempt,
                                self.config.max_retries + 1,
                                str(exc),
                                retry_delay=delay,
                            )
                        time.sleep(delay)
                        continue

                    record.status = "failed"
                    record.error_message = str(exc)
                    if self.progress:
                        self.progress.run_failed(str(exc))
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
            if self.progress:
                self.progress.finish(
                    final_status,
                    elapsed,
                    chars=len(record.output_text or ""),
                )
            detach_run_log_handler()
            set_run_context(None)
            self._active_run_id = None

        return record

    def mark_interrupted(self, message: str = "Interrupted by user") -> None:
        if self._active_run_id is None:
            return
        self._interrupted = True
        log_warning_step(logger, "RUN", "Run interrupted", reason=message)
        self.store.update_run(
            self._active_run_id,
            status="interrupted",
            completed_at=utc_now_iso(),
            error_message=message,
        )

    def _get_or_open_project_tab(self, context):
        """Switch to this project's existing tab, or open a new tab.

        Each ChatGPT project gets its own dedicated tab. We look for a tab
        whose URL contains the project URL fragment so Resume_GEN and
        ATS_Evaluator each stay in their own tab without interfering.
        Never closes tabs — the browser stays visible throughout the session.
        """
        # Extract a stable URL fragment to identify this project's tab.
        # e.g. "g-p-6a1554d86cc48..." from the project URL
        project_url = self.config.project_url
        project_name = self.config.project_name
        url_fragment = project_url.rstrip("/").split("/")[-1]  # e.g. project name slug

        # Per-project tab registry stored on the context object so it survives
        # across multiple ChatGPTRunner instances in the same ATS loop.
        if not hasattr(context, "_project_tab_registry"):
            context._project_tab_registry = {}
        registry: dict = context._project_tab_registry

        # ── Step 1: return the registered tab for this project if still alive ─
        if project_name in registry:
            assigned = registry[project_name]
            try:
                _ = assigned.url  # raises if page is closed
                assigned.bring_to_front()
                log_step(logger, "TAB", "Reused registered project tab",
                         url=assigned.url, project=project_name)
                return assigned
            except Exception:
                log_warning_step(logger, "TAB", "Registered tab was closed — will reassign",
                                 project=project_name)
                del registry[project_name]

        # ── Step 2: adopt an existing unregistered tab for this project ───────
        registered_pages = set(registry.values())
        for page in context.pages:
            if page in registered_pages:
                continue
            if url_fragment in page.url or project_url in page.url:
                registry[project_name] = page
                page.bring_to_front()
                log_step(logger, "TAB", "Adopted existing tab by URL",
                         url=page.url, project=project_name)
                return page

        # ── Step 3: adopt any unregistered chatgpt.com tab ────────────────────
        for page in context.pages:
            if page in registered_pages:
                continue
            if "chatgpt.com" in page.url:
                registry[project_name] = page
                page.bring_to_front()
                log_step(logger, "TAB", "Adopted idle ChatGPT tab",
                         url=page.url, project=project_name)
                return page

        # ── Step 4: nothing suitable — open exactly one new tab ───────────────
        page = context.new_page()
        registry[project_name] = page
        log_step(logger, "TAB", "Opened new tab for project", project=project_name)
        return page

    def _run_once(self, prompt_text: str, attempt: int) -> dict[str, Any]:
        trace_dir = self.project_root / "output" / "traces"
        trace_dir.mkdir(parents=True, exist_ok=True)
        ts = int(time.time())

        # ── Shared-context path (tab switching — no browser restart) ──────────
        if self._external_context is not None:
            context = self._external_context
            page = self._get_or_open_project_tab(context)
            try:
                result = self._execute_chat(page, prompt_text)
                return result
            except Exception as exc:
                if self.config.screenshot_on_error:
                    shot = self.screenshot_dir / f"run_fail_attempt_{attempt}_{ts}.png"
                    try:
                        page.screenshot(path=str(shot), full_page=True)
                        log_warning_step(
                            logger, "DEBUG", "Failure screenshot saved", path=str(shot), attempt=attempt,
                        )
                    except Exception:
                        pass
                raise exc
            # Context is NOT closed — it's shared across all runs.

        # ── Standalone path (own browser per run — existing behaviour) ────────
        browser_cfg = {
            "headed": self.config.headed,
            "slow_mo_ms": self.config.slow_mo_ms,
            "profile_dir": self.config.profile_dir,
            "channel": self.config.browser_channel,
        }

        with sync_playwright() as playwright:
            context = launch_context(playwright, browser_cfg)
            context.tracing.start(screenshots=True, snapshots=True)
            page = get_or_create_page(context)

            try:
                result = self._execute_chat(page, prompt_text)
                context.tracing.stop()
                return result
            except Exception as exc:
                trace_path = trace_dir / f"trace_attempt_{attempt}_{ts}.zip"
                try:
                    context.tracing.stop(path=str(trace_path))
                    log_warning_step(
                        logger, "DEBUG", "Failure trace saved", path=str(trace_path), attempt=attempt,
                    )
                except Exception as trace_exc:
                    log_error_step(logger, "DEBUG", "Trace save failed", error=str(trace_exc))

                if self.config.screenshot_on_error:
                    shot = self.screenshot_dir / f"run_fail_attempt_{attempt}_{ts}.png"
                    try:
                        page.screenshot(path=str(shot), full_page=True)
                        log_warning_step(
                            logger, "DEBUG", "Failure screenshot saved", path=str(shot), attempt=attempt,
                        )
                    except Exception as shot_exc:
                        log_error_step(logger, "DEBUG", "Screenshot failed", error=str(shot_exc))
                raise exc
            finally:
                context.close()

    def _execute_chat(self, page: Page, prompt_text: str) -> dict[str, Any]:
        p = self.progress
        if p:
            p.chatgpt_opening()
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

        if p:
            p.chatgpt_opened()
        log_step(logger, "NAV", "Session check passed", url=page.url)
        self._dismiss_overlays(page)
        self._probe_page_selectors(page)
        self._check_error_banners(page)

        assistant_count_before = page.locator(self.ASSISTANT_SELECTOR).count()
        log_debug_step(logger, "NAV", "Assistant message baseline", count=assistant_count_before)
        if assistant_count_before > 0:
            raise RuntimeError(
                f"Fresh chat check failed: found {assistant_count_before} existing assistant messages."
            )

        with step_timer(logger, "PASTE", "Paste combined prompt"):
            if p:
                p.pasting()
            composer = self._find_composer(page)
            composer.scroll_into_view_if_needed()
            human_pause(150, 350)
            composer.click()
            human_pause(120, 280)
            paste_text(page, prompt_text, composer=composer)
            verify_paste(composer, prompt_text, min_ratio=self.config.paste_min_ratio, page=page)
            if p:
                p.pasted()

        self._check_error_banners(page)

        # Count copy buttons BEFORE sending so we can detect the NEW one that
        # appears only after generation finishes.  The project page UI itself can
        # contain copy buttons (sidebar, project info) that would otherwise fire
        # the "done" signal in 0.04 s on an empty page.
        _copy_sel = ", ".join(self.COPY_SELECTORS)
        copy_count_before = page.locator(_copy_sel).count()
        log_debug_step(logger, "NAV", "Copy button baseline", count=copy_count_before)

        with step_timer(logger, "SEND", "Submit prompt to ChatGPT"):
            if p:
                p.sending()
            self._click_send(page)

        if p:
            p.generation_started()

        with step_timer(logger, "WAIT", "Wait for ChatGPT response"):
            self._wait_for_generation_to_start(page, assistant_count_before)
            self._wait_for_new_response(page, copy_count_before=copy_count_before)
            self._wait_for_copy_button(page, copy_count_before=copy_count_before)

        # 5-second reading pause — lets the page fully settle after streaming
        # ends and gives an authentic human-reading feel before copying.
        log_step(logger, "WAIT", "Reading pause (5 s) before capture")
        page.wait_for_timeout(5000)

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
        if p:
            p.generation_done(chars=len(output_text.strip()))
            p.captured(capture_method, len(output_text.strip()))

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

    def _probe_page_selectors(self, page: Page) -> None:
        """Log presence of key selectors after page load — surfaces UI changes early."""
        probes = {
            "composer_aria": f'div[contenteditable="true"][aria-label*="New chat in {self.config.project_name}"]',
            "composer_id": 'div[contenteditable="true"]#prompt-textarea',
            "composer_generic": 'div[contenteditable="true"]',
            "send_button": '#composer-submit-button',
            "assistant_role": '[data-message-author-role="assistant"]',
            "copy_button": 'button[aria-label="Copy"]',
            "stop_button": 'button[data-testid="stop-button"]',
        }
        for name, selector in probes.items():
            try:
                count = page.locator(selector).count()
                if count == 0:
                    log_warning_step(logger, "PROBE", "Selector absent — may need update", name=name, selector=selector)
                else:
                    log_debug_step(logger, "PROBE", "Selector OK", name=name, count=count)
            except Exception as exc:
                log_warning_step(logger, "PROBE", "Selector probe error", name=name, error=str(exc))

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
            # Project-page inline composer (aria-label variant — new ChatGPT UI)
            f'div[contenteditable="true"][aria-label*="New chat in {self.config.project_name}"]',
            f'div[contenteditable="true"][data-placeholder*="New chat in {self.config.project_name}"]',
            # Standard chat-page composer selectors
            'div[contenteditable="true"]#prompt-textarea',
            'div[contenteditable="true"][data-testid="prompt-textarea"]',
            'div[contenteditable="true"][translate="no"]',
            'div[contenteditable="true"]',
            # Textarea fallbacks — listed last because ChatGPT often has a hidden
            # fallback <textarea> alongside the real contenteditable div; putting
            # textarea first caused wait_for_selector to latch onto the hidden one.
            f'textarea[placeholder*="New chat in {self.config.project_name}"]',
            'textarea#prompt-textarea',
            "textarea",
        ]

        # Wait only on div[contenteditable] variants first — textarea entries are
        # often hidden fallback elements that make wait_for_selector time out.
        div_selectors = [s for s in selectors if s.startswith("div[contenteditable")]
        try:
            page.wait_for_selector(", ".join(div_selectors), state="visible", timeout=30000)
        except Exception:
            # Fall back to the full list (includes textarea) for 5 more seconds.
            try:
                page.wait_for_selector(", ".join(selectors), state="visible", timeout=5000)
            except Exception:
                raise RuntimeError("Could not find ChatGPT prompt input on project page.")

        for selector in selectors:
            locator = page.locator(selector).last
            if locator.count() > 0:
                try:
                    if locator.is_visible() and locator.is_enabled():
                        log_step(logger, "UI", "Composer found", selector=selector)
                        return locator
                except Exception:
                    continue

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
        if self._visible_stop_button(page):
            raise RuntimeError("Cannot send while ChatGPT is already generating.")
        try:
            page.wait_for_function(
                """() => {
                    const stop = document.querySelector(
                        '#composer-submit-button[data-testid="stop-button"], button[data-testid="stop-button"]'
                    );
                    if (stop && stop.offsetParent !== null) return false;
                    const send = document.querySelector(
                        '#composer-submit-button:not([data-testid="stop-button"]), button[data-testid="send-button"]'
                    );
                    return !!(send && !send.disabled && send.offsetParent !== null);
                }""",
                timeout=30000,
            )
        except Exception:
            self._check_error_banners(page)
            raise RuntimeError("Send button did not become ready.")
        log_step(logger, "UI_STATE", "READY_TO_SEND")

    def _wait_for_generation_to_start(self, page: Page, assistant_count_before: int) -> None:
        try:
            page.wait_for_function(
                """(countBefore) => {
                    const stop = document.querySelector(
                        '#composer-submit-button[data-testid="stop-button"], button[data-testid="stop-button"], button[aria-label*="Stop"]'
                    );
                    if (stop && stop.offsetParent !== null) return true;
                    const msgs = document.querySelectorAll('[data-message-author-role="assistant"]');
                    if (msgs.length > countBefore) return true;
                    if (/reading documents/i.test(document.body.innerText || '')) return true;
                    return false;
                }""",
                arg=assistant_count_before,
                timeout=120000,
            )
        except Exception:
            self._check_error_banners(page)
            raise RuntimeError("Prompt was submitted, but ChatGPT generation did not start.")
        log_step(logger, "UI_STATE", "GENERATION_STARTED")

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

    def _wait_for_new_response(self, page: Page, copy_count_before: int = 0) -> None:
        timeout_seconds = self.config.timeout_ms / 1000
        deadline = time.time() + timeout_seconds
        last_progress_log = 0.0
        last_auth_check = time.time()
        stop_was_visible = False
        copy_combined = ", ".join(self.COPY_SELECTORS)

        while time.time() < deadline:
            if time.time() - last_auth_check >= 30:
                if is_login_required(page):
                    raise RuntimeError(
                        "ChatGPT session expired during generation. Run: python3 run.py --login"
                    )
                last_auth_check = time.time()

            # Copy button is the most reliable "done" signal — ChatGPT only renders
            # it after generation is fully complete.  We compare against the baseline
            # count taken before the prompt was sent so that pre-existing copy buttons
            # in the project-page UI (sidebar, project info strip) don't fire this
            # signal on an empty page (which previously caused 0.04 s false completions).
            if page.locator(copy_combined).count() > copy_count_before:
                log_step(logger, "UI_STATE", "GENERATION_DONE (copy button signal)")
                return

            if self._visible_stop_button(page) or self._reading_documents_visible(page):
                stop_was_visible = True
                now = time.time()
                if now - last_progress_log >= 15:
                    log_debug_step(logger, "WAIT", "ChatGPT still generating or reading documents")
                    last_progress_log = now
                human_pause(400, 800)
                continue

            if stop_was_visible:
                # Stop button just cleared — give ChatGPT a moment to render copy button
                log_step(logger, "UI_STATE", "GENERATION_STOP_BUTTON_CLEARED")
                human_pause(700, 1200)
                stop_was_visible = False
                continue

            # Secondary signal: assistant element text stability (for UIs where the
            # copy button uses an unexpected aria-label).
            assistant = page.locator(self.ASSISTANT_SELECTOR).last
            if assistant.count() > 0:
                if self._assistant_text_stable(page):
                    text = assistant.inner_text().strip()
                    if len(text) >= self.config.min_output_chars:
                        log_step(
                            logger,
                            "WAIT",
                            "Response complete (text stability)",
                            chars=len(text),
                        )
                        log_step(logger, "UI_STATE", "GENERATION_DONE")
                        return

            human_pause(int(self.POLL_INTERVAL_SECONDS * 1000), int(self.POLL_INTERVAL_SECONDS * 1000) + 120)

        raise TimeoutError("Timed out waiting for ChatGPT response to finish.")

    def _assistant_text_stable(self, page: Page) -> bool:
        """True when the assistant's main content hasn't changed for STABLE_TEXT_SECONDS.

        Scopes to the markdown/prose content div inside the last assistant message
        so the "Thought for Xs >" counter in Extended thinking mode doesn't reset
        the stability clock every second.

        Uses a short timeout so the outer loop can quickly fall through to the copy-
        button signal rather than blocking here for the full run timeout.
        """
        stable_ms = int(self.STABLE_TEXT_SECONDS * 1000)
        # Allow just enough time to observe stability, then give up fast so the
        # outer polling loop can check the copy-button completion signal instead.
        check_timeout_ms = min(stable_ms * 6, 12000)
        selector = self.ASSISTANT_SELECTOR
        try:
            page.wait_for_function(
                f"""(sel, stableMs) => {{
                    const nodes = document.querySelectorAll(sel);
                    const el = nodes[nodes.length - 1];
                    if (!el) return false;
                    // Prefer the markdown/prose content sub-element so the
                    // "Thought for Xs >" ticking counter doesn't prevent stability.
                    const contentEl = el.querySelector(
                        '.markdown, .prose, [class*="markdown"], [class*="prose"]'
                    ) || el;
                    const text = contentEl.innerText.trim();
                    if (!text) return false;
                    const now = Date.now();
                    if (window.__cg_last !== text) {{
                        window.__cg_last = text;
                        window.__cg_since = now;
                    }}
                    return (now - (window.__cg_since || now)) >= stableMs;
                }}""",
                arg=[selector, stable_ms],
                timeout=check_timeout_ms,
            )
            return True
        except Exception:
            return False

    def _wait_for_copy_button(self, page: Page, copy_count_before: int = 0) -> None:
        combined = ", ".join(self.COPY_SELECTORS)
        # Wait until a *new* copy button appears (count exceeds baseline taken
        # before the prompt was sent) rather than any pre-existing UI button.
        deadline = time.time() + 60.0
        while time.time() < deadline:
            if page.locator(combined).count() > copy_count_before:
                log_step(logger, "UI_STATE", "COPY_READY")
                return
            human_pause(200, 400)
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

    def _pick_best_assistant_message(self, page: Page):
        """Return the longest assistant message — the resume, not a preamble or follow-up line."""
        messages = page.locator(self.ASSISTANT_SELECTOR)
        count = messages.count()
        if count == 0:
            raise RuntimeError("No assistant messages found.")
        if count == 1:
            return messages.first
        best_idx, best_len = 0, 0
        for i in range(count):
            try:
                length = len(messages.nth(i).inner_text().strip())
                if length > best_len:
                    best_len, best_idx = length, i
            except Exception:
                continue
        log_debug_step(logger, "CAPTURE", "Selected best assistant message", idx=best_idx, chars=best_len, total=count)
        return messages.nth(best_idx)

    def _get_turn_for(self, assistant):
        """Find the ancestor conversation-turn container for the given assistant locator."""
        for turn_selector in self.ASSISTANT_TURN_SELECTORS:
            turn = assistant.locator(turn_selector)
            if turn.count() > 0:
                return turn.first
        return assistant

    def _copy_button_for(self, page: Page, assistant, turn):
        """Find the Copy button scoped to a specific assistant message + turn container."""
        try:
            turn.scroll_into_view_if_needed()
            turn.hover()
            human_pause(250, 450)
        except Exception:
            try:
                assistant.hover()
                human_pause(250, 450)
            except Exception:
                pass
        for root in (turn, assistant):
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

    def _copy_button_for_latest_assistant(self, page: Page):
        """Used during the wait phase — .last is correct here (generation just finished)."""
        assistant, turn = self._latest_assistant_turn(page)
        if assistant is None:
            return None
        return self._copy_button_for(page, assistant, turn if turn is not None else assistant)

    def _extract_latest_assistant_message(self, page: Page, prompt_text: str) -> tuple[str, str]:
        if page.locator(self.ASSISTANT_SELECTOR).count() == 0:
            raise RuntimeError("Assistant message node not found.")

        # Pick the longest message — the resume, not any preamble/follow-up ChatGPT appends.
        best = self._pick_best_assistant_message(page)

        if self.config.capture_method == "copy_button":
            copied = self._extract_via_copy_button(page, best, prompt_text)
            if copied:
                log_step(logger, "CAPTURE", "Copied output from ChatGPT Copy button", chars=len(copied))
                return copied, "copy_button"

        log_warning_step(logger, "CAPTURE", "Copy button capture failed, falling back to DOM scrape")
        # Give ChatGPT a moment to finish streaming before we read the DOM —
        # DOM scrape on an in-progress stream yields truncated output.
        human_pause(1500, 2500)
        dom_text = self._extract_via_dom(best)
        if dom_text:
            self._verify_captured_output(dom_text, prompt_text)
            log_step(logger, "CAPTURE", "Captured output via DOM fallback", chars=len(dom_text))
            return dom_text, "dom_fallback"

        raise RuntimeError("Could not capture assistant output via Copy button or DOM.")

    def _extract_via_copy_button(self, page: Page, assistant, prompt_text: str) -> str:
        turn = self._get_turn_for(assistant)
        target = turn
        target.scroll_into_view_if_needed()
        human_pause(250, 500)
        target.hover()
        human_pause(350, 650)

        write_clipboard(page, self.CLIPBOARD_SENTINEL)
        human_pause(100, 200)
        log_debug_step(logger, "CAPTURE", "Clipboard cleared with sentinel")

        # ── Attempt 1: find copy button within the turn/assistant subtree ────
        button = self._copy_button_for(page, assistant, turn)
        if button is None:
            target.hover()
            human_pause(200, 350)
            button = self._copy_button_for(page, assistant, turn)

        copy_combined = ", ".join(self.COPY_SELECTORS)

        if button is not None:
            try:
                button.click()
            except Exception:
                button.click(force=True)
            human_pause(300, 600)
            copied = read_clipboard(page).strip()
            if copied == self.CLIPBOARD_SENTINEL:
                human_pause(200, 400)
                copied = read_clipboard(page).strip()
            if copied and copied != self.CLIPBOARD_SENTINEL:
                log_debug_step(logger, "CAPTURE", "Clipboard read after Copy click", chars=len(copied))
                self._verify_captured_output(copied, prompt_text)
                return copied
            log_warning_step(logger, "CAPTURE", "Clipboard unchanged after subtree Copy click")

        # ── Attempt 2: Page-wide Playwright click ────────────────────────────
        # On conversation pages (/c/UUID) the copy toolbar is rendered outside
        # the assistant subtree (different DOM structure vs project pages).
        # Re-hover the message to reveal the toolbar, then locate the button
        # page-wide and use a real Playwright click (trusted user gesture).
        log_warning_step(logger, "CAPTURE", "Trying page-wide Playwright click for copy button")
        try:
            target.hover()
            human_pause(400, 650)
            page_btn = page.locator(copy_combined).last
            if page_btn.count() > 0:
                write_clipboard(page, self.CLIPBOARD_SENTINEL)
                human_pause(100, 200)
                page_btn.hover()
                human_pause(200, 400)
                page_btn.click()
                human_pause(500, 900)
                copied = read_clipboard(page).strip()
                if copied == self.CLIPBOARD_SENTINEL:
                    human_pause(300, 500)
                    copied = read_clipboard(page).strip()
                if copied and copied != self.CLIPBOARD_SENTINEL:
                    log_step(logger, "CAPTURE", "Captured via page-wide Playwright click", chars=len(copied))
                    self._verify_captured_output(copied, prompt_text)
                    return copied
                log_warning_step(logger, "CAPTURE", "Page-wide Playwright click: clipboard unchanged")
            else:
                log_warning_step(logger, "CAPTURE", "No copy button found page-wide")
        except Exception as exc:
            log_warning_step(logger, "CAPTURE", "Page-wide Playwright click failed", error=str(exc))

        # ── Attempt 3: JS direct-click ───────────────────────────────────────
        # Synthetic click — Chrome may not honour clipboard.writeText() without
        # a trusted gesture, so this rarely succeeds.  Kept as last resort.
        log_warning_step(logger, "CAPTURE", "Trying JS direct-click as last resort")
        write_clipboard(page, self.CLIPBOARD_SENTINEL)
        human_pause(100, 200)
        try:
            clicked = page.evaluate(
                """(sel) => {
                    const btns = Array.from(document.querySelectorAll(sel));
                    if (btns.length === 0) return false;
                    btns[btns.length - 1].click();
                    return true;
                }""",
                copy_combined,
            )
            if clicked:
                human_pause(500, 800)
                copied = read_clipboard(page).strip()
                if copied == self.CLIPBOARD_SENTINEL:
                    human_pause(300, 500)
                    copied = read_clipboard(page).strip()
                if copied and copied != self.CLIPBOARD_SENTINEL:
                    log_step(logger, "CAPTURE", "Captured via JS copy-button click", chars=len(copied))
                    self._verify_captured_output(copied, prompt_text)
                    return copied
                log_warning_step(logger, "CAPTURE", "JS click fired but clipboard unchanged")
        except Exception as exc:
            log_warning_step(logger, "CAPTURE", "JS copy-button click failed", error=str(exc))

        return ""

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
        # Scroll through the full page to force ChatGPT's virtual-scroll
        # renderer to load all message content into the DOM.
        try:
            assistant.evaluate("""el => {
                el.scrollIntoView({behavior: 'instant', block: 'end'});
                window.scrollTo(0, document.body.scrollHeight);
            }""")
            human_pause(600, 1000)
            # Second pass — catch any newly rendered lazy content.
            assistant.evaluate("el => el.scrollIntoView({behavior:'instant',block:'end'})")
            human_pause(300, 500)
        except Exception:
            pass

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
