# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""A run's folder: every name in it, from one place."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from emu import home  # noqa: E402
from emu.run_folder import RunFolder  # noqa: E402


def test_runs_are_numbered_under_the_user_s_logs(tmp_path):
    first = RunFolder.next_for("pocket")
    second = RunFolder.next_for("pocket")
    assert first.path == home.logs() / "devices" / "pocket" / "1"
    assert second.path.name == "2" and second.path.is_dir()
    assert first.tag == second.tag == "pocket"
    assert RunFolder.latest("pocket") == second
    assert RunFolder.latest("never-ran") is None


def test_the_latest_run_is_the_highest_number(tmp_path):
    runs = tmp_path / "devices" / "node"
    for n in ("1", "2", "10", "notes"):
        (runs / n).mkdir(parents=True)
    assert RunFolder.latest("node", logs=tmp_path).path.name == "10"


def test_a_root_can_be_given(tmp_path):
    run = RunFolder.next_for("pocket", logs=tmp_path / "elsewhere")
    assert run.path == tmp_path / "elsewhere" / "devices" / "pocket" / "1"
    assert RunFolder.latest("pocket", logs=tmp_path / "elsewhere") == run


def test_every_name_in_a_run(tmp_path):
    run = RunFolder(tmp_path / "7", "pocket")
    assert run.log("uart") == tmp_path / "7" / "pocket.uart.log"
    assert run.log("otg").name == "pocket.otg.log"
    assert run.log("qemu").name == "pocket.qemu.log"
    assert run.manifest.name == "pocket.manifest.json"
    assert run.socket("bus").name == "pocket.bus.sock"
    assert run.socket("irq").name == "pocket.irq.sock"
    assert run.socket("spi2").name == "spi2.sock"
    assert run.latest_frame == tmp_path / "7" / "frames" / "latest.png"
    assert run.board_state == tmp_path / "7" / "frames" / "board.json"
    assert run.inputs == tmp_path / "7" / "input.jsonl"
    assert run.audio == tmp_path / "7" / "audio"
    assert run.serial_input("uart").name == "uart.in"
    assert run.console.name == "console.log"


def test_a_run_s_frames_in_order(tmp_path):
    run = RunFolder(tmp_path, "pocket")
    (tmp_path / "frames").mkdir()
    for n in (10, 2, 1):
        (tmp_path / "frames" / f"frame-{n:03d}.png").write_bytes(b"")
    (tmp_path / "frames" / "latest.png").write_bytes(b"")
    assert [p.name for p in run.frames()] == ["frame-001.png", "frame-002.png",
                                              "frame-010.png"]
