"""Deterministic tests for AtomicFileLock mutual exclusion."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from lock import AtomicFileLock


class AtomicFileLockTest(unittest.TestCase):
    """Verify single-worker lifecycle and synchronized two-worker contention."""

    def test_sequential_acquire_busy_and_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / "work.lock"
            lock = AtomicFileLock(lock_path)

            self.assertTrue(lock.acquire("w1"))
            self.assertFalse(lock.acquire("w2"))

            # A non-owner release must leave the lock intact.
            lock.release("w2")
            self.assertFalse(lock.acquire("w2"))

            lock.release("w1")
            self.assertTrue(lock.acquire("w2"))
            lock.release("w2")
            self.assertFalse(lock_path.exists())

    def test_concurrent_acquire_enforces_mutual_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path = Path(tmpdir) / "work.lock"
            barrier = threading.Barrier(2, timeout=5.0)
            winners: list[str] = []
            errors: list[BaseException] = []
            winners_mu = threading.Lock()

            def sync_before_create(_worker_id: str) -> None:
                barrier.wait()

            lock = AtomicFileLock(lock_path, on_before_create=sync_before_create)

            def run_worker(worker_id: str) -> None:
                try:
                    if lock.acquire(worker_id):
                        with winners_mu:
                            winners.append(worker_id)
                except BaseException as exc:  # pragma: no cover - test diagnostic
                    with winners_mu:
                        errors.append(exc)

            threads = [
                threading.Thread(target=run_worker, args=("w1",)),
                threading.Thread(target=run_worker, args=("w2",)),
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10.0)
                self.assertFalse(thread.is_alive(), "worker thread timed out")

            self.assertEqual(errors, [])
            # MutualExclusion: at most one worker may enter the critical section
            # while no worker has released the lock.
            self.assertEqual(
                len(winners),
                1,
                f"expected exactly one lock winner, got {winners!r}",
            )
            lock.release(winners[0])
            self.assertFalse(lock_path.exists())


if __name__ == "__main__":
    unittest.main()
