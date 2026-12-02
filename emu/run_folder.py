# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""A run's folder, and every name in it.

A run (GLOSSARY.md) is one start of a device; its folder keeps what it
produced. This module is the one place that knows where runs go, how they
are numbered, and what each file in one is called: the serial logs, the
sockets QEMU meets the board models on, the screens, what was typed into
it. What is inside a file -- a PNG, a line of input -- stays with the module
that writes it.

A run is named by its folder and its tag. On the host the folder is
``<logs>/devices/<device>/<n>``; in the build container the same folder is
mounted at ``/out``. The tag is the device's name, or for a bare firmware
run the firmware's stem.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from emu import home

# QEMU's own two bridge sockets carry the tag, as they always have; the
# board models' do not.
_TAGGED_SOCKETS = ("bus", "irq")
_FRAME = re.compile(r"frame-(\d+)\.png$")


@dataclass(frozen=True)
class RunFolder:
    path: Path
    tag: str

    @classmethod
    def at(cls, where: "RunFolder | Path | str") -> "RunFolder":
        """`where` as a run's folder: itself, or a bare folder whose name is
        taken for the tag (a test's scratch folder)."""
        if isinstance(where, RunFolder):
            return where
        path = Path(where)
        return cls(path, path.name)

    # -- where runs are -------------------------------------------------------

    @staticmethod
    def runs_of(device: str, logs: Path | None = None) -> Path:
        """The folder holding every run of `device`: the user's logs unless
        `logs` names another (ADR 0183)."""
        return (logs or home.logs()) / "devices" / device

    @classmethod
    def next_for(cls, device: str, logs: Path | None = None) -> "RunFolder":
        """A new run of `device`, its folder made and numbered after the last.
        Made here rather than at start, so two runs never share a number."""
        runs = cls.runs_of(device, logs)
        runs.mkdir(parents=True, exist_ok=True)
        index = 1
        while (runs / str(index)).exists():
            index += 1
        path = runs / str(index)
        path.mkdir()
        return cls(path, device)

    @classmethod
    def latest(cls, device: str, logs: Path | None = None) -> "RunFolder | None":
        """The highest-numbered run of `device`, or None if it never ran."""
        runs = cls.runs_of(device, logs)
        numbered = [p for p in runs.iterdir() if p.is_dir() and p.name.isdigit()] \
            if runs.is_dir() else []
        newest = max(numbered, key=lambda p: int(p.name), default=None)
        return None if newest is None else cls(newest, device)

    # -- what is in one ---------------------------------------------------------

    def log(self, port: str) -> Path:
        """A log the run writes: uart, usb, otg (the serial ports), bus (the
        board models'), qemu, stderr."""
        return self.path / f"{self.tag}.{port}.log"

    def socket(self, name: str) -> Path:
        """Where QEMU meets a board model: bus, irq, gpio, gpio-report,
        i2c0, i2c1, spi2, clock, wifi, gps, modem, otg."""
        if name in _TAGGED_SOCKETS:
            return self.path / f"{self.tag}.{name}.sock"
        return self.path / f"{name}.sock"

    def serial_input(self, port: str) -> Path:
        """The FIFO a person's typing reaches a serial port through (ADR 0156)."""
        return self.path / f"{port}.in"

    @property
    def manifest(self) -> Path:
        return self.path / f"{self.tag}.manifest.json"

    @property
    def console(self) -> Path:
        """What the run's own process printed (the page and window start it)."""
        return self.path / "console.log"

    @property
    def teardown(self) -> Path:
        return self.path / "teardown.log"

    @property
    def frames_dir(self) -> Path:
        return self.path / "frames"

    @property
    def latest_frame(self) -> Path:
        return self.frames_dir / "latest.png"

    @property
    def board_state(self) -> Path:
        """The board's own state beside its screen: backlight, LEDs."""
        return self.frames_dir / "board.json"

    @property
    def inputs(self) -> Path:
        """What was pressed, touched and typed, one event per line."""
        return self.path / "input.jsonl"

    @property
    def audio(self) -> Path:
        return self.path / "audio"

    def frames(self) -> list[Path]:
        """Every frame the screen drew, in the order it drew them."""
        found = [(int(m.group(1)), p) for p in self.frames_dir.glob("frame-*.png")
                 if (m := _FRAME.search(p.name))]
        return [p for _, p in sorted(found)]
