# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""Boards described by their users: an ESP32-S3 and catalogue parts on its pins.

A board description is a TOML file (ADR 0184). `load()` reads one strictly and
answers a `Description`, or raises `DescriptionError` naming what is wrong;
`module()` turns a description into what `emu/run.py` builds a board from:
`SOC_DEVICES`, `build()` and `attach_input()`. Every board is one, the two
BoardEmul ships included (ADR 0193): `named()` loads those by name.

The chip is the same for all (decision 3): its windows, WiFi, Bluetooth, I2S
and USB, from `emu/chip.py`. What a description adds is which parts are on
SPI2's three selects, on the two I2C buses, on the second UART and on plain
pins.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
import os

from emu import board_input, chip
from emu import sdimage
from emu.bus import Region
from emu.devices.air import HOST as AIR_LOOPBACK, AirMedium, air_host, keep_time
from emu.devices.backlight import Backlight, GpioReports
from emu.devices.epaper import EPaperPanel
from emu.devices.es7210 import Es7210
from emu.devices.gps import L76K, UBloxM10
from emu.devices.i2c_devices import (BHI260AP, BQ27220, CST328, DRV2605, ES8311,
                                     SY6970, TCA8418, XL9555)
from emu.devices.modem import A7682E
from emu.devices.lcd import St7789Panel
from emu.devices.ledc import Ledc
from emu.devices.sdcard import SdCard
from emu.devices.sx1262 import Sx1262
from emu.devices.tdeck_i2c import GT911, TDeckKeyboard
from emu.devices.usb_otg import OtgCable
from emu.devices.wifi_ap import FrameChannel, build_access_point
from emu.guest_clock import GuestClock
from emu.i2c_link import I2CServer
from emu.peripherals.gpio import GpioClient
from emu.png import FrameWriter
from emu.serial_link import SerialServer
from emu.spi_link import SpiServer
from emu.channel import address_at
from emu.run_folder import RunFolder

CHIPS = ("esp32s3",)
PIN_MAX = 48                # GPIO0..GPIO48 on the ESP32-S3
SPI_SELECTS = 3             # what QEMU's SPI master offers (ADR 0184)
SUFFIX = ("", "1", "2")     # its per-select property names: cs_gpio, cs1_gpio, ...
SD_CARD_MB = 32     # a card's size when the description says none (ADR 0033)


# The Max's I2C parts that need nothing but their address.
MAX_I2C = {"es8311": ES8311, "cst328": CST328, "xl9555": XL9555,
           "tca8418": TCA8418, "bq27220": BQ27220, "drv2605": DRV2605,
           "sy6970": SY6970}


class DescriptionError(ValueError):
    """What is wrong with a board description, said so its author can fix it."""


@dataclass(frozen=True)
class Kind:
    """A catalogue part: where it sits and what it takes."""
    bus: str                                # spi2, i2c, uart or gpio
    needs: tuple[str, ...] = ()             # pins it must be given
    may: tuple[str, ...] = ()               # pins it may be given
    options: dict[str, type] = field(default_factory=dict)
    address: int | None = None              # an I2C part's own address
    screen: bool = False
    drives_miso: bool = False               # an SPI part that answers
    receiver: bool = False                  # a satellite receiver, on a UART


# The T-Deck's parts, then the T-Deck Max's (ADR 0184, decision 2), with the
# addresses their vendors' headers give them.
CATALOGUE: dict[str, Kind] = {
    "st7789": Kind("spi2", needs=("cs",), may=("backlight",), screen=True),
    "sx1262": Kind("spi2", needs=("cs",), may=("busy", "reset", "irq"),
                   drives_miso=True),
    "sdcard": Kind("spi2", needs=("cs",), options={"size_mb": int},
                   drives_miso=True),
    "gt911": Kind("i2c", may=("irq",), address=GT911.address),
    "tdeck-keyboard": Kind("i2c", address=TDeckKeyboard.address),
    "es7210": Kind("i2c", address=Es7210.address),
    "l76k": Kind("uart", receiver=True),
    "tdeck-trackball": Kind("gpio", needs=("press", "left", "right", "up", "down")),
    # The T-Deck Max's.
    "epaper": Kind("spi2", needs=("cs", "busy"), screen=True),
    "es8311": Kind("i2c", address=0x18),
    "cst328": Kind("i2c", may=("irq",), address=0x1A),
    "xl9555": Kind("i2c", address=0x20),
    "bhi260ap": Kind("i2c", address=0x28),
    "tca8418": Kind("i2c", address=0x34),
    "bq27220": Kind("i2c", address=0x55),
    "drv2605": Kind("i2c", address=0x5A),
    "sy6970": Kind("i2c", address=0x6A),
    "ublox-m10": Kind("uart", receiver=True),
    "a7682e": Kind("uart"),
}
UARTS = (1, 2)              # the machine's second and third; the first is the console


