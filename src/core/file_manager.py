"""Run artifact file management."""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RunPaths:
    run_id: str
    run_dir: Path
    input_json: Path
    prompt_txt: Path
    raw_output_txt: Path
    final_output_txt: Path
    result_json: Path
    validation_report_json: Path
    metadata_json: Path
    screenshots_dir: Path

    def as_artifacts(self) -> dict[str, str]:
        return {
            "input_json": str(self.input_json),
            "prompt_txt": str(self.prompt_txt),
            "raw_output_txt": str(self.raw_output_txt),
            "final_output_txt": str(self.final_output_txt),
            "result_json": str(self.result_json),
            "validation_report_json": str(self.validation_report_json),
            "metadata_json": str(self.metadata_json),
            "screenshots_dir": str(self.screenshots_dir),
        }


class RunFileManager:
    def __init__(self, root_dir: str | Path, runs_dir: str | Path = "runs") -> None:
        self.root_dir = Path(root_dir)
        self.runs_root = Path(runs_dir)
        if not self.runs_root.is_absolute():
            self.runs_root = self.root_dir / self.runs_root
        self.runs_root.mkdir(parents=True, exist_ok=True)

    def create_run_paths(self, run_id: str) -> RunPaths:
        safe_run_id = run_id.replace("/", "_").replace(" ", "_")
        run_dir = self.runs_root / f"run_{safe_run_id}"
        run_dir.mkdir(parents=True, exist_ok=False)
        screenshots = run_dir / "screenshots"
        screenshots.mkdir(parents=True, exist_ok=True)
        return RunPaths(
            run_id=safe_run_id,
            run_dir=run_dir,
            input_json=run_dir / "input.json",
            prompt_txt=run_dir / "prompt.txt",
            raw_output_txt=run_dir / "raw_output.txt",
            final_output_txt=run_dir / "final_output.txt",
            result_json=run_dir / "result.json",
            validation_report_json=run_dir / "validation_report.json",
            metadata_json=run_dir / "metadata.json",
            screenshots_dir=screenshots,
        )

    @staticmethod
    def write_text(path: str | Path, content: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(content, encoding="utf-8")

    @staticmethod
    def write_json(path: str | Path, payload: dict[str, Any]) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def copy_file(source: str | Path, destination: str | Path) -> None:
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
