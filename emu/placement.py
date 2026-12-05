# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""Where a run starts: on this host, or in the build container (ADR 0194).

`here()` is this host's placement. Whoever starts a device as a run, stops
it, starts the Bluetooth central beside it or says where runs go asks the
placement, and nothing else knows whether Docker is involved. A Windows
host that has a QEMU of its own runs natively, like Linux (ADR 0191): what
differs there lives in the channel module and `windows_host`.
"""

from __future__ import annotations

import hashlib
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from emu.device import (
    NAMED_AIRS, PUBLISHED, REPO_ROOT, WINDOW_RUN_TIMEOUT, place_airs, uses_air,
)

# The build container a run moves into where it cannot run natively, and the
# image it is made from (.devcontainer/Dockerfile) unless told otherwise.
DEFAULT_IMAGE = "boardemul-build:latest"
# Boards in containers meet on one Docker network and keep their airs on one
# volume, mounted at the same place in each (ADR 0145).
AIR_VOLUME = AIR_NETWORK = "boardemul-air"
AIR_MOUNT = "/air"

# The image the launcher asked for, in its own process (decision 4).
_preferred_image: str | None = None


def prefer_image(image: str | None) -> None:
    """The image container runs start from, unless BOARDEMUL_IMAGE names
    another: the launcher's runtime image (ADR 0159)."""
    global _preferred_image
    _preferred_image = image


def _run_flags(device: str, outdir: str, tag: str) -> list[str]:
    return ["--device", device, "--bus", "--outdir", outdir, "--tag", tag,
            "--timeout", str(WINDOW_RUN_TIMEOUT), "--stall", str(WINDOW_RUN_TIMEOUT)]


def local_air_base(root: Path) -> str:
    """Where a run on this host keeps its named airs: in the machine's
    temporary folder, one per folder of devices (ADR 0145, amended). An air
    is a file per board saying its port, nothing to keep; beside the device
    folders it was on whatever disk they are on, and over a shared folder
    (the build container's /work) every look at it held the guest."""
    home = Path(root).resolve().parent
    tag = hashlib.sha256(home.as_posix().encode()).hexdigest()[:12]
    return (Path(tempfile.gettempdir()) / "boardemul-air" / tag).as_posix()


def container_name(root: Path, outdir: Path) -> str:
    """A name Docker accepts, unique to this device and run."""
    name = re.sub(r"[^A-Za-z0-9_.-]", "-", f"boardemul-{root.name}-{outdir.name}")
    return name.strip("-.") or "boardemul-run"


class Native:
    """Runs start here, as children of whoever starts them (ADR 0134)."""

    where = "on this host"

    def __init__(self, python: str = sys.executable):
        self.python = python

    def run_command(self, root: Path, outdir: Path,
                    settings: tuple[str, ...] = ()) -> list[str]:
        """The command that starts a device as a run: the emulator's own
        flags, then the device's and the run's settings, airs placed in the
        machine's temporary folder."""
        return ([self.python, str(REPO_ROOT / "emu" / "run.py")]
                + _run_flags(str(root), str(outdir), root.name)
                + list(place_airs(tuple(settings), local_air_base(root))))

    def central_command(self, root: Path, air: str, ops_json: str) -> list[str]:
        """A Bluetooth central on the device's air (ADR 0188)."""
        return [self.python, str(REPO_ROOT / "tools" / "ble_central.py"),
                f"{local_air_base(root)}/{NAMED_AIRS['--ble-air']}/{air}",
                "ops", "--ops", ops_json]

    def stop(self, proc, root: Path, outdir: Path) -> None:
        """The run's own interrupt, so its shutdown path runs (ADR 0133)."""
        if sys.platform == "win32":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.send_signal(signal.SIGINT)


