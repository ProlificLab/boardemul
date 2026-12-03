# ADR 0192 — On Windows, QEMU runs at full speed and dies with its run

**Status:** Accepted — 2026-12-03. Follows ADR 0191.

## Context

The first native Windows runs (ADR 0191) were slow and left QEMU behind.

**Slow.** The T-Deck's slow test ran to its 300 s timeout before the
battery read, which WSL reaches in about 200 s. QEMU used under half a core
where Linux uses one. Sampling its threads showed the vCPU thread `Ready`
in 210 of 253 samples and `Running` in 43: runnable, and not given a
processor. A run has no window, so Windows 11 treats QEMU as background
work and applies power throttling (EcoQoS), which on a hybrid processor
(here a Core Ultra 7 155U: 2 performance cores, 10 efficient ones) places it
on efficient cores at low clock. Measured on the same 120 s run of the
250620 build:

| QEMU process                         | guest clock ticks | frames |
|--------------------------------------|------------------:|-------:|
| as started                           |               844 |      6 |
| execution-speed throttling turned off |             1940 |     45 |
| the same, plus above-normal priority |              1932 |     46 |

Priority adds nothing; the throttling is the whole difference. WSL, for
comparison, drew 29 frames by 120 s.

**Left behind.** `Popen.terminate()` on Windows is `TerminateProcess`: the
run's Python process dies without unwinding, its `finally` never stops QEMU,
and QEMU runs on with nothing at the other end of its channels. The slow
test's fixture ends a run that way, and one orphan was found still running
an hour later. On Linux the SIGTERM handler (`_take_the_guest_with_us`)
covers this; Windows has no signal to catch.

## Decision

`emu/windows_host.py` does both, and is a no-op on every other host:

1. **Full speed.** The QEMU process, and the run's own process (its board
   models answer QEMU on every register access), opt out of execution-speed
   power throttling with `SetProcessInformation(ProcessPowerThrottling)`,
   the documented way for a process to say it is not background work.
   Priority is left alone: it measured as nothing, and a higher class would
   take time from the user's other work for no gain.
2. **Dies with its run.** QEMU is put in a job object created with
   `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, held only by the run's process.
   However that process ends, the system closes the handle and ends QEMU.

Both through `ctypes` on `kernel32`, so the standard library is still all
BoardEmul needs.

## Consequences

**Good**

- A native Windows run is faster than the same run in WSL on this machine.
- No orphaned QEMU on Windows, whoever ends the run and however.

**Costs, accepted**

- A laptop on battery runs QEMU on fast cores while a run is on; that is
  what starting an emulator asks for.
- Windows-only code that only a Windows host exercises: its test skips
  elsewhere.
