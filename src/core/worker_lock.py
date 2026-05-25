"""Single-worker lock for browser profile and clipboard safety."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any


class WorkerLockError(RuntimeError):
    pass


@dataclass
class WorkerLock:
    root_dir: Path
    run_id: str
    lock_path: Path | None = None
    stale_after_seconds: int = 3600

    def __post_init__(self) -> None:
        if self.lock_path is None:
            self.lock_path = self.root_dir / ".runtime" / "chatgen.lock"

    def acquire(self) -> None:
        assert self.lock_path is not None
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "run_id": self.run_id,
            "pid": os.getpid(),
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            if self.is_stale():
                self.force_release()
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(payload, handle, indent=2)
                return
            details = self._read_existing()
            raise WorkerLockError(
                f"Another Chat-GEN worker appears to be running. Lock: {self.lock_path}. Details: {details}"
            ) from exc

        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)

    def release(self) -> None:
        assert self.lock_path is not None
        try:
            self.lock_path.unlink()
        except FileNotFoundError:
            pass

    def force_release(self) -> None:
        self.release()

    def is_stale(self) -> bool:
        details = self._read_existing()
        if not isinstance(details, dict):
            return True

        pid = details.get("pid")
        if isinstance(pid, int) and _pid_is_running(pid):
            return False

        created_at = details.get("created_at")
        if isinstance(created_at, str):
            try:
                created = datetime.fromisoformat(created_at)
                age = (datetime.now(timezone.utc) - created).total_seconds()
                return age >= self.stale_after_seconds
            except ValueError:
                return True
        return True

    def _read_existing(self) -> dict[str, Any] | str:
        assert self.lock_path is not None
        try:
            return json.loads(self.lock_path.read_text(encoding="utf-8"))
        except Exception:
            return "unreadable lock file"

    def __enter__(self) -> "WorkerLock":
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.release()


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
