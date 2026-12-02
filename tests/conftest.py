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
