"""Background job records and process bookkeeping for the literature service. This
module owns the `LiteratureJob` record, the `UnknownJobError` raised for missing
jobs, the handles of processes launched by this interpreter, the cross-platform
process liveness check, and reading the tail of a job log.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class LiteratureJob:
    job_id: str
    stage: str
    status: str
    command: list[str]
    created_at: float
    updated_at: float
    pid: int | None = None
    return_code: int | None = None
    log_path: str | None = None
    request: dict[str, Any] = field(default_factory=dict)
    # None means a system job (e.g. hypothesis-support retrieval shared across users).
    owner_id: str | None = None


class UnknownJobError(FileNotFoundError, LookupError):
    """Raised when a job id has no job record."""


# Popen handles for jobs this process launched, so they can be reaped (no zombies).
_LIVE_PROCESSES: dict[int, subprocess.Popen] = {}


def _pid_exists(pid: int) -> bool:
    process = _LIVE_PROCESSES.get(pid)
    if process is not None:
        if process.poll() is None:
            return True
        _LIVE_PROCESSES.pop(pid, None)
        return False
    if os.name != "nt":
        try:
            # Reap an exited child we no longer hold a handle for (e.g. after reload).
            reaped, _ = os.waitpid(pid, os.WNOHANG)
            if reaped == pid:
                return False
        except ChildProcessError:
            pass  # not our child: fall through to a liveness probe
        except OSError:
            return False
    if os.name == "nt":
        return _windows_pid_alive(pid)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _windows_pid_alive(pid: int) -> bool:
    # os.kill(pid, 0) on Windows calls TerminateProcess, so it must never be used as a probe.
    import ctypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _log_tail(log_path: str | None, lines: int = 30) -> str:
    if not log_path or not Path(log_path).exists():
        return ""
    return "\n".join(Path(log_path).read_text(encoding="utf-8", errors="ignore").splitlines()[-lines:])
