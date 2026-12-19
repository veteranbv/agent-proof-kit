"""Exclusive file lock using atomic file creation."""

from __future__ import annotations

import errno
import os
from pathlib import Path
from typing import Callable, Optional, Union


class AtomicFileLock:
    """Coordinate exclusive access across workers with a lock file.

    The fixed implementation uses ``os.O_CREAT | os.O_EXCL`` so the existence
    check and creation happen atomically in the kernel. An optional
    ``on_before_create`` hook runs at the acquisition boundary so concurrency
    tests can synchronize workers deterministically without sleeping.
    """

    def __init__(
        self,
        path: Union[Path, str],
        *,
        on_before_create: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.path = Path(path)
        self._on_before_create = on_before_create

    def acquire(self, worker_id: str) -> bool:
        """Attempt to acquire the lock for ``worker_id``.

        Returns ``True`` when this caller created the lock file and owns the
        critical section, or ``False`` when another worker already holds it.
        """
        if self._on_before_create is not None:
            self._on_before_create(worker_id)
        try:
            fd = os.open(
                self.path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
        except FileExistsError:
            return False
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                return False
            raise
        try:
            os.write(fd, f"{worker_id}\n".encode("utf-8"))
        finally:
            os.close(fd)
        return True

    def release(self, worker_id: str) -> None:
        """Release the lock file when it is owned by ``worker_id``."""
        try:
            owner = self.path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return
        if owner != worker_id:
            return
        try:
            self.path.unlink()
        except FileNotFoundError:
            return
