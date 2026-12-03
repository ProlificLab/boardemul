# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""What a Windows host needs from a run's processes (ADR 0192).

Windows treats a process with no window as background work and throttles
it onto slow cores, and ending a process there runs none of its cleanup.
`full_speed()` opts a process out of the first; `adopt()` does that for QEMU
and also ties it to this process, so that QEMU ends when the run does,
however the run ends. On any other host both do nothing.
"""

from __future__ import annotations

import subprocess
import sys

_job = None


def _kernel32():
    import ctypes
    return ctypes.WinDLL("kernel32", use_last_error=True)


def _unthrottle(k32, handle) -> bool:
    import ctypes
    from ctypes import wintypes

    class PowerThrottlingState(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG),
                    ("ControlMask", wintypes.ULONG),
                    ("StateMask", wintypes.ULONG)]

    process_power_throttling = 4            # PROCESS_INFORMATION_CLASS
    execution_speed = 0x1                   # PROCESS_POWER_THROTTLING_EXECUTION_SPEED
    # Control set, state clear: "never throttle my execution speed".
    state = PowerThrottlingState(1, execution_speed, 0)
    k32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                          ctypes.c_void_p, wintypes.DWORD]
    return bool(k32.SetProcessInformation(handle, process_power_throttling,
                                          ctypes.byref(state),
                                          ctypes.sizeof(state)))


def full_speed() -> bool:
    """Opt this process out of power throttling. True if Windows agreed;
    False on any other host, where there is nothing to opt out of."""
    if sys.platform != "win32":
        return False
    from ctypes import wintypes
    k32 = _kernel32()
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    return _unthrottle(k32, k32.GetCurrentProcess())


def _kill_on_close_job(k32):
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimits),
                    ("IoInfo", IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    extended_limit_information = 9          # JOBOBJECTINFOCLASS
    kill_on_job_close = 0x2000              # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = kill_on_job_close
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                            ctypes.c_void_p, wintypes.DWORD]
    if not k32.SetInformationJobObject(job, extended_limit_information,
                                       ctypes.byref(limits),
                                       ctypes.sizeof(limits)):
        raise ctypes.WinError(ctypes.get_last_error())
    # Never closed on purpose: this process holding it is what keeps the
    # children alive, and the system closing it at exit is what ends them.
    return job


def adopt(proc: subprocess.Popen) -> None:
    """Run `proc` at full speed and end it when this process ends."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes
    global _job
    k32 = _kernel32()
    handle = wintypes.HANDLE(proc._handle)
    _unthrottle(k32, handle)
    if _job is None:
        _job = _kill_on_close_job(k32)
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    if not k32.AssignProcessToJobObject(_job, handle):
        raise ctypes.WinError(ctypes.get_last_error())
