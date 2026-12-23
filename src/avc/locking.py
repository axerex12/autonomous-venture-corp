"""Cross-process and in-process sprint execution locking and lock inspection."""

from __future__ import annotations

import json
import os
import sys
import threading
from pathlib import Path
from typing import Dict, Optional

from pydantic import BaseModel

from datetime import datetime, timezone

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class SprintLockAcquisitionError(RuntimeError):
    """Raised when a sprint lock cannot be acquired because another sprint is active."""


class SprintLockStatus(BaseModel):
    locked: bool
    lock_path: str
    pid: Optional[int] = None
    acquired_at: Optional[str] = None
    stale: bool = False


class SprintProcessLock:
    """Prevents overlapping sprint executions against the same state directory."""

    _registry_guard = threading.Lock()
    _thread_locks: Dict[str, threading.Lock] = {}

    def __init__(self, state_dir: Path, *, lock_filename: str = ".sprint.lock") -> None:
        self.state_dir = Path(state_dir)
        self.lock_path = self.state_dir / lock_filename
        self._key = str(self.lock_path.resolve())
        self._fd: Optional[int] = None
        self._thread_lock_held = False

    @classmethod
    def _get_thread_lock(cls, key: str) -> threading.Lock:
        with cls._registry_guard:
            lock = cls._thread_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                cls._thread_locks[key] = lock
            return lock

    def _try_os_lock(self, fd: int) -> bool:
        try:
            if sys.platform == "win32":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    def _os_unlock(self, fd: int) -> None:
        try:
            if sys.platform == "win32":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass

    def acquire(self, *, blocking: bool = False) -> bool:
        """Acquire the sprint lock. Returns False immediately when busy unless blocking=True."""
        if self._fd is not None:
            return True
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tlock = self._get_thread_lock(self._key)
        if not tlock.acquire(blocking=blocking):
            return False
        self._thread_lock_held = True

        fd: Optional[int] = None
        try:
            fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
            if sys.platform == "win32":
                # Ensure at least 1 byte exists for msvcrt.locking at offset 0.
                os.lseek(fd, 0, os.SEEK_END)
                if os.lseek(fd, 0, os.SEEK_CUR) == 0:
                    os.write(fd, b" ")
                os.lseek(fd, 0, os.SEEK_SET)

            if not self._try_os_lock(fd):
                os.close(fd)
                self._thread_lock_held = False
                tlock.release()
                return False

            meta = json.dumps({"pid": os.getpid(), "acquired_at": datetime.now(timezone.utc).isoformat()}) + "\n"
            # Write metadata after byte 0 or overwrite safely without releasing lock.
            if sys.platform == "win32":
                os.lseek(fd, 1, os.SEEK_SET)
                os.write(fd, meta.encode("utf-8"))
                os.ftruncate(fd, 1 + len(meta.encode("utf-8")))
            else:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, meta.encode("utf-8"))
            self._fd = fd
            return True
        except Exception:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if self._thread_lock_held:
                self._thread_lock_held = False
                tlock.release()
            raise

    def release(self) -> None:
        fd = self._fd
        self._fd = None
        if fd is not None:
            self._os_unlock(fd)
            try:
                os.close(fd)
            except OSError:
                pass
        if self._thread_lock_held:
            self._thread_lock_held = False
            self._get_thread_lock(self._key).release()

    def __enter__(self) -> "SprintProcessLock":
        if not self.acquire(blocking=False):
            raise SprintLockAcquisitionError(f"Another sprint already holds lock {self.lock_path}")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()

    @classmethod
    def inspect(
        cls,
        state_dir: Path,
        *,
        lock_filename: str = ".sprint.lock",
        stale_after_seconds: int = 7200,
    ) -> SprintLockStatus:
        """Non-destructively inspect whether the sprint lock is currently held."""
        lock_path = Path(state_dir) / lock_filename
        if not lock_path.exists():
            return SprintLockStatus(locked=False, lock_path=str(lock_path))

        pid: Optional[int] = None
        acquired_at: Optional[str] = None
        try:
            fd_read = os.open(str(lock_path), os.O_RDONLY)
            try:
                if sys.platform == "win32":
                    os.lseek(fd_read, 1, os.SEEK_SET)
                raw = os.read(fd_read, 4096).decode("utf-8", errors="ignore").strip()
            finally:
                os.close(fd_read)
            if raw:
                idx = raw.find("{")
                if idx >= 0:
                    data = json.loads(raw[idx:])
                    pid = data.get("pid") if isinstance(data.get("pid"), int) else None
                    acquired_at = data.get("acquired_at") if isinstance(data.get("acquired_at"), str) else None
        except Exception:
            pass

        probe = cls(Path(state_dir), lock_filename=lock_filename)
        if probe.acquire(blocking=False):
            probe.release()
            return SprintLockStatus(locked=False, lock_path=str(lock_path), pid=pid, acquired_at=acquired_at, stale=False)

        stale = False
        if acquired_at:
            try:
                ts = datetime.fromisoformat(acquired_at)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                stale = (datetime.now(timezone.utc) - ts).total_seconds() > stale_after_seconds
            except ValueError:
                stale = False
        return SprintLockStatus(locked=True, lock_path=str(lock_path), pid=pid, acquired_at=acquired_at, stale=stale)
