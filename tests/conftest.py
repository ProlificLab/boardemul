# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""What every fast test shares."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _home_of_its_own(request, monkeypatch, tmp_path_factory):
    """A fast test keeps devices, runs and logs in a folder of its own, not
    in the clone it runs from. A slow test runs real firmware from the
    user's own home, as a user would."""
    if request.node.get_closest_marker("slow"):
        return
    monkeypatch.setenv("BOARDEMUL_HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture(autouse=True)
def _loopback_is_not_instant(request, monkeypatch):
    """A fast test sends on the air and looks at once. A datagram to
    127.0.0.1 is not always there yet: under WSL's mirrored networking it
    never is (60 us typical, up to 1 ms measured). Each look first gives
    every datagram in flight time to land. A run polls the air continuously
    and needs none of this."""
    if request.node.get_closest_marker("slow"):
        return
    import select
    import time

    from emu.devices import air

    drain = air.AirMedium._drain

    def landed_first(self):
        # Up to 20 ms for the first to land (a loaded host was seen past
        # 3 ms), then 5 more for any sent with it.
        try:
            select.select([self.sock], [], [], 0.02)
        except (OSError, ValueError):
            pass
        time.sleep(0.005)
        return drain(self)

    monkeypatch.setattr(air.AirMedium, "_drain", landed_first)
