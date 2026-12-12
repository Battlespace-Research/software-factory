"""Windows lifetime management for factory commands, including batch-file shims."""
from __future__ import annotations

import ctypes
import subprocess
import sys
from ctypes import wintypes

_kernel = ctypes.WinDLL("kernel32", use_last_error=True)
_create = _kernel.CreateJobObjectW
_create.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
_create.restype = wintypes.HANDLE
_assign = _kernel.AssignProcessToJobObject
_assign.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
_assign.restype = wintypes.BOOL
_terminate = _kernel.TerminateJobObject
_terminate.argtypes = (wintypes.HANDLE, wintypes.UINT)
_terminate.restype = wintypes.BOOL
_close = _kernel.CloseHandle
_close.argtypes = (wintypes.HANDLE,)
_close.restype = wintypes.BOOL

# Don't let a fast batch shim spawn a worker before its parent joins the job.
# Read a single byte without buffering any of the command's actual stdin.
_LAUNCH = """
import os, subprocess, sys
if os.read(0, 1) != b'+':
    sys.exit(1)
sys.exit(subprocess.call(sys.argv[1:], stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr))
"""


def launcher(argv: list[str]) -> list[str]:
    return [sys.executable, "-I", "-S", "-c", _LAUNCH, *argv]


class CommandJob:
    """One job per command. Only the command's own descendants belong to it."""

    def __init__(self, proc: subprocess.Popen):
        self.handle = _create(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        if not _assign(self.handle, proc._handle):
            error = ctypes.WinError(ctypes.get_last_error())
            try:
                self.close()
            except OSError as cleanup:
                raise error from cleanup
            raise error

    def stop(self):
        if not _terminate(self.handle, 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if not _close(self.handle):
            raise ctypes.WinError(ctypes.get_last_error())
