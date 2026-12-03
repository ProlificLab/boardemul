# ADR 0191 — A run starts natively on Windows

**Status:** Accepted — 2026-12-03 (proposed 2026-12-02). Follows ADR 0190;
amends ADR 0140. ADR 0192 adds what a Windows run needs to be fast.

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

1. **QEMU for Windows comes from the same script and sources**:
   `tools/build_qemu.sh`, run in an MSYS2 UCRT64 shell, installs BoardEmul's
   sources and carried patches as on Linux and writes
   `third_party/qemu/build-win/qemu-system-xtensa.exe`, with the DLLs it
   links against copied beside it so that it starts outside MSYS2. Three
   things differ from Espressif's CI build, each for a reason found while
   building:
   - UCRT64 rather than mingw64, which no longer packages libslirp;
   - `--disable-slirp`: MSYS2 has slirp only as a static library, and a
     static slirp drags a static glib in beside the DLL one, so the link
     fails on duplicate symbols. BoardEmul's network is its own (ADR 0064),
     not QEMU's user-mode one;
   - two more carried patches, both build-only: `windows-bundle-copies.patch`
     copies where Windows refuses a symbolic link without Developer Mode,
     and `slirp-disable-honoured.patch`, because the fork wraps slirp in a
     `declare_dependency` that is always found and so left `CONFIG_SLIRP`
     set after `--disable-slirp` (upstream QEMU has no such wrapper, and
     Espressif fixed it on esp-develop after our tag: drop it at the next
     bump).
2. **The C side compiles for both**: `esp_channel.h` keeps only its TCP
   branch on `_WIN32` (QEMU's wrappers do the rest); Windows has no
   `MSG_DONTWAIT` and no SIGPIPE, so `ESP_MSG_DONTWAIT` is 0 there and
   `esp_channel_never_wait()` sets the few channels that must never wait
   (GPIO reports, plain clock ticks, BLE air) non-blocking once, and
   `MSG_NOSIGNAL` is 0; the bus bridge's fault reporter, which needs glibc's
   `execinfo.h` and POSIX signals, is Linux only. On Linux the compiled code
   is unchanged.
3. **On the Python side a host runs natively when it has a QEMU for it**,
   not when it has `AF_UNIX`: `runs_natively()` asks for the binary,
   `find_qemu` knows `.exe`, and channels are TCP there (ADR 0190).
4. **Typing into a serial port has a second adapter**: it goes through a
   FIFO read as the file chardev's `input-path` (ADR 0156), and Windows has
   neither FIFOs nor, in QEMU, an `input-path` (`chardev/char-file.c`
   refuses it). There each port is a `socket` chardev on a loopback channel
   instead, with `logfile=` writing the same log; `SerialInput` picks the
   adapter and hands QEMU's arguments the chardev, so nothing else knows.
5. **The container stays** for hosts that want it, and is the fallback where
   no Windows QEMU is built.

## Consequences

**Good**

- A Windows user runs BoardEmul with no Docker and no WSL. Verified
  2026-12-03 on Windows 11: the T-Deck slow test (both vendor builds) and
  the serial probe's typing tests pass natively, channels on TCP.

**Costs, accepted**

- MSYS2 and its UCRT64 packages on the developer's machine to build QEMU
  (about 1 GB). A user of a release would get the built binary instead.
- A second QEMU build to keep working; the fast tier cannot cover it, so it
  is a slow-tier and CI matter.
