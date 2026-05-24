"""Build prompt text from config and input files."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

PLACEHOLDER_MARKERS = (
    "paste your base resume here",
    "paste the job description here",
    "paste your expected output format",
)


def load_config(config_path: str | Path = "config.yaml") -> dict[str, Any]:
    path = Path(config_path)
    with path.open("r", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def read_text_file(path: str | Path) -> str:
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Missing input file: {file_path}")
    text = file_path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Input file is empty: {file_path}")
    return text


def validate_inputs(config: dict[str, Any]) -> None:
    for section in config["prompt"]["sections"]:
        content = read_text_file(section["file"]).lower()
        for marker in PLACEHOLDER_MARKERS:
            if marker in content:
                raise ValueError(
                    f"Replace placeholder content in {section['file']} before running."
                )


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
    return prompt_text, jd_text, resume_text, output_format_text
