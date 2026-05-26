"""Resolve ChatGPT Project routing for each worker request."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlparse
from typing import Any

from src.contracts.input_contract import ResumeGenerationInput
from src.core.status_manager import FailureType


class ProjectResolutionError(ValueError):
    """Raised when a request asks for an unknown or incomplete project."""

    def __init__(self, message: str, failure_type: str = FailureType.UNKNOWN_ERROR.value) -> None:
        super().__init__(message)
        self.failure_type = failure_type


@dataclass(frozen=True)
class ResolvedProject:
    project_id: str
    project_name: str
    project_url: str
    prompt_version: str
    output_format_profile: str
    project_type: str
    description: str | None = None
    enabled: bool = True
    allowed_market_roles: list[str] | None = None
    resolved_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "project_name": self.project_name,
            "project_url": self.project_url,
            "prompt_version": self.prompt_version,
            "output_format_profile": self.output_format_profile,
            "project_type": self.project_type,
            "description": self.description,
            "enabled": self.enabled,
            "allowed_market_roles": self.allowed_market_roles or [],
            "resolved_at": self.resolved_at,
        }


def resolve_project_by_id(
    config: dict[str, Any],
    *,
    project_id: str | None = None,
    project_url: str | None = None,
    project_name: str | None = None,
    prompt_version: str = "resume_prompt_v2",
    output_format_profile: str | None = None,
    market_role: str | None = None,
    strict_market_role: bool = True,
) -> ResolvedProject:
    """Resolve a ChatGPT Project from config and optional request-level overrides."""
    projects = config.get("projects") or {}
    chatgpt_cfg = config.get("chatgpt", {})
    requested_id = project_id

    if projects:
        resolved_id = requested_id or chatgpt_cfg.get("default_project")
        if not resolved_id and len(projects) == 1:
            resolved_id = next(iter(projects))
        if not resolved_id:
            raise ProjectResolutionError(
                "No project_id was provided and chatgpt.default_project is not configured.",
                FailureType.PROJECT_CONFIG_MISSING.value,
            )
        if resolved_id not in projects:
            raise ProjectResolutionError(
                f"Unknown ChatGPT project_id: {resolved_id}",
                FailureType.INVALID_PROJECT_ID.value,
            )

        project_cfg = projects[resolved_id] or {}
        if project_cfg.get("enabled") is False:
            raise ProjectResolutionError(
                f"ChatGPT project '{resolved_id}' is disabled.",
                FailureType.DISABLED_PROJECT.value,
            )
        resolved_url = project_cfg.get("project_url")
        resolved_name = project_cfg.get("project_name")
        if not resolved_url or not resolved_name:
            raise ProjectResolutionError(
                f"ChatGPT project '{resolved_id}' must define project_url and project_name.",
                FailureType.PROJECT_CONFIG_MISSING.value,
            )
        _validate_project_url(resolved_url)
        resolved_prompt_version = project_cfg.get("prompt_version") or prompt_version
        if not resolved_prompt_version:
            raise ProjectResolutionError(
                f"ChatGPT project '{resolved_id}' must define prompt_version.",
                FailureType.PROJECT_PROMPT_VERSION_MISSING.value,
            )
        resolved_profile = project_cfg.get("output_format_profile")
        if not resolved_profile:
            raise ProjectResolutionError(
                f"ChatGPT project '{resolved_id}' must define output_format_profile.",
                FailureType.PROJECT_OUTPUT_PROFILE_MISSING.value,
            )
        project_type = project_cfg.get("project_type")
        if not project_type:
            raise ProjectResolutionError(
                f"ChatGPT project '{resolved_id}' must define project_type.",
                FailureType.PROJECT_CONFIG_MISSING.value,
            )
        allowed_roles = project_cfg.get("allowed_market_roles") or []
        normalized_allowed_roles = {_normalize_role(role) for role in allowed_roles}
        if allowed_roles and market_role and _normalize_role(market_role) not in normalized_allowed_roles:
            message = f"market_role '{market_role}' is not allowed for project_id '{resolved_id}'."
            if strict_market_role:
                raise ProjectResolutionError(message, FailureType.MARKET_ROLE_NOT_ALLOWED.value)

        return ResolvedProject(
            project_id=resolved_id,
            project_name=resolved_name,
            project_url=resolved_url,
            prompt_version=resolved_prompt_version,
            output_format_profile=resolved_profile,
            project_type=project_type,
            description=project_cfg.get("description"),
            enabled=project_cfg.get("enabled", True),
            allowed_market_roles=list(allowed_roles),
            resolved_at=_utc_now_iso(),
        )

    resolved_url = project_url or chatgpt_cfg.get("project_url")
    resolved_name = project_name or chatgpt_cfg.get("project_name")
    if not resolved_url or not resolved_name:
        raise ProjectResolutionError(
            "ChatGPT project_url and project_name are required.",
            FailureType.PROJECT_CONFIG_MISSING.value,
        )
    _validate_project_url(resolved_url)

    return ResolvedProject(
        project_id=requested_id or chatgpt_cfg.get("default_project") or "default",
        project_name=resolved_name,
        project_url=resolved_url,
        prompt_version=prompt_version,
        output_format_profile=output_format_profile or "default_terminal",
        project_type="resume",
        resolved_at=_utc_now_iso(),
    )


def resolve_project(config: dict[str, Any], package: ResumeGenerationInput) -> ResolvedProject:
    """Resolve the ChatGPT Project for a request, preserving legacy config fallback."""

    return resolve_project_by_id(
        config,
        project_id=package.project_id or package.metadata.get("project_id"),
        project_url=package.project_url,
        project_name=package.project_name if package.project_url else None,
        prompt_version=package.prompt_version,
        output_format_profile=package.output_format_profile or package.metadata.get("output_format_profile"),
        market_role=package.market_role,
        strict_market_role=package.generation_mode != "local_files",
    )


def resolve_default_project(config: dict[str, Any]) -> ResolvedProject:
    """Resolve the default ChatGPT Project used by login and local file mode."""

    return resolve_project_by_id(config)


def has_resolved_project(package: ResumeGenerationInput) -> bool:
    return bool(package.project_id and package.resolved_project_name and package.resolved_project_url)


def apply_resolved_project(package: ResumeGenerationInput, project: ResolvedProject) -> ResumeGenerationInput:
    """Persist resolved project details into the request package."""

    package.project_id = project.project_id
    package.project_name = project.project_name
    package.project_url = project.project_url
    package.resolved_project_name = project.project_name
    package.resolved_project_url = project.project_url
    package.prompt_version = project.prompt_version
    package.output_format_profile = project.output_format_profile
    package.project_type = project.project_type
    package.project_config_snapshot = project.to_dict()
    package.metadata["project"] = project.to_dict()
    if project.output_format_profile:
        package.metadata["output_format_profile"] = project.output_format_profile
    return package


def _validate_project_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != "chatgpt.com":
        raise ProjectResolutionError(
            f"Invalid ChatGPT project_url: {url}",
            FailureType.INVALID_PROJECT_URL.value,
        )
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 3 or parts[0] != "g" or parts[-1] != "project":
        raise ProjectResolutionError(
            f"Invalid ChatGPT project_url: {url}",
            FailureType.INVALID_PROJECT_URL.value,
        )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_role(value: str) -> str:
    return " ".join(value.strip().lower().split())
