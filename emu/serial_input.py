#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""What a person types into the chip's serial ports (ADR 0156).

Each port's QEMU chardev comes from here, with whatever lets a person type
into it. Two adapters:

- a named pipe in the run's directory, given to QEMU as the `input-path` of
  its `file` chardev: `uart.in` for UART0, `usb.in` for the USB Serial/JTAG
  controller (ADR 0100). This holds each pipe open for writing for the whole
  run, so QEMU's open does not wait for a writer and its reads never meet
  the end of the pipe;
- where the host has no named pipes (Windows, whose QEMU also refuses an
  `input-path`), a loopback channel QEMU connects to as a `socket` chardev,
  with `logfile=` writing the port's log where the file chardev would have
  (ADR 0191). What the guest sends down it is read and dropped here: the log
  is the record, and an undrained socket would stall the guest's writes.
"""

from __future__ import annotations

import logging
import os
import select
import socket
import threading
from pathlib import Path

from emu.channel import LOOPBACK, Address, Listener
from emu.run_folder import RunFolder

log = logging.getLogger("serial")

PORTS = ("uart", "usb")


class _SocketPort:
    """One port on a loopback channel: QEMU connects, what is typed goes
    down it, what the guest sends is drained."""

    def __init__(self, port: str):
        self.port = port
        self.listener = Listener(Address.tcp())
        self.conn: socket.socket | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, name=f"serial-in-{port}",
                                        daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            conn = self.listener.accept(timeout=0.2)
            if conn is None:
                continue
            conn.setblocking(False)
            self.conn = conn
            try:
                while not self._stop.is_set():
                    ready, _w, _x = select.select([conn], [], [], 0.2)
                    if ready and not conn.recv(65536):
                        break
            except OSError:
                pass
            self.conn = None
            conn.close()

    def write(self, data: bytes) -> int:
        """Bytes taken: none before QEMU has connected, or when its side is
        full, as a pipe nobody reads drops them."""
        conn = self.conn
        if conn is None:
            return 0
        try:
            return conn.send(data)
        except OSError:
            return 0

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        self.listener.close()


class SerialInput:
    """The run's two input ports, written without blocking."""

    def __init__(self, outdir: Path, pipes: bool | None = None):
        """`pipes` picks the adapter; by default, named pipes where the host
        has them."""
        self.paths: dict[str, Path] = {}
        self._fds: dict[str, int] = {}
        self._sockets: dict[str, _SocketPort] = {}
        # Ports that are a model in this process rather than a pipe QEMU reads:
        # the USB OTG controller's CDC port (ADR 0166).
        self._routes: dict[str, object] = {}
        if pipes is None:
            pipes = hasattr(os, "mkfifo")
        for port in PORTS:
            if not pipes:
                self._sockets[port] = _SocketPort(port)
                continue
            path = RunFolder.at(outdir).serial_input(port)
            path.unlink(missing_ok=True)
            os.mkfifo(path)
            # Read and write: opening a pipe this way returns at once, and the
            # pipe never reaches end-of-file while this end stays open.
            self._fds[port] = os.open(path, os.O_RDWR | os.O_NONBLOCK)
            self.paths[port] = path

    def chardev(self, port: str, chardev_id: str, log_path: Path) -> str:
        """QEMU's -chardev for `port`: what the guest sends goes to
        `log_path`, and what is typed here comes in."""
        if port in self._sockets:
            address = self._sockets[port].listener.address
            return (f"socket,id={chardev_id},host={LOOPBACK},port={address.port},"
                    f"logfile={log_path}")
        if port in self.paths:
            return f"file,id={chardev_id},path={log_path},input-path={self.paths[port]}"
        return f"file,id={chardev_id},path={log_path}"

    def write(self, port: str, text: str) -> int:
        """Send `text` to a port. Returns the bytes taken; a full pipe drops
        the rest, which is a serial line's own way of losing input."""
        return self.write_bytes(port, text.encode("utf-8"))

    def route(self, port: str, take) -> None:
        """Send what is typed to `port` to `take(data)` instead of a pipe."""
        self._routes[port] = take

    def write_bytes(self, port: str, data: bytes) -> int:
        """Send raw bytes to a port, as a host tool does (ADR 0158)."""
        if port in self._routes:
            self._routes[port](bytes(data))
            return len(data)
        if port in self._sockets:
            taken = self._sockets[port].write(bytes(data))
        elif port in self._fds:
            try:
                taken = os.write(self._fds[port], data)
            except BlockingIOError:
                taken = 0
        else:
            log.warning("no serial port %r to type into", port)
            return 0
        if taken < len(data):
            log.warning("%s input full: %d of %d byte(s) dropped", port,
                        len(data) - taken, len(data))
        return taken

    def close(self) -> None:
        for fd in self._fds.values():
            os.close(fd)
        self._fds.clear()
        for path in self.paths.values():
            path.unlink(missing_ok=True)
        for sock in self._sockets.values():
            sock.close()
        self._sockets.clear()


class SerialBridge:
    """A serial port on a TCP port, for the host's own tools (ADR 0158).

    One client at a time. What it sends goes into the port's input pipe; what
    the guest sends from the moment it connected goes to it, read from the
    port's log as the log grows.
    """

    POLL_S = 0.02

    def __init__(self, port: str, tcp_port: int, log_path: Path, serial: "SerialInput",
                 bind: str = "127.0.0.1"):
        import socket
        import threading
        self.port = port
        self.log_path = Path(log_path)
        self.serial = serial
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.listener.bind((bind, tcp_port))
        self.listener.listen(1)
        self.address = self.listener.getsockname()
        self.clients = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, name=f"serial-{port}",
                                        daemon=True)
        self._thread.start()

    def _size(self) -> int:
        try:
            return self.log_path.stat().st_size
        except OSError:
            return 0

    def _serve(self) -> None:
        import select
        self.listener.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, peer = self.listener.accept()
            except OSError:
                continue
            self.clients += 1
            log.info("serial %s: a client at %s:%d", self.port, *peer[:2])
            offset = self._size()
            conn.setblocking(False)
            try:
                while not self._stop.is_set():
                    ready, _w, _x = select.select([conn], [], [], self.POLL_S)
                    if ready:
                        data = conn.recv(4096)
                        if not data:
                            break
                        self.serial.write_bytes(self.port, data)
                    size = self._size()
                    if size > offset:
                        with self.log_path.open("rb") as fh:
                            fh.seek(offset)
                            chunk = fh.read(size - offset)
                        offset += len(chunk)
                        conn.setblocking(True)
                        conn.sendall(chunk)
                        conn.setblocking(False)
            except OSError:
                pass
            finally:
                conn.close()
                log.info("serial %s: the client left", self.port)

    def close(self) -> None:
        self._stop.set()
        self.listener.close()
        self._thread.join(timeout=2)
