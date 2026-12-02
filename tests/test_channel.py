# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""The channel QEMU and a board model meet on (ADR 0190), over each adapter."""

from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from emu import channel  # noqa: E402
from emu.channel import Address, Listener, recv_exact, send_all  # noqa: E402

HAS_UNIX = hasattr(socket, "AF_UNIX")


def _addresses(tmp_path: Path) -> list[Address]:
    found = [Address.tcp()]
    if HAS_UNIX:
        found.append(Address.unix(tmp_path / "x.sock"))
    return found


def _connect(address: Address) -> socket.socket:
    """What QEMU does, from Python."""
    if address.path is not None:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(str(address.path))
    else:
        client = socket.create_connection(("127.0.0.1", address.port))
    return client


@pytest.mark.parametrize("kind", ["tcp", "unix"])
def test_a_channel_carries_whole_messages_both_ways(tmp_path, kind):
    if kind == "unix" and not HAS_UNIX:
        pytest.skip("no Unix sockets on this host")
    address = Address.tcp() if kind == "tcp" else Address.unix(tmp_path / "x.sock")
    listener = Listener(address)
    try:
        client = _connect(listener.address)
        conn = listener.accept(timeout=5)
        assert conn is not None
        # Sent in pieces, read whole.
        client.sendall(b"\x01\x02")
        threading.Timer(0.05, lambda: client.sendall(b"\x03\x04\x05")).start()
        assert recv_exact(conn, 5) == b"\x01\x02\x03\x04\x05"
        assert send_all(conn, b"reply")
        assert recv_exact(client, 5) == b"reply"
        client.close()
        assert recv_exact(conn, 1) is None          # the other end left
        conn.close()
    finally:
        listener.close()


def test_tcp_picks_a_free_port_on_the_loopback_and_says_so_to_qemu():
    listener = Listener(Address.tcp())
    try:
        assert listener.address.port and listener.address.port > 0
        assert listener.address.for_qemu() == f"tcp:127.0.0.1:{listener.address.port}"
    finally:
        listener.close()


@pytest.mark.skipif(not HAS_UNIX, reason="no Unix sockets on this host")
def test_a_unix_channel_replaces_a_stale_socket_and_removes_its_own(tmp_path):
    path = tmp_path / "x.sock"
    path.write_bytes(b"left by a crashed run")
    listener = Listener(Address.unix(path))
    assert listener.address.for_qemu() == path.as_posix()
    listener.close()
    assert not path.exists()


def test_a_host_without_unix_sockets_uses_tcp(tmp_path, monkeypatch):
    monkeypatch.setattr(channel, "unix_sockets", lambda: False)
    assert channel.address_at(tmp_path / "x.sock").path is None
    monkeypatch.setattr(channel, "unix_sockets", lambda: True)
    assert channel.address_at(tmp_path / "x.sock").path == tmp_path / "x.sock"


def test_tcp_can_be_asked_for_where_unix_sockets_exist(tmp_path, monkeypatch):
    """BOARDEMUL_CHANNEL=tcp, to run the Windows adapter on Linux."""
    monkeypatch.setenv("BOARDEMUL_CHANNEL", "tcp")
    assert channel.unix_sockets() is False
    assert channel.address_at(tmp_path / "x.sock").path is None


def test_accept_gives_up_after_its_timeout():
    listener = Listener(Address.tcp())
    try:
        assert listener.accept(timeout=0.1) is None
    finally:
        listener.close()


def test_a_tcp_address_is_known_and_kept_before_its_listener_starts(monkeypatch, tmp_path):
    """A board writes QEMU's arguments when it is built; the port in them is
    the one its channel then listens on."""
    monkeypatch.setattr(channel, "unix_sockets", lambda: False)
    address = channel.address_at(tmp_path / "x.sock")
    assert address.port and address.port > 0
    listener = Listener(address)
    try:
        assert listener.address == address
        client = _connect(address)
        assert listener.accept(timeout=5) is not None
        client.close()
    finally:
        listener.close()
