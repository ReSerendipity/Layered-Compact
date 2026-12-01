"""Small cross-process lock used around real engine subprocesses."""
from __future__ import annotations

import importlib
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from app.errors import EngineRunFailed


def _default_lock_path() -> Path:
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        state_home = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    else:
        xdg_state_home = os.environ.get("XDG_STATE_HOME")
        state_home = Path(xdg_state_home) if xdg_state_home else Path.home() / ".local" / "state"
    return (state_home / "layered-compact" / "engine.lock").expanduser().resolve()


def _lock_file(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        if handle.read(1) == b"":
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl = importlib.import_module("fcntl")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl = importlib.import_module("fcntl")
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def engine_lock(
    path: str | Path | None = None,
    *,
    reporter=None,
    timeout: float | None = None,
    retry_interval: float = 0.1,
) -> Iterator[Path]:
    """Acquire a non-blocking OS lock, polling with cancellation checks."""
    configured_path = path if path is not None else os.environ.get("LAYERED_ENGINE_LOCK")
    lock_path = Path(configured_path).expanduser().resolve() if configured_path else _default_lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = None if timeout is None else time.monotonic() + timeout
    handle = lock_path.open("a+b")
    acquired = False
    try:
        while True:
            if reporter is not None:
                reporter.check()
            try:
                _lock_file(handle)
                acquired = True
                break
            except OSError:
                if deadline is not None and time.monotonic() >= deadline:
                    raise EngineRunFailed(
                        "等待其它 See-Through 引擎释放跨进程锁超时",
                        details={"lock": str(lock_path), "hint": "确认没有其它拆层任务正在运行后重试"},
                    )
                time.sleep(retry_interval)
        if reporter is not None:
            reporter.check()
        yield lock_path
    finally:
        if acquired:
            try:
                _unlock_file(handle)
            except OSError:
                pass
        handle.close()


__all__ = ["engine_lock"]
