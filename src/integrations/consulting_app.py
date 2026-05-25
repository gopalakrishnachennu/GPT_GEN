"""Outbound integration helpers for a future consulting application."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from src.contracts.output_contract import ResumeGenerationOutput
from src.logging_setup import get_logger, log_step

logger = get_logger("consulting_app")


@dataclass(frozen=True)
class CallbackResult:
    attempted: bool
    delivered: bool
    status_code: int | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "delivered": self.delivered,
            "status_code": self.status_code,
            "error": self.error,
        }


def callback_url_from_payload(input_metadata: dict[str, Any], config: dict[str, Any]) -> str | None:
    """Resolve callback URL from per-run metadata first, then config."""

    metadata_url = input_metadata.get("callback_url")
    if isinstance(metadata_url, str) and metadata_url.strip():
        return metadata_url.strip()

    integration_cfg = config.get("integrations", {}).get("consulting_app", {})
    config_url = integration_cfg.get("callback_url")
    if isinstance(config_url, str) and config_url.strip():
        return config_url.strip()
    return None


def post_result_callback(
    *,
    callback_url: str | None,
    output: ResumeGenerationOutput,
    timeout_seconds: int = 15,
) -> CallbackResult:
    """Post the worker result package to the consulting app when configured."""

    return post_json_callback(
        callback_url=callback_url,
        payload_json=output.to_json(),
        timeout_seconds=timeout_seconds,
        run_id=output.run_id,
    )


def post_json_callback(
    *,
    callback_url: str | None,
    payload_json: str,
    timeout_seconds: int = 15,
    run_id: str | None = None,
) -> CallbackResult:
    """Post a serialized result payload to the consulting app."""

    if not callback_url:
        return CallbackResult(attempted=False, delivered=False)

    body = payload_json.encode("utf-8")
    request = urllib.request.Request(
        callback_url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            status_code = response.getcode()
        delivered = 200 <= status_code < 300
        log_step(
            logger,
            "CALLBACK",
            "Consulting app callback completed",
            run_id=run_id,
            status_code=status_code,
            delivered=delivered,
        )
        return CallbackResult(attempted=True, delivered=delivered, status_code=status_code)
    except urllib.error.HTTPError as exc:
        error = f"HTTP {exc.code}: {exc.reason}"
    except urllib.error.URLError as exc:
        error = str(exc.reason)
    except TimeoutError as exc:
        error = str(exc)
    except Exception as exc:  # pragma: no cover - defensive network boundary.
        error = str(exc)

    log_step(
        logger,
        "CALLBACK",
        "Consulting app callback failed",
        run_id=run_id,
        error=error,
    )
    return CallbackResult(attempted=True, delivered=False, error=error)


def load_result_payload(path: str) -> ResumeGenerationOutput:
    """Load a saved result.json file for callback replay or API responses."""

    with open(path, "r", encoding="utf-8") as handle:
        payload = json.load(handle)
    return ResumeGenerationOutput(
        run_id=payload["run_id"],
        consultant_id=payload["consultant_id"],
        job_id=payload["job_id"],
        status=payload["status"],
        project_id=payload.get("project_id"),
        project_name=payload.get("project_name"),
        project_url=payload.get("project_url"),
        prompt_version=payload.get("prompt_version"),
        output_format_profile=payload.get("output_format_profile"),
        project_type=payload.get("project_type"),
        project=payload.get("project", {}),
        resume_text=payload.get("resume_text"),
        raw_output=payload.get("raw_output"),
        metrics=payload.get("metrics", {}),
        artifacts=payload.get("artifacts", {}),
        error=payload.get("error"),
    )
