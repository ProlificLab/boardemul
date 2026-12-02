# ADR 0191 — A run starts natively on Windows

**Status:** Proposed — 2026-12-02. Follows ADR 0190; amends ADR 0140.

## Context

On Windows a run goes into the build container (ADR 0140), because the
board models talked to QEMU over Unix sockets and QEMU was built as a Linux
program. ADR 0190 put every channel behind one module on each side, with a
loopback TCP adapter, and full boots, the Max's WiFi join and the OTG cable
pass with every channel on TCP. What is left between a Windows user and a
run without Docker is a QEMU built for Windows, and the few places on the
Python side that assume a POSIX host.

Espressif builds its own QEMU for Windows in its CI: natively, under MSYS2's
mingw64 environment, linked statically, with `--enable-gcrypt --enable-slirp`
(`.github/workflows/scripts/configure-win.sh` in its tree). QEMU itself wraps
`socket`, `connect`, `send`, `recv` and `close` for Windows
(`include/sysemu/os-win32.h`), so a device that uses them compiles there.

## Decision

1. **QEMU for Windows is built as Espressif builds it**: MSYS2 mingw64,
   static, with BoardEmul's sources and carried patches installed the same
   way as on Linux. `tools/build_qemu_windows.sh` runs in an MSYS2 shell and
   writes `third_party/qemu/build-win/qemu-system-xtensa.exe`.
2. **The C side compiles for both**: `esp_channel.h` keeps only its TCP
   branch on `_WIN32` (QEMU's wrappers do the rest); `MSG_NOSIGNAL` and
   `MSG_DONTWAIT` give way to what Windows has (no SIGPIPE there; a socket
   set non-blocking); the bus bridge's fault reporter, which needs glibc's
   `execinfo.h`, is POSIX only.
3. **On the Python side a host runs natively when it has a QEMU for it**,
   not when it has `AF_UNIX`: `runs_natively()` asks for the binary,
   `find_qemu` knows `.exe`, and channels are TCP there (ADR 0190).
4. **What Windows has no equivalent for is said, not faked**: typing into a
   serial port goes through a FIFO (ADR 0156), and Windows has none; until it
   has its own path, the page says so for a native Windows run.
5. **The container stays** for hosts that want it, and is the fallback where
   no Windows QEMU is built.

## Consequences

**Good**

- A Windows user runs BoardEmul with no Docker and no WSL.

**Costs, accepted**

- MSYS2 and its mingw64 packages on the developer's machine to build QEMU
  (about 1 GB). A user of a release would get the built binary instead.
- A second QEMU build to keep working; the fast tier cannot cover it, so it
  is a slow-tier and CI matter.