class Container:
    """Runs start in the build container (ADR 0140): the repository, the
    device folder and the run's output each mounted where the command names
    them, so no host path has to be translated."""

    def __init__(self, image: str | None = None):
        self.image = (os.environ.get("BOARDEMUL_IMAGE") or image
                      or _preferred_image or DEFAULT_IMAGE)

    @property
    def where(self) -> str:
        return f"in the container {self.image}"

    def run_command(self, root: Path, outdir: Path,
                    settings: tuple[str, ...] = ()) -> list[str]:
        def mount(host: Path, inside: str) -> list[str]:
            return ["-v", f"{Path(host).resolve().as_posix()}:{inside}"]
        settings = tuple(settings)
        told: list[str] = []
        boxed: list[str] = []
        if uses_air(settings):
            # The airs' volume and the network the boards meet on, each board
            # reached at its container's address there (ADR 0145).
            self._air_network()
            boxed += ["-v", f"{AIR_VOLUME}:{AIR_MOUNT}", "--network", AIR_NETWORK]
            told += ["--air-host", "auto"]
        # A serial port on TCP (ADR 0158) and ports forwarded over WiFi
        # (ADR 0164), published on the host's loopback only; inside, the run
        # listens on every address so the published port reaches it.
        published = [PUBLISHED[flag](settings[i + 1])
                     for i, flag in enumerate(settings[:-1]) if flag in PUBLISHED]
        for port in published:
            boxed += ["-p", f"127.0.0.1:{port}:{port}"]
        if published:
            told += ["--listen-on", "0.0.0.0"]
        return (["docker", "run", "--rm", "--name", container_name(root, outdir),
                 "--stop-signal", "SIGINT"]
                + mount(REPO_ROOT, "/work") + mount(root, "/device")
                + mount(outdir, "/out")
                + boxed + ["-w", "/work", self.image, "python3", "emu/run.py"]
                + _run_flags("/device", "/out", root.name) + told
                + list(place_airs(settings, AIR_MOUNT)))

    def central_command(self, root: Path, air: str, ops_json: str) -> list[str]:
        """The central in the container too, on the airs' volume and network,
        as a run is placed."""
        self._air_network()
        return ["docker", "run", "--rm", "-v", f"{AIR_VOLUME}:{AIR_MOUNT}",
                "--network", AIR_NETWORK,
                "-v", f"{REPO_ROOT.resolve().as_posix()}:/work", "-w", "/work",
                self.image, "python3", "tools/ble_central.py",
                f"{AIR_MOUNT}/{NAMED_AIRS['--ble-air']}/{air}", "ops",
                "--ops", ops_json, "--air-host", "auto"]

    def stop(self, proc, root: Path, outdir: Path) -> None:
        """The same interrupt a native stop sends, delivered inside."""
        subprocess.run(["docker", "stop", "--signal", "SIGINT", "--time", "30",
                        container_name(root, outdir)],
                       capture_output=True, timeout=60)

    @staticmethod
    def _air_network() -> None:
        """The Docker network boards on an air meet on, made the first time
        it is needed (ADR 0145)."""
        try:
            found = subprocess.run(["docker", "network", "inspect", AIR_NETWORK],
                                   capture_output=True)
            if found.returncode != 0:
                subprocess.run(["docker", "network", "create", AIR_NETWORK],
                               capture_output=True, check=True)
        except FileNotFoundError:
            raise RuntimeError(
                "this host starts runs in the build container (ADR 0140), and "
                "docker is not on PATH: start Docker Desktop") from None
        except (OSError, subprocess.CalledProcessError) as exc:
            raise RuntimeError(f"could not make the Docker network "
                               f"{AIR_NETWORK}: {exc}") from None


def runs_natively() -> bool:
    """Whether a run can start on this host as it is (ADR 0140, 0191).

    A POSIX host does. A Windows host does once it has a QEMU built for
    Windows: its channels are then loopback TCP (ADR 0190); until then its
    runs go into the build container. BOARDEMUL_RUN_IN=native|container
    overrides."""
    forced = os.environ.get("BOARDEMUL_RUN_IN", "").lower()
    if forced in ("native", "container"):
        return forced == "native"
    if hasattr(socket, "AF_UNIX"):
        return True
    from emu.run import find_qemu
    try:
        find_qemu()
    except FileNotFoundError:
        return False
    return True


def here() -> "Native | Container":
    """This host's placement."""
    return Native() if runs_natively() else Container()
