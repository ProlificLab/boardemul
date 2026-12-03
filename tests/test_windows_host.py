# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""ADR 0192: on Windows, QEMU runs unthrottled and ends with its run."""

from __future__ import annotations

import subprocess
import sys
import time

import pytest

from emu import windows_host

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")

_SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


def test_elsewhere_it_does_nothing() -> None:
    if sys.platform == "win32":
        pytest.skip("this host is Windows")
    proc = subprocess.Popen(_SLEEPER)
    try:
        windows_host.adopt(proc)
        assert windows_host.full_speed() is False
        assert proc.poll() is None
    finally:
        proc.kill()
        proc.wait()


@on_windows
def test_this_process_opts_out_of_throttling() -> None:
    assert windows_host.full_speed() is True


@on_windows
def test_an_adopted_child_ends_when_its_parent_is_terminated() -> None:
    """The parent dies the way a test fixture ends a run on Windows,
    TerminateProcess, with no cleanup of its own; the child goes with it."""
    parent = subprocess.Popen(
        [sys.executable, "-c",
         "import subprocess, sys, time\n"
         "from emu import windows_host\n"
         f"child = subprocess.Popen({_SLEEPER!r})\n"
         "windows_host.adopt(child)\n"
         "print(child.pid, flush=True)\n"
         "time.sleep(60)\n"],
        stdout=subprocess.PIPE, text=True)
    child_pid = int(parent.stdout.readline())
    parent.terminate()
    parent.wait(timeout=10)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _alive(child_pid):
        time.sleep(0.1)
    assert not _alive(child_pid)


def _alive(pid: int) -> bool:
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                         capture_output=True, text=True).stdout
    return str(pid) in out
