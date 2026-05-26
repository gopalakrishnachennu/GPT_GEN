"""Human-readable CLI progress reporting for ChatGPT automation runs."""

from __future__ import annotations

import logging
import sys
import time
from threading import Event, Thread

from rich.console import Console

_console = Console(highlight=False)

_CHECK = "[bold green]✓[/bold green]"
_ARROW = "[bold cyan]→[/bold cyan]"
_WARN  = "[bold yellow]⚠[/bold yellow]"
_FAIL  = "[bold red]✗[/bold red]"
_SPIN  = "⏳"


def _p(icon: str, message: str, detail: str = "") -> None:
    line = f"  {icon}  {message}"
    if detail:
        line += f"  [dim]{detail}[/dim]"
    _console.print(line)


class RunProgress:
    """Prints attractive phase-by-phase status to the terminal during a run."""

    def __init__(self, run_id: str, project_name: str, prompt_chars: int) -> None:
        self.run_id = run_id
        self.project_name = project_name
        self.prompt_chars = prompt_chars
        self._gen_start: float | None = None
        self._stop_event: Event | None = None
        self._timer_thread: Thread | None = None
        self._saved_console_levels: list[tuple[logging.Handler, int]] = []

    def start(self) -> None:
        """Print header and suppress verbose INFO console output."""
        self._quiet_console_logs()
        _console.print()
        _console.print(
            f"  [bold white]Chat-GEN[/bold white]  "
            f"[dim]run=[bold]{self.run_id[:8]}[/bold]  "
            f"project=[bold]{self.project_name}[/bold][/dim]"
        )
        _console.print("  " + "─" * 54, style="dim")

    def chatgpt_opening(self) -> None:
        _p(_ARROW, f"Opening ChatGPT  [dim]{self.project_name}[/dim]")

    def chatgpt_opened(self) -> None:
        _p(_CHECK, f"ChatGPT opened — [bold]{self.project_name}[/bold]")

    def pasting(self) -> None:
        _p(_ARROW, "Pasting prompt", f"{self.prompt_chars:,} chars")

    def pasted(self) -> None:
        _p(_CHECK, "Prompt pasted")

    def sending(self) -> None:
        _p(_ARROW, "Submitting prompt to ChatGPT")

    def generation_started(self) -> None:
        """Start the live elapsed timer that ticks while ChatGPT generates."""
        self._gen_start = time.time()
        self._stop_event = Event()
        stop = self._stop_event
        gen_start = self._gen_start

        def _tick() -> None:
            while not stop.wait(0.5):
                elapsed = int(time.time() - gen_start)
                mins, secs = divmod(elapsed, 60)
                sys.stdout.write(f"\r  {_SPIN}  Generating...  {mins}:{secs:02d}   ")
                sys.stdout.flush()

        self._timer_thread = Thread(target=_tick, daemon=True)
        self._timer_thread.start()

    def generation_done(self, chars: int = 0) -> None:
        """Stop the timer and print the response-received status line."""
        if self._stop_event:
            self._stop_event.set()
        if self._timer_thread:
            self._timer_thread.join(timeout=1.0)
        elapsed = time.time() - (self._gen_start or time.time())
        mins, secs = divmod(int(elapsed), 60)
        sys.stdout.write("\r" + " " * 60 + "\r")
        sys.stdout.flush()
        detail = f"{chars:,} chars  elapsed {mins}:{secs:02d}" if chars else f"elapsed {mins}:{secs:02d}"
        _p(_CHECK, "Response received", detail)

    def captured(self, method: str, chars: int) -> None:
        _p(_CHECK, "Output captured", f"via {method}  {chars:,} chars")

    def attempt_failed(self, attempt: int, max_attempts: int, error: str, retry_delay: int = 0) -> None:
        """Stop any running timer and print a retry warning."""
        timer_was_running = bool(self._stop_event and not self._stop_event.is_set())
        if self._stop_event and not self._stop_event.is_set():
            self._stop_event.set()
        if self._timer_thread:
            self._timer_thread.join(timeout=1.0)
            self._timer_thread = None
        if timer_was_running:
            sys.stdout.write("\r" + " " * 60 + "\r")
            sys.stdout.flush()
        short_err = error[:80] + ("…" if len(error) > 80 else "")
        detail = f"retrying in {retry_delay}s" if retry_delay else "retrying"
        _p(_WARN, f"Attempt {attempt}/{max_attempts} failed — {detail}", short_err)

    def run_failed(self, error: str) -> None:
        short_err = error[:120] + ("…" if len(error) > 120 else "")
        _p(_FAIL, "Run failed", short_err)

    def finish(self, status: str, elapsed: float, chars: int = 0) -> None:
        _console.print("  " + "─" * 54, style="dim")
        mins, secs = divmod(int(elapsed), 60)
        timer = f"{mins}:{secs:02d}"
        if status == "success":
            detail = f"{chars:,} chars  elapsed {timer}" if chars else f"elapsed {timer}"
            _p(_CHECK, "[bold green]Done — generation complete[/bold green]", detail)
        else:
            _p(_FAIL, f"[bold red]{status.title()}[/bold red]", f"elapsed {timer}")
        _console.print()
        self._restore_console_logs()

    def _quiet_console_logs(self) -> None:
        """Raise chatgen console handlers to WARNING so progress lines dominate."""
        chatgen = logging.getLogger("chatgen")
        for handler in chatgen.handlers:
            stream = getattr(handler, "stream", None)
            if isinstance(handler, logging.StreamHandler) and stream in (sys.stdout, sys.stderr):
                self._saved_console_levels.append((handler, handler.level))
                handler.setLevel(logging.WARNING)

    def _restore_console_logs(self) -> None:
        for handler, level in self._saved_console_levels:
            handler.setLevel(level)
        self._saved_console_levels.clear()
