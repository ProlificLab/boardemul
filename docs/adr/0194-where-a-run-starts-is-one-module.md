# ADR 0194 — Where a run starts is one module

**Status:** Accepted — 2026-12-05. Amends ADRs 0140, 0145, 0158, 0159;
architecture review track 4 (2026-12-02).

## Context

A run starts either on this host or in the build container (ADR 0140).
That choice is made in `emu/device.py` (`runs_natively`) and then applied
again, in pieces, by every module that starts something or talks about it:

- `RunHandle.command` and `RunHandle.stop` branch on it;
- `central_command` repeats the container's Docker arguments for the
  Bluetooth central (ADR 0188);
- `web.py` calls `ensure_air_network` itself before the central, and spells
  out "in the container IMAGE" for the logs zip;
- `doctor.py` and the launcher ask it again, and the launcher passes its
  choice of image down by setting `BOARDEMUL_IMAGE` in its own environment;
- inside the container, `run.py` learns it is boxed only through two
  variables the container command sets: `BOARDEMUL_BIND_ALL` (listen on
  every address, so a published port reaches it) and `BOARDEMUL_AIR_HOST`
  (the address other boards reach it at), which it then rewrites for the
  parts it builds.

Since ADRs 0190 to 0192 a Windows host runs natively too. What is different
there, loopback TCP channels, the power-throttling opt-out and the
kill-on-close job, already lives in the channel module and `windows_host`;
nothing about where the run starts differs from Linux.

## Decision

1. **`emu/placement.py` owns where a run starts.** `placement.here()`
   returns this host's placement: `Native` or `Container`, chosen as
   `runs_natively` chose (`BOARDEMUL_RUN_IN` still forces it). Two
   adapters, not three: a native Windows run is a native run.

2. **A placement answers four things.** `run_command(root, outdir,
   settings)` is the command that starts a device as a run; the container
   one makes the air network itself when the run is on an air.
   `central_command(root, air, ops)` is the Bluetooth central beside such a
   run. `stop(proc, root, outdir)` stops it the way it was started:
   SIGINT, CTRL_BREAK, or `docker stop`. `where` says where runs start, in
   words, for the page, the doctor and the logs zip. `RunHandle`, `web.py`,
   `doctor.py` and the launcher ask the placement and nothing else.

3. **The run is told, not left to find out.** `run.py` takes
   `--listen-on ADDRESS` (where a serial port on TCP and forwarded WiFi
   ports listen, loopback by default) and `--air-host ADDRESS|auto` (where
   other boards reach this one); the container placement passes both, and
   the Bluetooth central takes `--air-host` the same way.
   `BOARDEMUL_BIND_ALL` and `BOARDEMUL_AIR_HOST` are gone: nothing outside
   BoardEmul set them.

4. **The container placement carries its image.** The build image by
   default; the launcher asks for the runtime image with
   `placement.prefer_image()`, once, in its own process.
   `BOARDEMUL_IMAGE` stays as the user's override, and wins.

## Consequences

**Good**

- Where a run starts is decided once, and a new way of starting one is one
  more class beside two others.
- The page, the window and the library stop a run, and start its central,
  without knowing whether Docker is involved.
- A boxed run's behaviour is in its command line, where its manifest and a
  reader can see it, not in its environment.

**Costs, accepted**

- `prefer_image` is process-wide state: the launcher and the page it starts
  share one process, so that is where the choice has to live.

## Alternatives rejected

**A third, Windows adapter.** It would hold nothing: the channel module
and `windows_host` already carry every Windows difference.

**Keep the variables, gathered in the placement.** They would still be
read deep inside `run.py` and `air.py`, away from the command that set
them, and a native user could still trip over them.
