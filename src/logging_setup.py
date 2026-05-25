"""Structured logging for ChatGPT automation runs."""

from __future__ import annotations

import logging
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterator

run_id_var: ContextVar[str] = ContextVar("run_id", default="-")
attempt_var: ContextVar[str] = ContextVar("attempt", default="-")

LOG_FORMAT = (
    "%(asctime)s | %(levelname)-8s | run=%(run_id)s | attempt=%(attempt)s | "
    "%(name)s | %(message)s"
)
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_run_file_handler: logging.Handler | None = None
_configured = False


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.run_id = run_id_var.get()
        record.attempt = attempt_var.get()
        return True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"chatgen.{name}")


def setup_logging(
    root_dir: Path,
    config: dict[str, Any] | None = None,
    cli_level: str | None = None,
) -> logging.Logger:
    global _configured

    cfg = (config or {}).get("logging", {})
    console_level = cli_level or cfg.get("level", "INFO")
    file_level = cfg.get("file_level", "DEBUG")
    log_dir = root_dir / cfg.get("dir", "output/logs")
    enable_console = cfg.get("console", True)
    enable_file = cfg.get("file", True)

    log_dir.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("chatgen")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.handlers.clear()

    context_filter = ContextFilter()
    formatter = logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT)

    if enable_console:
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(console_level.upper())
        console.setFormatter(formatter)
        console.addFilter(context_filter)
        logger.addHandler(console)

    if enable_file:
        main_log = log_dir / "chatgen.log"
        file_handler = RotatingFileHandler(
            main_log,
            maxBytes=cfg.get("max_bytes", 5 * 1024 * 1024),
            backupCount=cfg.get("backup_count", 5),
            encoding="utf-8",
        )
        file_handler.setLevel(file_level.upper())
        file_handler.setFormatter(formatter)
        file_handler.addFilter(context_filter)
        logger.addHandler(file_handler)

    _configured = True
    logger.debug(
        "Logging initialized | console_level=%s file_level=%s log_dir=%s",
        console_level,
        file_level,
        log_dir,
    )
    return logger


def set_run_context(run_id: int | str | None, attempt: int | str | None = None) -> None:
    run_id_var.set(str(run_id) if run_id is not None else "-")
    attempt_var.set(str(attempt) if attempt is not None else "-")


def attach_run_log_handler(root_dir: Path, run_id: int, config: dict[str, Any] | None = None) -> Path:
    global _run_file_handler

    cfg = (config or {}).get("logging", {})
    if not cfg.get("per_run_file", True):
        return root_dir / "output/logs" / "chatgen.log"

    log_dir = root_dir / cfg.get("dir", "output/logs")
    log_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    run_log_path = log_dir / f"run_{run_id}_{stamp}.log"

    logger = logging.getLogger("chatgen")
    _run_file_handler = logging.FileHandler(run_log_path, encoding="utf-8")
    _run_file_handler.setLevel(cfg.get("file_level", "DEBUG").upper())
    _run_file_handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt=DATE_FORMAT))
    _run_file_handler.addFilter(ContextFilter())
    logger.addHandler(_run_file_handler)

    get_logger("run").info("Per-run log file attached | path=%s", run_log_path)
    return run_log_path


def detach_run_log_handler() -> None:
    global _run_file_handler

    if _run_file_handler is None:
        return

    logger = logging.getLogger("chatgen")
    logger.removeHandler(_run_file_handler)
    _run_file_handler.close()
    _run_file_handler = None


def log_step(logger: logging.Logger, phase: str, message: str, **fields: Any) -> None:
    suffix = " | ".join(f"{key}={value}" for key, value in fields.items())
    if suffix:
        logger.info("[%s] %s | %s", phase, message, suffix)
    else:
        logger.info("[%s] %s", phase, message)


def log_debug_step(logger: logging.Logger, phase: str, message: str, **fields: Any) -> None:
    suffix = " | ".join(f"{key}={value}" for key, value in fields.items())
    if suffix:
        logger.debug("[%s] %s | %s", phase, message, suffix)
    else:
        logger.debug("[%s] %s", phase, message)


def log_warning_step(logger: logging.Logger, phase: str, message: str, **fields: Any) -> None:
    suffix = " | ".join(f"{key}={value}" for key, value in fields.items())
    if suffix:
        logger.warning("[%s] %s | %s", phase, message, suffix)
    else:
        logger.warning("[%s] %s", phase, message)


def log_error_step(logger: logging.Logger, phase: str, message: str, **fields: Any) -> None:
    suffix = " | ".join(f"{key}={value}" for key, value in fields.items())
    if suffix:
        logger.error("[%s] %s | %s", phase, message, suffix)
    else:
        logger.error("[%s] %s", phase, message)


@contextmanager
def step_timer(logger: logging.Logger, phase: str, action: str, **fields: Any) -> Iterator[None]:
    start = time.perf_counter()
    log_step(logger, phase, f"START {action}", **fields)
    try:
        yield
        elapsed = round(time.perf_counter() - start, 2)
        log_step(logger, phase, f"DONE {action}", elapsed_s=elapsed, **fields)
    except Exception as exc:
        elapsed = round(time.perf_counter() - start, 2)
        log_error_step(
            logger,
            phase,
            f"FAIL {action}",
            elapsed_s=elapsed,
            error=str(exc),
            **fields,
        )
        raise
