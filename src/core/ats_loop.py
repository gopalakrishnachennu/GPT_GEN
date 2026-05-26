"""ATS evaluation loop — generate resume, score it, re-generate until score >= target."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

from rich.console import Console

from playwright.sync_api import sync_playwright

from src.browser import launch_context
from src.chatgpt_runner import ChatGPTConfig, ChatGPTRunner
from src.db import RunRecord, RunStore
from src.logging_setup import get_logger
from src.progress import RunProgress

_console = Console(highlight=False)
logger = get_logger("ats_loop")

_CHECK = "[bold green]✓[/bold green]"
_ARROW = "[bold cyan]→[/bold cyan]"
_WARN  = "[bold yellow]⚠[/bold yellow]"
_FAIL  = "[bold red]✗[/bold red]"
_ROUND = "[bold white]◎[/bold white]"


def _p(icon: str, message: str, detail: str = "") -> None:
    line = f"  {icon}  {message}"
    if detail:
        line += f"  [dim]{detail}[/dim]"
    _console.print(line)


# ---------------------------------------------------------------------------
# Prompt builders
# ---------------------------------------------------------------------------

def build_ats_prompt(jd: str, resume: str) -> str:
    """Build the runtime prompt sent to ATS_Evaluator each round."""
    return (
        "## JOB DESCRIPTION\n"
        f"{jd.strip()}\n\n"
        "## CANDIDATE RESUME\n"
        f"{resume.strip()}"
    )


def inject_ats_feedback(
    original_prompt: str,
    ats_report: dict[str, Any],
    score: int,
    round_num: int,
    target: int,
) -> str:
    """Append ATS gap report to the generation prompt for the next round."""
    missing = ats_report.get("missing", [])
    weak = ats_report.get("weak", [])
    suggestions = ats_report.get("suggestions", [])

    lines = [
        "",
        f"## ATS IMPROVEMENT FEEDBACK — Round {round_num} scored {score}/100 (target: {target}+)",
        "",
    ]
    if missing:
        lines.append(f"MISSING — add ALL of these to the resume: {', '.join(missing)}")
    if weak:
        lines.append(f"WEAK — strengthen these sections: {', '.join(weak)}")
    if suggestions:
        lines.append("SPECIFIC REWRITES REQUIRED:")
        for s in suggestions:
            lines.append(f"  - {s}")
    lines += [
        "",
        f"Regenerate the resume applying every fix above. Target ATS score: {target}+.",
    ]
    return original_prompt + "\n" + "\n".join(lines)


# ---------------------------------------------------------------------------
# ATS JSON parser
# ---------------------------------------------------------------------------

def parse_ats_response(raw: str) -> dict[str, Any]:
    """Extract the JSON payload from ChatGPT's ATS_Evaluator response."""
    # Strip markdown code fences if present
    text = re.sub(r"```(?:json)?\s*", "", raw).strip()
    text = re.sub(r"```\s*$", "", text).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Fallback: regex extraction of individual fields
    result: dict[str, Any] = {}

    m = re.search(r'"ats_score"\s*:\s*(\d+)', raw)
    result["ats_score"] = int(m.group(1)) if m else 0

    m = re.search(r'"verdict"\s*:\s*"([^"]+)"', raw)
    result["verdict"] = m.group(1) if m else ("PASS" if result["ats_score"] >= 95 else "FAIL")

    for field in ("matched", "missing", "weak", "suggestions"):
        m = re.search(rf'"{field}"\s*:\s*\[([^\]]*)\]', raw, re.S)
        if m:
            result[field] = [s.strip('" ') for s in re.findall(r'"([^"]+)"', m.group(1))]
        else:
            result[field] = []

    return result


# ---------------------------------------------------------------------------
# ChatGPTConfig builders
# ---------------------------------------------------------------------------

def _resume_cfg(config: dict[str, Any], input_package: Any) -> ChatGPTConfig:
    b = config["browser"]
    return ChatGPTConfig(
        project_url=input_package.resolved_project_url or input_package.project_url,
        project_name=input_package.resolved_project_name or input_package.project_name,
        headed=b.get("headed", True),
        slow_mo_ms=b.get("slow_mo_ms", 40),
        profile_dir=str(Path(b["profile_dir"]).resolve()),
        timeout_ms=b.get("timeout_ms", 300000),
        max_retries=b.get("max_retries", 2),
        retry_delay_seconds=b.get("retry_delay_seconds", 8),
        browser_channel=b.get("channel", "chrome"),
        screenshot_on_error=b.get("screenshot_on_error", True),
        capture_method=b.get("capture_method", "copy_button"),
        min_output_chars=b.get("min_output_chars", 200),
        paste_min_ratio=b.get("paste_min_ratio", 0.92),
        login_wait_seconds=b.get("login_wait_seconds", 300),
    )