@dataclass
class Placed:
    """One part as the description wires it."""
    part: str
    pins: dict[str, int]
    options: dict[str, object] = field(default_factory=dict)
    address: int | None = None


@dataclass
class Description:
    name: str
    chip: str = "esp32s3"
    spi_dc: int | None = None
    spi: list[Placed] = field(default_factory=list)
    i2c: tuple[list[Placed], list[Placed]] = field(default_factory=lambda: ([], []))
    uart: dict[int, Placed] = field(default_factory=dict)    # by UART number
    gpio: list[Placed] = field(default_factory=list)
    source: str = ""                        # the file's text, kept with a device

    def parts(self) -> list[Placed]:
        return (self.spi + self.i2c[0] + self.i2c[1] + self.gpio
                + list(self.uart.values()))

    def screen(self) -> Placed | None:
        return next((p for p in self.spi if CATALOGUE[p.part].screen), None)


# The boards BoardEmul ships, each a description by its name (ADR 0193).
SHIPPED = Path(__file__).resolve().parent / "boards"
NAMED = ("tdeck-max", "tdeck")


def named(name: str) -> Description:
    """A shipped board's description, by the name a device folder keeps."""
    if name not in NAMED:
        raise DescriptionError(f"no board called {name!r}: the boards are "
                               f"{', '.join(NAMED)}, or a description, NAME.toml")
    return load(SHIPPED / f"{name}.toml")


