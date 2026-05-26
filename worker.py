#!/usr/bin/env python3
"""Long-running local worker for queued resume-generation jobs."""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.db import RunStore
from src.integrations.consulting_app import post_json_callback
from src.logging_setup import get_logger, log_error_step, log_step, setup_logging
from src.prompt_builder import load_config

logger = get_logger("worker")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Chat-GEN queue worker loop.")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    parser.add_argument("--once", action="store_true", help="Process one loop and exit")
    parser.add_argument("--sleep-seconds", type=int, help="Override idle sleep interval")
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Override console log level",
    )
    return parser.parse_args()


def retry_due_callbacks(store: RunStore, config: dict, *, max_items: int = 5) -> int:
    integration_cfg = config.get("integrations", {}).get("consulting_app", {})
    timeout_seconds = int(integration_cfg.get("callback_timeout_seconds", 15))
    base_delay = int(integration_cfg.get("callback_retry_delay_seconds", 60))
    processed = 0

    while processed < max_items:
        delivery = store.get_next_callback_due()
        if delivery is None:
            break
        result = post_json_callback(
            callback_url=delivery["callback_url"],
            payload_json=delivery["payload_json"],
            timeout_seconds=timeout_seconds,
            run_id=delivery["run_uid"],
        )
        retry_delay = base_delay * max(1, int(delivery.get("attempts") or 0) + 1)
        store.update_callback_delivery(
            int(delivery["id"]),
            delivered=result.delivered,
            status_code=result.status_code,
            error_message=result.error,
            retry_delay_seconds=retry_delay,
        )
        processed += 1
    return processed


def run_next_queue_item(
    config_path: Path,
    log_level: str | None = None,
    timeout_seconds: int = 1800,
) -> int:
    command = [sys.executable, str(ROOT / "run.py"), "--config", str(config_path), "--queue-run-next"]
    if log_level:
        command.extend(["--log-level", log_level])
    try:
        completed = subprocess.run(command, cwd=ROOT, check=False, timeout=timeout_seconds)
        return int(completed.returncode)
    except subprocess.TimeoutExpired:
        log_error_step(logger, "WORKER", "Queue job subprocess timed out — browser likely hung", timeout_s=timeout_seconds)
        return 1


def main() -> int:
    args = parse_args()
    config_path = Path(args.config)
    if not config_path.is_absolute():
        config_path = ROOT / config_path
    config = load_config(config_path)
    setup_logging(ROOT, config, cli_level=args.log_level)

    store = RunStore(config["storage"]["db_path"])
    worker_cfg = config.get("worker", {})
    browser_cfg = config.get("browser", {})
    sleep_seconds = int(args.sleep_seconds or worker_cfg.get("sleep_seconds", 10))
    callback_batch_size = int(worker_cfg.get("callback_batch_size", 5))

    # Derive a safe subprocess wall-clock timeout from browser config.
    # (retries+1) attempts × (generation timeout + per-retry delay) + 5 min overhead.
    _timeout_ms = int(browser_cfg.get("timeout_ms", 300000))
    _max_retries = int(browser_cfg.get("max_retries", 2))
    _retry_delay = int(browser_cfg.get("retry_delay_seconds", 8))
    job_timeout_seconds = (_max_retries + 1) * (_timeout_ms // 1000 + _retry_delay * _max_retries) + 300

    log_step(logger, "WORKER", "Worker loop started", sleep_seconds=sleep_seconds, job_timeout_s=job_timeout_seconds)
    while True:
        retry_due_callbacks(store, config, max_items=callback_batch_size)
        queued = store.get_next_queued()
        if queued is not None:
            log_step(logger, "WORKER", "Processing queued resume job", queue_id=queued["id"], run_id=queued["run_uid"])
            exit_code = run_next_queue_item(config_path, args.log_level, timeout_seconds=job_timeout_seconds)
            if exit_code != 0:
                store.requeue_retryable_failed()
            retry_due_callbacks(store, config, max_items=callback_batch_size)
        elif args.once:
            return 0
        else:
            time.sleep(sleep_seconds)

        if args.once:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
