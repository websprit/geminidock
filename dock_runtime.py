"""Runtime choices shared by the CLI and its stdio MCP parent."""

from __future__ import annotations

import os
import sys
import time
import uuid
from pathlib import Path


def use_agy() -> bool:
    backend = os.environ.get("GEMINIDOCK_BACKEND", "").strip().lower()
    if backend not in ("", "macos", "agy"):
        raise SystemExit("GEMINIDOCK_BACKEND must be agy or macos")
    # Wheels contain only the portable backend. A Mac source install also
    # includes gemini-app-run and the Swift helper.
    native = sys.platform == "darwin" and Path(__file__).with_name("gemini-app-run").is_file()
    if backend == "macos" and not native:
        raise SystemExit("The Gemini.app backend requires macOS. Use GEMINIDOCK_BACKEND=agy.")
    return backend == "agy" or not native


def state_dir() -> Path:
    override = os.environ.get("GEMINI_APP_RUN_STATE_DIR")
    if override:
        return Path(override).expanduser().resolve()
    if not use_agy():
        return Path("/tmp/gemini-app-run-state")
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    else:
        root = os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state"
    return Path(root) / "geminidock" / "agy"


def new_task_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:12]


def configure_stdio() -> None:
    # Pipes on Windows otherwise use the user's ANSI code page.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # os.kill(pid, 0) on Windows terminates the target. Wait on a read-only
        # handle with a zero timeout instead, including when the PID is a child.
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED
        try:
            return kernel.WaitForSingleObject(handle, 0) == 258  # WAIT_TIMEOUT
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
