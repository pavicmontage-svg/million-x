"""Single-instance lock (spec section 4): a second bot process refuses to start."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Optional

try:
    import fcntl  # POSIX (Linux, Docker, Android)
except ImportError:  # pragma: no cover - Windows without Docker is not a supported runtime
    fcntl = None  # type: ignore[assignment]


class AlreadyRunning(RuntimeError):
    pass


class InstanceLock:
    """Exclusive, non-blocking flock on a file. The OS releases it if the process dies."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._fd: Optional[int] = None

    def acquire(self) -> "InstanceLock":
        if fcntl is None:
            raise RuntimeError("file locking needs a POSIX system (run the bot in Docker)")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            other = self.path.read_text(errors="replace").strip() or "?"
            raise AlreadyRunning(f"another mxbot instance holds {self.path} (pid {other})") from None
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        self._fd = fd
        return self

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None

    def __enter__(self) -> "InstanceLock":
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        self.release()
