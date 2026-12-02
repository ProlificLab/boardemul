# ADR 0190 — One channel module on each side of the seam, with a TCP adapter

**Status:** Accepted — 2026-12-02. Amends ADR 0011 decision 5 and ADR 0140.

## Context

QEMU and the board models meet over ten channels (ADRs 0005, 0011 and
those after): the bus bridge and its interrupt line, the GPIO block's input
and report sockets, two I2C buses, SPI2, the guest clock, the WiFi frame
channel, two UARTs, the USB OTG cable. An architecture review (2026-12-02)
counted how each is opened:

- On the Python side, ten classes each repeat unlink, `socket(AF_UNIX)`,
  bind, listen and an accept thread, with five copies of "receive exactly
  n bytes" and three buffered stream parsers.
- On the C side, six files hand-roll an `AF_UNIX` connect (seven copies)
  and four carry their own send-all and receive-all loops.

Two costs follow. A fix to how a channel connects or reads has to be made
ten times, and the transport has no fast test of its own. And every one of
them is a Unix socket: Python on Windows has no `socket.AF_UNIX`, so a run
cannot start on Windows at all (`runs_natively()`, ADR 0140) and goes into
a Docker container -- which lost its images on 2026-11-26 and took every
run with it.

## Decision

1. **One channel module on each side.** `emu/channel.py` on the Python side
   and `qemu-patch/esp_channel.c` on the C side hold everything about how a
   channel is opened, accepted, read and written. A board model keeps its
   own message format -- its `struct` layouts are what it knows -- and asks
   the channel module for bytes.
2. **An address names a channel, not a path.** A channel's address is a
   Unix socket path, or `tcp:127.0.0.1:PORT`. The Python side listens and
   chooses; QEMU is told the address in its arguments and connects to it,
   as it is told a path today.
3. **Two adapters.** Unix sockets wherever `AF_UNIX` exists -- Linux, WSL,
   the container -- with no change in behaviour there. TCP on the loopback,
   with `TCP_NODELAY`, where it does not: Windows. The TCP adapter runs on
   Linux too, so both are tested on one host.
4. **`RunFolder` names a run's channels** (it already names their paths):
   it gives the address each channel listens on, by the adapter the host
   uses.
5. **Python first, then C.** The Python module and its adapters land and
   are tested first, with today's C. QEMU's side follows. Building QEMU for
   Windows itself (MinGW) is a later, separate decision.

## Consequences

**Good**

- A fix to how a channel connects or reads lands once.
- The seam gets fast tests on every host, Windows included, over both
  adapters.
- A native Windows run needs only QEMU built for Windows; nothing in the
  board models changes for it.

**Costs, accepted**

- TCP on the loopback is slower per round trip than a Unix socket. Since
  ADR 0011 the bus carries transactions, a few hundred round trips a
  second, so this is not expected to show; it is measured before Windows
  relies on it.
- A TCP port on 127.0.0.1 can be reached by any local process, where a
  Unix socket in the run's folder is reached by its user. Acceptable for a
  developer's emulator; the adapter accepts only one connection per channel.

## Alternatives rejected

- **Windows named pipes.** Native to Windows, but code of its own on both
  sides that no other host exercises.
- **Rewriting the board models in another language** (raised in the same
  review). The profile of ADR 0176 puts 2.6 % of the guest thread in the
  bridge to Python; the language is not where the time goes.

## Done — 2026-12-02

Every listener on the Python side opens its channel through
`emu/channel.py`; the six C devices that connected by hand include
`qemu-patch/esp_channel.h` (329 lines out, 48 in). Built warning-free in
WSL. The slow tier's boots of both boards, a described board, the Max's
WiFi join and the OTG cable pass over Unix sockets, and again with
`BOARDEMUL_CHANNEL=tcp`, every channel then on the loopback: the transport
a Windows run needs works end to end, on Linux. A TCP address is reserved
-- bound -- when it is asked for, so a board names its port in QEMU's
arguments at build time and its channel listens on that very port.
