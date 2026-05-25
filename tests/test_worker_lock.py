from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.core.worker_lock import WorkerLock, WorkerLockError


class WorkerLockTests(unittest.TestCase):
    def test_lock_blocks_second_worker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = WorkerLock(root, "run-1")
            first.acquire()
            try:
                with self.assertRaises(WorkerLockError):
                    WorkerLock(root, "run-2").acquire()
            finally:
                first.release()

    def test_stale_lock_is_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock_path = root / ".runtime" / "chatgen.lock"
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text(
                json.dumps(
                    {
                        "run_id": "old",
                        "pid": 99999999,
                        "created_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            lock = WorkerLock(root, "new", stale_after_seconds=10)
            lock.acquire()
            try:
                payload = json.loads(lock_path.read_text(encoding="utf-8"))
                self.assertEqual(payload["run_id"], "new")
            finally:
                lock.release()


if __name__ == "__main__":
    unittest.main()