def _ats_cfg(config: dict[str, Any]) -> ChatGPTConfig:
    b = config["browser"]
    p = config["projects"]["ats_evaluator"]
    return ChatGPTConfig(
        project_url=p["project_url"],
        project_name=p["project_name"],
        headed=b.get("headed", True),
        slow_mo_ms=b.get("slow_mo_ms", 40),
        profile_dir=str(Path(b["profile_dir"]).resolve()),
        timeout_ms=b.get("timeout_ms", 300000),
        max_retries=1,
        retry_delay_seconds=b.get("retry_delay_seconds", 8),
        browser_channel=b.get("channel", "chrome"),
        screenshot_on_error=b.get("screenshot_on_error", True),
        capture_method=b.get("capture_method", "copy_button"),
        min_output_chars=30,   # ATS JSON is short
        paste_min_ratio=0.80,
        login_wait_seconds=b.get("login_wait_seconds", 300),
    )


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def run_ats_loop(
    *,
    config: dict[str, Any],
    store: RunStore,
    input_package: Any,
    prompt_text: str,
    project_root: Path,
    logging_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Generate resume → evaluate ATS → re-generate with feedback → repeat.

    Returns:
        {
            "passed": bool,
            "ats_score": int,
            "ats_report": dict,
            "resume": str,
            "rounds": int,
            "output_path": str | None,
        }
    """
    loop_cfg = config.get("ats_loop", {})
    max_rounds = int(loop_cfg.get("max_rounds", 3))
    target = int(loop_cfg.get("target_score", 95))
    output_dir = Path(loop_cfg.get("output_dir", "output/ats_results"))
    output_dir.mkdir(parents=True, exist_ok=True)

    jd = input_package.job_description
    log_cfg = logging_config or {}

    resume_runner_cfg = _resume_cfg(config, input_package)
    ats_runner_cfg = _ats_cfg(config)

    best: dict[str, Any] = {
        "passed": False,
        "ats_score": 0,
        "ats_report": {},
        "resume": "",
        "rounds": 0,
        "output_path": None,
    }

    _console.print()
    _console.print(
        f"  [bold white]ATS Loop[/bold white]  "
        f"[dim]target=[bold]{target}[/bold]  "
        f"max_rounds=[bold]{max_rounds}[/bold][/dim]"
    )
    _console.print("  " + "─" * 54, style="dim")

    current_prompt = prompt_text

    # ── Build browser config for shared context ──────────────────────────────
    b = config["browser"]
    _browser_cfg = {
        "headed": b.get("headed", True),
        "slow_mo_ms": b.get("slow_mo_ms", 40),
        "profile_dir": str(Path(b["profile_dir"]).resolve()),
        "channel": b.get("channel", "chrome"),
        "locale": b.get("locale", "en-US"),
        "timezone": b.get("timezone", "America/Chicago"),
    }

    # One browser, multiple tabs — no close/reopen between rounds.
    _pw = sync_playwright().start()
    _ctx = launch_context(_pw, _browser_cfg)
    _p(_ARROW, "Browser launched — will reuse tabs across all rounds")

    try:
        for round_num in range(1, max_rounds + 1):
            _p(_ROUND, f"Round {round_num}/{max_rounds} — generating resume")

            # ── Step 1: Generate resume ──────────────────────────────────────
            run_uid = f"{input_package.run_id}-r{round_num}"
            progress = RunProgress(
                run_id=run_uid,
                project_name=resume_runner_cfg.project_name,
                prompt_chars=len(current_prompt),
            )
            runner = ChatGPTRunner(
                resume_runner_cfg,
                store,
                project_root=project_root,
                logging_config=log_cfg,
                progress=progress,
                external_context=_ctx,
            )
            record = RunRecord(
                run_uid=run_uid,
                project_id=input_package.project_id,
                project_url=resume_runner_cfg.project_url,
                project_name=resume_runner_cfg.project_name,
                project_type="resume",
                consultant_id=input_package.consultant_id,
                consultant_name=getattr(input_package, "consultant_name", None),
                market_role=getattr(input_package, "market_role", None),
                job_id=input_package.job_id,
                jd_text=jd,
                base_resume_text=input_package.base_resume,
                output_format_text=input_package.output_format,
                prompt_text=current_prompt,
                status="PROMPT_READY",
                generation_reason=f"ats_loop_round_{round_num}",
            )
            resume_result = runner.run(record)
            resume_text = (resume_result.output_text or "").strip()

            if not resume_text:
                _p(_FAIL, f"Round {round_num}: resume generation failed — skipping ATS")
                continue

            best["resume"] = resume_text
            best["rounds"] = round_num

            # ── Step 2: ATS evaluation ───────────────────────────────────────
            _p(_ROUND, f"Round {round_num}/{max_rounds} — evaluating ATS score")

            ats_prompt = build_ats_prompt(jd, resume_text)
            ats_uid = f"{input_package.run_id}-r{round_num}-ats"
            ats_progress = RunProgress(
                run_id=ats_uid,
                project_name=ats_runner_cfg.project_name,
                prompt_chars=len(ats_prompt),
            )
            ats_runner = ChatGPTRunner(
                ats_runner_cfg,
                store,
                project_root=project_root,
                logging_config=log_cfg,
                progress=ats_progress,
                external_context=_ctx,
            )
            ats_record = RunRecord(
                run_uid=ats_uid,
                project_id="ats_evaluator",
                project_url=ats_runner_cfg.project_url,
                project_name=ats_runner_cfg.project_name,
                project_type="ats_evaluation",
                consultant_id=input_package.consultant_id,
                job_id=input_package.job_id,
                jd_text=jd,
                base_resume_text="",
                output_format_text="",
                prompt_text=ats_prompt,
                status="PROMPT_READY",
                generation_reason=f"ats_eval_round_{round_num}",
            )
            ats_result = ats_runner.run(ats_record)
            ats_raw = (ats_result.output_text or "").strip()

            if not ats_raw:
                _p(_WARN, f"Round {round_num}: ATS evaluation returned empty response")
                continue

            ats_report = parse_ats_response(ats_raw)
            score = ats_report.get("ats_score", 0)

            best["ats_score"] = score
            best["ats_report"] = ats_report

            # ── Step 3: Decision ─────────────────────────────────────────────
            if score >= target:
                _p(_CHECK, f"ATS Score: [bold green]{score}/100[/bold green] — PASS", f"target {target} reached in round {round_num}")
                best["passed"] = True
                break
            else:
                missing = ats_report.get("missing", [])
                missing_str = ", ".join(missing[:6]) + ("…" if len(missing) > 6 else "")
                _p(_WARN, f"ATS Score: [bold yellow]{score}/100[/bold yellow] — FAIL", f"missing: {missing_str}")

                if round_num < max_rounds:
                    _p(_ARROW, f"Building improved prompt for round {round_num + 1}")
                    current_prompt = inject_ats_feedback(prompt_text, ats_report, score, round_num, target)

    finally:
        # Close the shared browser context now that all rounds are done.
        try:
            _ctx.close()
        except Exception:
            pass
        try:
            _pw.stop()
        except Exception:
            pass

    # ── Save final output ────────────────────────────────────────────────
    if best["resume"]:
        out_file = output_dir / f"ats_result_{input_package.run_id}.json"
        out_file.write_text(
            json.dumps(
                {
                    "run_id": input_package.run_id,
                    "passed": best["passed"],
                    "ats_score": best["ats_score"],
                    "rounds": best["rounds"],
                    "resume": best["resume"],
                    "ats_report": best["ats_report"],
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        best["output_path"] = str(out_file)

    _console.print("  " + "─" * 54, style="dim")
    if best["passed"]:
        _p(_CHECK, f"[bold green]ATS loop complete[/bold green]", f"score {best['ats_score']}/100 in {best['rounds']} round(s)")
    else:
        _p(_WARN, f"Best score: [bold]{best['ats_score']}/100[/bold] after {best['rounds']} round(s)")
    if best.get("output_path"):
        _p(_CHECK, "Saved", best["output_path"])
    _console.print()

    return best
