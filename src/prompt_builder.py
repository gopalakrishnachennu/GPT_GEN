"""Build prompt text from config and input files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from src.logging_setup import get_logger, log_step

logger = get_logger("prompt")

PLACEHOLDER_MARKERS = (
    "paste your base resume here",
    "paste the job description here",
    "paste your expected output format",
)


def load_config(config_path: str | Path = "config.yaml") -> dict[str, Any]:
    path = Path(config_path)
    with path.open("r", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)

    root = path.parent.resolve()
    for section in config.get("prompt", {}).get("sections", []):
        file_path = Path(section["file"])
        if not file_path.is_absolute():
            section["file"] = str(root / file_path)

    browser_cfg = config.get("browser", {})
    profile_dir = browser_cfg.get("profile_dir")
    if profile_dir and not Path(profile_dir).is_absolute():
        browser_cfg["profile_dir"] = str(root / profile_dir)

    storage_cfg = config.get("storage", {})
    db_path = storage_cfg.get("db_path")
    if db_path and not Path(db_path).is_absolute():
        storage_cfg["db_path"] = str(root / db_path)

    logging_cfg = config.get("logging", {})
    log_dir = logging_cfg.get("dir")
    if log_dir and not Path(log_dir).is_absolute():
        logging_cfg["dir"] = str(root / log_dir)

    return config


def read_text_file(path: str | Path) -> str:
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Missing input file: {file_path}")
    text = file_path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Input file is empty: {file_path}")
    return text


def validate_inputs(config: dict[str, Any]) -> None:
    log_step(logger, "INPUT", "Validating input files")
    for section in config["prompt"]["sections"]:
        content = read_text_file(section["file"]).lower()
        for marker in PLACEHOLDER_MARKERS:
            if marker in content:
                raise ValueError(
                    f"Replace placeholder content in {section['file']} before running."
                )
        log_step(logger, "INPUT", "Input file OK", label=section["label"], file=section["file"])
    log_step(logger, "INPUT", "All input files validated")


def build_prompt(config: dict[str, Any]) -> tuple[str, str, str, str]:
    prompt_cfg = config["prompt"]
    separator = prompt_cfg.get("separator", "\n\n---\n\n")
    sections = prompt_cfg["sections"]

    jd_text = ""
    resume_text = ""
    output_format_text = ""
    blocks: list[str] = []

    for section in sections:
        label = section["label"]
        content = read_text_file(section["file"])
        blocks.append(f"## {label}\n\n{content}")

        upper = label.upper()
        if "JOB DESCRIPTION" in upper or upper == "JD":
            jd_text = content
        elif "BASE RESUME" in upper or "RESUME" in upper:
            resume_text = content
        elif "OUTPUT FORMAT" in upper or "OUTPUT" in upper:
            output_format_text = content

    prompt_text = separator.join(blocks)
    log_step(
        logger,
        "INPUT",
        "Prompt built",
        jd_chars=len(jd_text),
        resume_chars=len(resume_text),
        format_chars=len(output_format_text),
        combined_chars=len(prompt_text),
    )
    return prompt_text, jd_text, resume_text, output_format_text