def load(path: str | Path) -> Description:
    """Read a board description file."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise DescriptionError(f"{path}: {exc.strerror or exc}") from None
    return parse(text, where=str(path))


def parse(text: str, where: str = "board description") -> Description:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise DescriptionError(f"{where}: not TOML: {exc}") from None
    reader = _Reader(where)
    desc = reader.read(data)
    desc.source = text
    return desc


class _Reader:
    def __init__(self, where: str):
        self.where = where
        self.used: dict[int, str] = {}      # pin -> what took it

    def fail(self, message: str) -> None:
        raise DescriptionError(f"{self.where}: {message}")

    def read(self, data: dict) -> Description:
        self.only(data, "the description", ("name", "chip", "spi2", "i2c0", "i2c1",
                                           "uart1", "uart2", "gpio"))
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            self.fail("`name` is required: what the board is called")
        chip_name = data.get("chip", "esp32s3")
        if chip_name not in CHIPS:
            self.fail(f"chip {chip_name!r}: BoardEmul emulates {', '.join(CHIPS)} only")
        desc = Description(name=name.strip(), chip=chip_name)

        spi = self.table(data, "spi2")
        self.only(spi, "[spi2]", ("dc", "parts"))
        if "dc" in spi:
            desc.spi_dc = self.pin(spi["dc"], "spi2's dc")
        desc.spi = [self.part(entry, "spi2", f"spi2 part {n + 1}")
                    for n, entry in enumerate(self.parts_list(spi, "spi2"))]
        if len(desc.spi) > SPI_SELECTS:
            self.fail(f"spi2 has {len(desc.spi)} parts; QEMU's SPI master "
                      f"has {SPI_SELECTS} selects")
        if sum(CATALOGUE[p.part].screen for p in desc.spi) > 1:
            self.fail("spi2 carries more than one screen")
        screen = desc.screen()
        if screen is not None and desc.spi_dc is None:
            self.fail(f"the {screen.part} screen needs spi2's `dc` line")

        for bus in (0, 1):
            table = self.table(data, f"i2c{bus}")
            self.only(table, f"[i2c{bus}]", ("parts",))
            placed = [self.part(entry, "i2c", f"i2c{bus} part {n + 1}")
                      for n, entry in enumerate(self.parts_list(table, f"i2c{bus}"))]
            seen: dict[int, str] = {}
            for p in placed:
                if p.address in seen:
                    self.fail(f"i2c{bus}: {p.part} and {seen[p.address]} are "
                              f"both at 0x{p.address:02x}")
                seen[p.address] = p.part
            desc.i2c[bus].extend(placed)

        for number in UARTS:
            uart = self.table(data, f"uart{number}")
            if uart:
                desc.uart[number] = self.part(uart, "uart", f"[uart{number}]")
        if sum(CATALOGUE[p.part].receiver for p in desc.uart.values()) > 1:
            self.fail("two satellite receivers; a board has one")

        gpio = self.table(data, "gpio")
        self.only(gpio, "[gpio]", ("parts",))
        desc.gpio = [self.part(entry, "gpio", f"gpio part {n + 1}")
                     for n, entry in enumerate(self.parts_list(gpio, "gpio"))]
        return desc

    def table(self, data: dict, key: str) -> dict:
        value = data.get(key, {})
        if not isinstance(value, dict):
            self.fail(f"`{key}` is a table, [{key}]")
        return value

    def parts_list(self, table: dict, bus: str) -> list:
        value = table.get("parts", [])
        if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
            self.fail(f"{bus}'s parts are a list of tables, [[{bus}.parts]]")
        return value

    def only(self, table: dict, what: str, allowed) -> None:
        extra = sorted(set(table) - set(allowed))
        if extra:
            self.fail(f"{what} has {', '.join(map(repr, extra))}, which it does "
                      f"not take; it takes {', '.join(allowed)}")

    def pin(self, value, what: str) -> int:
        if isinstance(value, bool) or not isinstance(value, int) \
                or not 0 <= value <= PIN_MAX:
            self.fail(f"{what} is a GPIO number from 0 to {PIN_MAX}, not {value!r}")
        if value in self.used:
            self.fail(f"GPIO {value} is both {self.used[value]} and {what}")
        self.used[value] = what
        return value

    def part(self, entry: dict, bus: str, what: str) -> Placed:
        name = entry.get("part")
        if name not in CATALOGUE:
            known = ", ".join(sorted(CATALOGUE))
            self.fail(f"{what}: part {name!r} is not in the catalogue ({known})")
        kind = CATALOGUE[name]
        if kind.bus != bus:
            self.fail(f"{what}: {name} goes on {kind.bus}, not {bus}")
        allowed = ("part",) + kind.needs + kind.may + tuple(kind.options) \
            + (("address",) if kind.address is not None else ())
        self.only(entry, f"{what} ({name})", allowed)
        for pin in kind.needs:
            if pin not in entry:
                self.fail(f"{what}: {name} needs `{pin}`, the GPIO it is wired to")
        pins = {p: self.pin(entry[p], f"{name}'s {p}")
                for p in kind.needs + kind.may if p in entry}
        options = {}
        for key, typ in kind.options.items():
            if key in entry:
                if not isinstance(entry[key], typ) or isinstance(entry[key], bool) \
                        or entry[key] <= 0:
                    self.fail(f"{what}: {name}'s {key} is a positive {typ.__name__}")
                options[key] = entry[key]
        address = None
        if kind.address is not None:
            address = entry.get("address", kind.address)
            if isinstance(address, bool) or not isinstance(address, int) \
                    or not 0x08 <= address <= 0x77:
                self.fail(f"{what}: {name}'s address is a 7-bit I2C address "
                          f"from 0x08 to 0x77, not {address!r}")
        return Placed(name, pins, options, address)


class _NoScreen:
    """Where a board without a screen keeps what run.py asks of a panel."""
    latest = None

    def flush(self) -> None:
        pass

    def summary(self) -> str:
        return "no screen on this board"


def build(desc: Description, outdir: Path, air: str | None = None,
          ble_air: str | None = None,
          position: tuple[float, float] = (0.0, 0.0),
          antenna_dbi: float = 0.0, exponent: float = 2.0,
          obstruction_db: float = 0.0,
          gps: tuple[float, float, float] | None = None,
          wifi_ap: tuple | None = None,
          air_boards: int = 0, air_quantum_ns: int = 1_000_000,
          audio: bool = False, mic: str | None = None,
          air_name: str | None = None) -> Board:
    """The board a description wires: the chip's devices and windows, and
    each part the description places, on its pins."""
    run = RunFolder.at(outdir)
    run.path.mkdir(parents=True, exist_ok=True)   # a board may have no screen to make it
    # Bound now when it is TCP, so QEMU's arguments can name it (ADR 0190).
    wifi_address = address_at(run.socket("wifi")) if wifi_ap else None
    sound = ""
    if audio:
        run.audio.mkdir(parents=True, exist_ok=True)
        sound += ",speaker={}".format(run.audio.as_posix() + "/{name}")
    if mic:
        sound += f",mic={Path(mic).resolve().as_posix()}"
    gpio = GpioClient(run.socket("gpio"))
    reports = GpioReports(run.socket("gpio-report"))
    for placed in desc.gpio:
        if placed.part == "tdeck-trackball":
            for pin in placed.pins.values():
                gpio.drive(pin, 1)      # pulled up on the board; nobody pressing

    clock = GuestClock(run.socket("clock"),
                       quantum_ns=air_quantum_ns if air_boards else 0)
    medium = AirMedium(air, air_name or run.tag,
                       timed=bool(air_boards)) if air else None

    panel = None
    held_high: list[int] = []               # lines that rest high from power-on
    spi_parts: dict[int, object] = {}
    spec = f"esp-spi-master,name=spi2,base=0x{chip.SPI2_BASE:x},"
    lines: list[str] = []
    miso_mask = 0
    backlight_pin = None
    for slot, placed in enumerate(desc.spi):
        kind = CATALOGUE[placed.part]
        lines.append(f"cs{SUFFIX[slot]}_gpio={placed.pins['cs']}")
        if placed.part == "st7789":
            panel = St7789Panel(run.frames_dir)
            panel.writer = FrameWriter()
            backlight_pin = placed.pins.get("backlight")
            spi_parts[slot] = panel
        elif placed.part == "epaper":
            panel = EPaperPanel(run.frames_dir,
                                quarter_turns=int(os.environ.get("BOARDEMUL_ROTATE", "0")))
            panel.writer = FrameWriter()
            # Its BUSY idles high; the board sets it, not the SPI master.
            held_high.append(placed.pins["busy"])
            spi_parts[slot] = panel
        elif placed.part == "sx1262":
            irq = placed.pins.get("irq")
            radio = Sx1262(air=medium, position=position, antenna_dbi=antenna_dbi,
                           exponent=exponent, obstruction_db=obstruction_db,
                           signal=(lambda level, pin=irq: gpio.drive(pin, level, force=True))
                           if irq is not None else None,
                           clock=clock.seconds)
            if medium is not None and air_boards and irq is not None:
                clock.on_barrier = keep_time(radio, medium, gpio, irq, air_boards)
            spi_parts[slot] = radio
        elif placed.part == "sdcard":
            size = int(placed.options.get("size_mb", SD_CARD_MB))
            spi_parts[slot] = SdCard(sdimage.build(size_mb=size))
        for line in ("busy", "reset", "irq"):
            if line in placed.pins and not kind.screen:
                lines.append(f"{line}{SUFFIX[slot]}_gpio={placed.pins[line]}")
        if kind.drives_miso:
            miso_mask |= 1 << slot
    if desc.spi_dc is not None:
        lines.append(f"dc_gpio={desc.spi_dc}")
    spi = SpiServer(run.socket("spi2"), spi_parts)
    spec += ",".join(lines + ["miso=off", f"miso_mask={miso_mask}",
                              f"socket={spi.socket_path}"])

    buses = []
    for bus, placed_parts in enumerate(desc.i2c):
        made = []
        for placed in placed_parts:
            if placed.part == "gt911":
                touch = GT911(address=placed.address)
                if "irq" in placed.pins:
                    # Its line at rest from the start (ADR 0113).
                    gpio.drive(placed.pins["irq"], touch.int_level)
                made.append(touch)
            elif placed.part == "tdeck-keyboard":
                made.append(TDeckKeyboard(address=placed.address))
            elif placed.part == "es7210":
                made.append(Es7210(address=placed.address))
            elif placed.part == "bhi260ap":
                made.append(BHI260AP(placed.address, clock=clock.seconds))
            else:
                made.append(MAX_I2C[placed.part](placed.address))
        buses.append(I2CServer(run.socket(f"i2c{bus}"), made, name=f"i2c{bus}"))

    receiver, receiver_uart, modem, modem_uart = None, 1, None, 1
    for number, placed in desc.uart.items():
        if placed.part == "l76k" and gps:
            # Only when the run says where the board is, as on the T-Deck (ADR 0052).
            receiver = SerialServer(run.socket("gps"),
                                    L76K(latitude=gps[0], longitude=gps[1],
                                         altitude_m=gps[2], clock=clock.seconds),
                                    name="gps")
            receiver_uart = number
        elif placed.part == "ublox-m10":
            # Built in, so always there; indoors, with no fix, without --gps
            # (ADR 0105).
            receiver = SerialServer(
                run.socket("gps"),
                UBloxM10(latitude=gps[0] if gps else None,
                         longitude=gps[1] if gps else None,
                         altitude_m=gps[2] if gps else 0.0, clock=clock.seconds),
                name="gps")
            receiver_uart = number
        elif placed.part == "a7682e":
            modem = SerialServer(run.socket("modem"), A7682E(), name="modem")
            modem_uart = number

    regions: list[Region] = chip.regions()

    report_pins = 1 << backlight_pin if backlight_pin is not None else 0
    devices = [
        f"esp-gpio-block,base=0x{chip.GPIO_BASE:x},irq={chip.IRQ_GPIO},"
        f"socket={gpio.socket_path},"
        f"report={reports.socket_path},report_pins=0x{report_pins:x}",
        spec,
        f"esp-i2c-master,name=i2c0,base=0x{chip.I2C0_BASE:x},irq={chip.IRQ_I2C_EXT0},"
        f"socket={buses[0].socket_path}",
        f"esp-i2c-master,name=i2c1,base=0x{chip.I2C1_BASE:x},irq={chip.IRQ_I2C_EXT1},"
        f"socket={buses[1].socket_path}",
        f"esp-i2s-master,name=i2s0,base=0x{chip.I2S0_BASE:x},"
        f"periph={chip.GDMA_PERIPH_I2S0}" + sound.format(name="i2s0"),
        f"esp-i2s-master,name=i2s1,base=0x{chip.I2S1_BASE:x},"
        f"periph={chip.GDMA_PERIPH_I2S1}" + sound.format(name="i2s1"),
        f"esp-wifi-mac,base=0x{chip.WIFI_MAC_BASE:x},irq={chip.IRQ_WIFI_MAC}"
        + (f",beacon-ms={min(wifi_ap[1], 5)},ap-channel={wifi_ap[2] or 1}"
           f",frames={wifi_address.for_qemu()}"
           if wifi_ap else ""),
        f"esp-ble-core,base=0x{chip.BLE_CORE_BASE:x},irq={chip.IRQ_RWBLE}"
        + (f",air={ble_air},airname={air_name or run.tag}" if ble_air else "")
        + (f",airhost={air_host()}" if ble_air and air_host() != AIR_LOOPBACK
           else ""),
    ]
    frames = FrameChannel(wifi_address, build_access_point(wifi_ap)) \
        if wifi_ap else None
    usb = OtgCable.logging_to(run.socket("otg"),
                              run.log("otg"))
    board = Board(regions=regions, gpio=gpio, spi=spi, i2c0=buses[0],
                  i2c1=buses[1], panel=panel or _NoScreen(), gps=receiver,
                  gps_uart=receiver_uart, modem=modem, modem_uart=modem_uart,
                  devices=devices, frames=frames, clock=clock, usb_otg=usb)
    board.description = desc
    board.held_high = held_high
    parts = [d for b in buses for d in b.devices.values()]
    board.touch = next((d for d in parts if isinstance(d, GT911)), None)
    board.keypad = next((d for d in parts if isinstance(d, TDeckKeyboard)), None)
    board.reports = reports
    board.backlight = Backlight(next((r for r in regions if isinstance(r, Ledc)), None)) \
        if backlight_pin is not None else None
    return board


@dataclass
class Board:
    """A built board: the links QEMU's devices connect to, the parts behind
    them, and the windows the register bridge serves."""
    regions: list[Region]
    gpio: GpioClient
    spi: SpiServer
    i2c0: I2CServer
    i2c1: I2CServer
    panel: object           # whichever screen the board carries, or none
    # The access point's frame channel, when a run asked for one. The MAC is
    # a C device; what is on the air is this (ADR 0064).
    frames: object | None = None
    devices: list[str] = field(default_factory=list)
    # A part on one of the machine's own UARTs. It needs no device of ours:
    # the fork's controller already speaks to a character device, so a socket
    # is the whole of it (ADR 0052). Each on the UART its description names.
    gps: "SerialServer | None" = None
    gps_uart: int = 1
    modem: "SerialServer | None" = None
    modem_uart: int = 1
    # The guest's clock, for parts that keep the board's time (ADR 0104).
    clock: "GuestClock | None" = None
    # The host on the cable to the chip's USB OTG controller (ADR 0166).
    usb_otg: "OtgCable | None" = None
    # Lines that rest high from power-on, such as an e-paper's BUSY. The board
    # drives no line it was not told of (ADR 0193).
    held_high: list[int] = field(default_factory=list)

    def region(self, name: str) -> "Region | None":
        """A window's model by name, for a run that wants to report on it."""
        return next((r for r in self.regions if r.name == name), None)

    def stop(self) -> None:
        for link in (self.spi, self.i2c0, self.i2c1, self.gpio,
                     self.gps, self.modem, self.frames, self.clock, self.usb_otg):
            if link:
                link.stop()
        # The last frames the guest drew are on disk before the run says it
        # stopped (ADR 0175).
        writer = getattr(self.panel, "writer", None)
        if writer is not None:
            writer.drain()

    def start(self) -> None:
        if self.clock:
            self.clock.start()
        self.gpio.start()
        self.spi.start()
        self.i2c0.start()
        self.i2c1.start()
        if self.gps:
            self.gps.start()
        if self.modem:
            self.modem.start()
        if self.frames:
            self.frames.start()
        if self.usb_otg is not None:
            self.usb_otg.start()
        # Set before QEMU connects; the client replays them on connect.
        for pin in self.held_high:
            self.gpio.drive(pin, 1)

    def qemu_args(self) -> list[str]:
        """The devices, the clock, the OTG cable, and each serial part on the
        UART its description names. The console is given first, in run.py's
        build_argv, so these are the machine's second and third UARTs; a port
        with nothing on it before one that has a part is given `null`."""
        args: list[str] = []
        for spec in self.devices:
            args += ["-device", spec]
        if self.clock:
            args += ["-device", self.clock.device()]
        if self.usb_otg is not None:
            args += self.usb_otg.qemu_args()
        uarts: dict[int, SerialServer] = {}
        if self.gps:
            uarts[self.gps_uart] = self.gps
        if self.modem:
            uarts[self.modem_uart] = self.modem
        for number in range(1, max(uarts, default=0) + 1):
            link = uarts.get(number)
            args += ["-serial", link.qemu_serial if link else "null"]
        return args

    def not_wired(self) -> list[str]:
        """What the firmware talked to that the description does not wire
        (ADR 0180, decision 3)."""
        found = [f"i2c{n} 0x{a:02x}" for n, bus in enumerate((self.i2c0, self.i2c1))
                 for a in sorted(bus.nacks)]
        found += [f"spi2 select {cs}" for cs in sorted(self.spi.unmodelled)]
        return found


def module(desc: Description) -> SimpleNamespace:
    """What run.py builds a board from."""
    screen = desc.screen()
    touch = next((p for bus in desc.i2c for p in bus if p.part == "gt911"), None)
    trackball = next((p for p in desc.gpio if p.part == "tdeck-trackball"), None)
    max_touch = next((p for bus in desc.i2c for p in bus if p.part == "cst328"), None)
    max_keys = any(p.part == "tca8418" for bus in desc.i2c for p in bus)

    def attach(server, board, outdir):
        if (max_touch or max_keys) and not (touch or trackball):
            # The Max's parts take input the Max's way (ADRs 0010, 0131).
            return board_input.max_way(
                server, board, outdir,
                touch_int=max_touch.pins.get("irq") if max_touch else None)
        return board_input.tdeck_way(
            server, board, outdir,
            touch_int=touch.pins.get("irq") if touch else None,
            backlight_pin=screen.pins.get("backlight") if screen else None,
            trackball_pins=dict(trackball.pins) if trackball else None)

    return SimpleNamespace(
        SOC_DEVICES=list(chip.SOC_DEVICES),
        build=lambda outdir, **kw: build(desc, outdir, **kw),
        attach_input=attach,
        description=desc)
