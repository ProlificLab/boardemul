# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""The channel QEMU and a board model meet on (ADR 0190).

Everything about how a channel is opened, accepted, read and written is
here; what a message on it means stays with the model that owns it. The
board model listens and QEMU connects, told the channel's address in its
arguments.

Two adapters:

- a Unix socket, at a path in the run's folder, wherever the host has them
  (Linux, WSL, the build container);
- TCP on 127.0.0.1, at a port the listener picks, where it does not
  (Windows), or when ``BOARDEMUL_CHANNEL=tcp`` asks for it.
"""

from __future__ import annotations

import os
import select
import socket
from dataclasses import dataclass
from pathlib import Path

LOOPBACK = "127.0.0.1"


def unix_sockets() -> bool:
    """Whether channels are Unix sockets on this host."""
    if os.environ.get("BOARDEMUL_CHANNEL", "").lower() == "tcp":
        return False
    return hasattr(socket, "AF_UNIX")


@dataclass(frozen=True)
class Address:
    """Where a channel listens: a Unix socket's path, or a loopback TCP port
    (0 until a listener has picked one)."""
    path: Path | None = None
    port: int | None = None

    @classmethod
    def unix(cls, path: Path | str) -> "Address":
        return cls(path=Path(path))

    @classmethod
    def tcp(cls, port: int = 0) -> "Address":
        return cls(port=port)

    def for_qemu(self) -> str:
        """The address as QEMU's side is told it."""
        if self.path is not None:
            return self.path.as_posix()
        return f"tcp:{LOOPBACK}:{self.port}"

    def __str__(self) -> str:
        return self.for_qemu()


# Ports handed out by address_at() and bound already, until a Listener takes
# its socket: a board writes QEMU's arguments when it is built, before its
# channels listen, so a port has to be known -- and kept -- from then on.
_reserved: dict[int, socket.socket] = {}


def reserve_tcp() -> Address:
    """A loopback port, bound now and held for the Listener that asks for it."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind((LOOPBACK, 0))
    port = sock.getsockname()[1]
    _reserved[port] = sock
    return Address.tcp(port)


def address_at(path: Path | str) -> Address:
    """The address for a channel whose Unix socket would be `path`: that
    path, or a loopback port, reserved now, on a host without Unix sockets."""
    return Address.unix(path) if unix_sockets() else reserve_tcp()


class Listener:
    """A channel's listening end. `address` is where it actually listens:
    for TCP, the port it picked."""

    def __init__(self, address: Address | Path | str, backlog: int = 16):
        if not isinstance(address, Address):
            address = address_at(address)
        if address.path is not None:
            if address.path.exists() or address.path.is_symlink():
                address.path.unlink()
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.bind(str(address.path))
        else:
            reserved = _reserved.pop(address.port, None) if address.port else None
            if reserved is not None:
                self.sock = reserved
            else:
                self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.sock.bind((LOOPBACK, address.port or 0))
            address = Address.tcp(self.sock.getsockname()[1])
        self.sock.listen(backlog)
        self.address = address

    def fileno(self) -> int:
        return self.sock.fileno()

    def setblocking(self, flag: bool) -> None:
        self.sock.setblocking(flag)

    def accept(self, timeout: float | None = None) -> socket.socket | None:
        """The next connection, or None if none came within `timeout`."""
        if timeout is not None:
            ready, _, _ = select.select([self.sock], [], [], timeout)
            if not ready:
                return None
        try:
            conn, _peer = self.sock.accept()
        except (BlockingIOError, InterruptedError):
            return None
        conn.setblocking(True)
        if self.address.path is None:
            # Small messages, each waited on: no batching on the loopback.
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return conn

    def close(self) -> None:
        try:
            self.sock.close()
        finally:
            path = self.address.path
            if path is not None and (path.exists() or path.is_symlink()):
                try:
                    path.unlink()
                except OSError:
                    pass


def recv_exact(conn: socket.socket, n: int) -> bytes | None:
    """Exactly `n` bytes from `conn`, or None if it closed or failed first."""
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = conn.recv(n - len(buf))
        except OSError:
            return None
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def send_all(conn: socket.socket, data: bytes) -> bool:
    """All of `data` to `conn`; False if the other end is gone."""
    try:
        conn.sendall(data)
        return True
    except OSError:
        return False
