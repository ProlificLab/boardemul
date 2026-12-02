#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""The T-Deck Max: which windows QEMU handles, which we do, and what is wired up.

The split follows ADR 0011. SoC silicon -- GPIO, the SPI master, the I2C master
-- runs in C inside QEMU and hands over completed transactions. Everything
board-specific -- the panel, the I2C devices -- stays here in Python, where a
wrong assumption is a one-line edit rather than a rebuild.

What is left on the register-level bridge is only the windows nothing models at
all, claimed so that read-modify-write survives (ADR 0008).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from emu.bus import BusServer, Region
from emu.serial_link import SerialServer
from emu.devices.epaper import EPaperPanel
from emu.devices.i2c_devices import CST328, TCA8418, tdeck_max_devices
from emu import sdimage
from emu.devices.air import HOST as AIR_LOOPBACK, AirMedium, air_host, keep_time
from emu.devices.gps import UBloxM10
from emu.devices.ledc import Ledc
from emu.peripherals.adc import SarAdc
from emu.devices.modem import A7682E
from emu.guest_clock import GuestClock
from emu.devices.sdcard import SdCard
from emu.devices.sx1262 import Sx1262
from emu.devices.usb_otg import OtgCable
from emu.i2c_link import I2CServer
from emu.inputs import InputTail
from emu.peripherals.gpio import GpioClient
from emu.png import FrameWriter
from emu.peripherals.i2c import I2CDevice
from emu.spi_link import SpiDevice, SpiServer
from emu.channel import address_at
from emu.run_folder import RunFolder

log = logging.getLogger("board")

# ESP32-S3 peripheral bases, from components/soc/esp32s3/include/soc/reg_base.h
GPIO_BASE = 0x60004000
I2C0_BASE = 0x60013000
I2C1_BASE = 0x60027000
SPI0_BASE = 0x60003000
SPI2_BASE = 0x60024000
SPI3_BASE = 0x60025000

# Interrupt source numbers, from periph_defs.h for esp32s3.
IRQ_GPIO = 16
IRQ_I2C_EXT0 = 42
IRQ_I2C_EXT1 = 43

# Board pins, from lib/TDeckMaxBoard/src/TDeckMaxBoard.h
# The three parts on SPI2. The card's select was read off the firmware (ADR
# 0043): pin 8 goes low before the burst of SPI that mounts it, and the card
# mounts there although the header's current revision says 48. The radio's is
# the header's, and the factory image confirms it by driving pin 3 over a
# thousand times while it initialises the radio (ADR 0102). Pin 9, which ADR
# 0043 inferred was the radio, is the panel's reset: one pulse per boot.
SD_CS_PIN = 8
RADIO_CS_PIN = 3
EPD_CS_PIN = 34
EPD_DC_PIN = 35
EPD_BUSY_PIN = 37
KEYBOARD_INT_PIN = 15
# The radio's interrupt line (BOARD_LORA_INT), and its BUSY and reset lines
# (BOARD_LORA_BUSY, BOARD_LORA_RST). The controller keeps BUSY on the guest's
# clock, for as long as the radio says each command keeps it busy (ADR 0111).
RADIO_DIO1_PIN = 5
RADIO_BUSY_PIN = 6
RADIO_RST_PIN = 4

# Which device each chip select carries, and which of them drive MISO back.
# The panel says nothing; the card and the radio both answer (ADR 0032).
SPI_DISPLAY, SPI_RADIO, SPI_SDCARD = 0, 1, 2
MISO_MASK = (1 << SPI_RADIO) | (1 << SPI_SDCARD)

# A card of the same size as the other board's, for the same reason: it is
# built here rather than shipped (ADR 0033).
SD_CARD_MB = 32
TOUCH_INT_PIN = 12

# The real panel raises a data-ready interrupt for every frame it captures, so a
# held finger produces a continuous stream of edges.
#
# The rate has to be comfortably above the rate the UI polls at, not merely
# close to it. The driver consumes the pending edge on each read and reports
# "not touched" when there is none, so a poll landing between edges looks like a
# finger lift.
TOUCH_REPORT_HZ = 500

# Devices that change the SoC from what QEMU models, each a declared divergence
# from silicon argued in its own ADR. None is needed: the one there was, ADR
# 0013's FPU enable, went when QEMU took silicon's CPENABLE (ADR 0143).
SOC_DEVICES: list[str] = []

# The WiFi MAC's page (ADR 0137): the same C device the T-Deck board wires,
# because the WiFi MAC is a property of the ESP32-S3 the two boards share, not
# of the board around it. With no access point configured it lets the firmware
# scan and find nothing, correctly; with one, the launcher's scan answers.
WIFI_MAC_BASE = 0x60033000
IRQ_WIFI_MAC = 0            # ETS_WIFI_MAC_INTR_SOURCE
# The chip's two I2S controllers and its Bluetooth core, wired as the T-Deck
# wires them, since they are the ESP32-S3's and not the board's (ADR 0148).
I2S0_BASE, GDMA_PERIPH_I2S0 = 0x6000F000, 3
I2S1_BASE, GDMA_PERIPH_I2S1 = 0x6002D000, 4
BLE_CORE_BASE = 0x60031000
IRQ_RWBLE = 8               # ETS_RWBLE_INTR_SOURCE
SENS_BASE, SENS_SIZE = 0x60008800, 0x400   # DR_REG_SENS_BASE (ADR 0152)

# Windows nothing models. Claiming them changes no behaviour on its own -- reads
# still return what was last written -- but it stops read-modify-write being
# silently discarded, which is what made the backlight PWM divide by zero.
#
# The radio PHY pages are the T-Deck's set (ADR 0019, ADR 0054): the same chip
# runs the same PHY bring-up on both boards once esp_wifi_start() runs, and the
# gates in PhyGates answer the waits that stall it otherwise.
UNMODELLED = {
    "ledc": 0x60019000,
    "lcd_cam": 0x60041000,
    "uhci": 0x60014000,
    "pcnt": 0x60017000,
    "spi0": SPI0_BASE,
    "spi3": SPI3_BASE,
    "radio_unknown": 0x6000E000,
    "fe": 0x60006000,
    "nrx": 0x6001C000,
    "bb": 0x6001D000,
    "wifi_mac3": 0x60036000,
    "wifi_mac4": 0x60037000,
}


class TraceRegion(Region):
    """Claims a window purely to find out whether the firmware touches it.

    Reads return what was last written, which is strictly more truthful than the
    catch-all's constant zero.
    """

    def __init__(self, name: str, base: int, size: int = 0x1000):
        super().__init__(name, base, size)
        self.regs: dict[int, int] = {}

    def read(self, offset: int, size: int) -> int:
        return self.regs.get(offset, 0)

    def write(self, offset: int, value: int, size: int) -> None:
        self.regs[offset] = value

    def reset(self) -> None:
        """These are registers inside the chip, so a reset clears them. A
        second boot then finds the window as the first one did."""
        self.regs.clear()

    def shadow_gates(self) -> dict[int, int] | None:
        """The bits QEMU forces on read, by address, if QEMU can answer this
        window's reads itself from a shadow of it (ADR 0176); None if not.
        Only the read rule above can be shadowed: a subclass that reads
        otherwise is answered here, as every model is."""
        return {} if type(self).read is TraceRegion.read else None

    def qemu_device_arg(self, socket_path: str) -> str:
        arg = super().qemu_device_arg(socket_path)
        gates = self.shadow_gates()
        # BOARDEMUL_SHADOW=0: every read asks Python, as before ADR 0176.
        if gates is None or os.environ.get("BOARDEMUL_SHADOW") == "0":
            return arg
        arg += ",shadow=on"
        if gates:
            arg += ",gates=" + ";".join(f"0x{a:x}:0x{m:x}" for a, m in sorted(gates.items()))
        return arg


class PhyGates(TraceRegion):
    """A radio register page whose completion flags can be answered.

    Discovered on the T-Deck (ADR 0019, ADR 0054) and shared here because the
    gates are the ESP32-S3's, not the board's: the same ROM and app polling
    loops run on this board once the launcher's WiFi stack starts (ADR 0137).

    On by default: every wait in GATES is answered, and that is what lets the
    vendor firmware get through esp_wifi_start() and build its interface.
    BOARDEMUL_PHY_GATES=0 turns it back into a plain trace window, which is
    how each gate was found -- the firmware then stalls at the first
    unanswered wait, and the PC-watch hatch in the bridge says which.

    Every entry was read off a disassembled polling loop, never guessed, and
    each is one register and the exact bits it waits to see. The rule is one
    address at a time: these registers are shared with values early boot reads
    back, and forcing bits across a whole page hangs the guest at reset.
    """

    # absolute address -> bits forced high on read
    GATES = {
        0x6000e050: 0x07000000,   # ROM  : bnei extui(bits 26..24) == 7, state done
        0x6000e04c: 0x01000000,   # app  : bnone bit 24, SAR step complete
        0x60006174: 0x00010000,   # ROM  : bnone bit 16, FE calibration done
        0x60033d14: 0x00000001,   # app  : bbci bit 0, MAC reset acknowledged
    }

    @classmethod
    def covers(cls, base: int, size: int = 0x1000) -> bool:
        """Whether any gate lives in this page, so a page is wired through
        this class by content rather than by name."""
        return any(base <= a < base + size for a in cls.GATES)

    def __init__(self, name: str, base: int, size: int = 0x1000):
        super().__init__(name, base, size)
        self._gated = os.environ.get("BOARDEMUL_PHY_GATES", "1") != "0"

    def read(self, offset: int, size: int) -> int:
        v = super().read(offset, size)
        if self._gated:
            v |= self.GATES.get(self.base + offset, 0)
        return v

    def shadow_gates(self) -> dict[int, int] | None:
        if type(self).read is not PhyGates.read:
            return None
        if not self._gated:
            return {}
        return {a: m for a, m in self.GATES.items()
                if self.base <= a < self.base + self.size}


def i2c_devices(clock=None) -> list[I2CDevice]:
    """Addresses are the vendor's own, from lib/TDeckMaxBoard/src/TDeckMaxBoard.h.

    BOARDEMUL_I2C restricts the set to a comma-separated list of hex addresses,
    which is how you find out which device's answers a driver actually chokes on.
    """
    devices = tdeck_max_devices(clock=clock)
    only = os.environ.get("BOARDEMUL_I2C")
    if only:
        wanted = {int(a, 16) for a in only.replace(" ", "").split(",") if a}
        devices = [d for d in devices if d.address in wanted]
    return devices


@dataclass
class Board:
    regions: list[Region]
    gpio: GpioClient
    spi: SpiServer
    i2c0: I2CServer
    i2c1: I2CServer
    panel: SpiDevice        # whichever panel this board carries
    # The access point's frame channel, when a run asked for one. The MAC is
    # a C device; what is on the air is this (ADR 0064).
    frames: object | None = None
    devices: list[str] = field(default_factory=list)
    # A part on one of the machine's own UARTs, when the scenario asks for one.
    # It needs no device of ours: the fork's controller already speaks to a
    # character device, so a socket is the whole of it (ADR 0052).
    gps: "SerialServer | None" = None
    # Which of the machine's UARTs the receiver is on: the second on the
    # T-Deck (ADR 0052), the third on the Max, whose second carries its modem
    # (ADR 0105).
    gps_uart: int = 1
    modem: "SerialServer | None" = None
    # The guest's clock, for parts that keep the board's time (ADR 0104).
    clock: "GuestClock | None" = None
    # The host on the cable to the chip's USB OTG controller (ADR 0166).
    usb_otg: "OtgCable | None" = None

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
        # BUSY idles high on this panel. Set before QEMU connects; the client
        # replays it on connect, so the line is right from the first fetch.
        self.gpio.drive(EPD_BUSY_PIN, 1)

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

    def region(self, name: str) -> "Region | None":
        """A window's model by name, for a run that wants to report on it."""
        return next((r for r in self.regions if r.name == name), None)

    def qemu_args(self) -> list[str]:
        args: list[str] = []
        for spec in self.devices:
            args += ["-device", spec]
        if self.clock:
            args += ["-device", self.clock.device()]
        if self.usb_otg is not None:
            # The controller is QEMU's; this end of its cable is ours.
            args += self.usb_otg.qemu_args()
        # The order matters and is the only thing that names the port: the
        # console is given first, in build_argv, so these are the machine's
        # second and third UARTs. A port with nothing on it before one that has
        # a part is given `null`, so the part lands on its own port.
        uarts: dict[int, SerialServer] = {}
        if self.gps:
            uarts[self.gps_uart] = self.gps
        if self.modem:
            uarts[1] = self.modem
        for number in range(1, max(uarts, default=0) + 1):
            link = uarts.get(number)
            args += ["-serial", link.qemu_serial if link else "null"]
        return args


def build(outdir: Path, air: str | None = None, ble_air: str | None = None,
          position: tuple[float, float] = (0.0, 0.0),
          antenna_dbi: float = 0.0, exponent: float = 2.0,
          obstruction_db: float = 0.0,
          gps: tuple[float, float, float] | None = None,
          wifi_ap: tuple[str, int, int, bool, str, bool] | None = None,
          air_boards: int = 0, air_quantum_ns: int = 1_000_000,
          audio: bool = False, mic: str | None = None,
          air_name: str | None = None) -> Board:
    """Every board takes the same arguments on purpose -- when they did
    not, the caller's `except TypeError` quietly dropped this board back to a
    build with no air at all, and the radio options did nothing for a release
    (ADR 0052). The chip's WiFi MAC, I2S controllers and Bluetooth core are
    the T-Deck's devices (ADRs 0137, 0148), so this board takes all of them.
    """
    run = RunFolder.at(outdir)
    # Bound now when it is TCP, so QEMU's arguments can name it (ADR 0190).
    wifi_address = address_at(run.socket("wifi")) if wifi_ap else None
    # Sound out and in (ADR 0146), on the chip's controllers (ADR 0148).
    sound = ""
    if audio:
        run.audio.mkdir(parents=True, exist_ok=True)
        sound += ",speaker={}".format(run.audio.as_posix() + "/{name}")
    if mic:
        sound += f",mic={Path(mic).resolve().as_posix()}"
    panel = EPaperPanel(run.frames_dir,
                        quarter_turns=int(os.environ.get("BOARDEMUL_ROTATE", "0")))
    panel.writer = FrameWriter()        # off the SPI thread (ADR 0175)
    gpio = GpioClient(run.socket("gpio"))
    # The guest's clock, for parts that keep the board's time (ADR 0104): the
    # radio's, for what it hears off the air (ADR 0112).
    # On an air whose boards keep one time, the clock is the barrier that
    # keeps it (ADR 0113).
    clock = GuestClock(run.socket("clock"),
                       quantum_ns=air_quantum_ns if air_boards else 0)
    # The same three-part bus as the other board (ADR 0032), and for the same
    # reason: with one chip select forwarded the card and the radio were not
    # unmodelled but unreachable.
    # On the air under the run's name: in a container every run's output
    # directory is /out (ADR 0145).
    medium = AirMedium(air, air_name or run.tag,
                       timed=bool(air_boards)) if air else None
    radio = Sx1262(air=medium, position=position, antenna_dbi=antenna_dbi,
                   exponent=exponent, obstruction_db=obstruction_db,
                   signal=lambda level: gpio.drive(RADIO_DIO1_PIN, level, force=True),
                   clock=clock.seconds)
    if medium is not None and air_boards:
        # At each barrier: meet the other boards, judge what they sent, and
        # put DIO1 where that leaves it, all at the same guest instant.
        clock.on_barrier = keep_time(radio, medium, gpio, RADIO_DIO1_PIN, air_boards)
    sdcard = SdCard(sdimage.build(size_mb=SD_CARD_MB))
    spi = SpiServer(run.socket("spi2"),
                    {SPI_DISPLAY: panel, SPI_RADIO: radio, SPI_SDCARD: sdcard})
    i2c0 = I2CServer(run.socket("i2c0"), i2c_devices(clock=clock.seconds), name="i2c0")
    i2c1 = I2CServer(run.socket("i2c1"), [], name="i2c1")
    # This board's receiver is a u-blox, built in, on the third UART; its
    # modem is on the second (ADR 0105). Both are always fitted. --gps says
    # where the board is; without it the receiver is indoors, with no fix.
    receiver = SerialServer(
        run.socket("gps"),
        UBloxM10(latitude=gps[0] if gps else None,
                 longitude=gps[1] if gps else None,
                 altitude_m=gps[2] if gps else 0.0, clock=clock.seconds),
        name="gps")
    modem = SerialServer(run.socket("modem"), A7682E(), name="modem")

    # Most of these windows are claimed only so that an access to them is
    # visible rather than swallowed. The backlight controller is the one
    # with a model behind it (ADR 0053).
    regions: list[Region] = [Ledc(n, b) if n == "ledc"
                             else PhyGates(n, b) if PhyGates.covers(b)
                             else TraceRegion(n, b)
                             for n, b in UNMODELLED.items()]
    # The chip's SENS block: the SAR ADC and the temperature sensor the WiFi
    # PHY reads as it starts, which spun the Max's scan forever (ADR 0152).
    regions.append(SarAdc("sens", SENS_BASE, SENS_SIZE))

    # GPIO is declared first: the SPI master registers a chip-select watch when
    # it is realized, and -device instances are realized in command-line order.
    devices = [
        f"esp-gpio-block,base=0x{GPIO_BASE:x},irq={IRQ_GPIO},"
        f"socket={gpio.socket_path}",
        f"esp-spi-master,name=spi2,base=0x{SPI2_BASE:x},"
        # The panel drives nothing back; the card and radio do, so MISO is
        # per device rather than per bus.
        f"cs_gpio={EPD_CS_PIN},cs1_gpio={RADIO_CS_PIN},cs2_gpio={SD_CS_PIN},"
        f"busy1_gpio={RADIO_BUSY_PIN},reset1_gpio={RADIO_RST_PIN},"
        f"irq1_gpio={RADIO_DIO1_PIN},"
        f"dc_gpio={EPD_DC_PIN},miso=off,miso_mask={MISO_MASK},"
        f"socket={spi.socket_path}",
        f"esp-i2c-master,name=i2c0,base=0x{I2C0_BASE:x},irq={IRQ_I2C_EXT0},"
        f"socket={i2c0.socket_path}",
        f"esp-i2c-master,name=i2c1,base=0x{I2C1_BASE:x},irq={IRQ_I2C_EXT1},"
        f"socket={i2c1.socket_path}",
        # The WiFi MAC, the T-Deck's device on the same chip (ADR 0137). An
        # access point in the air when a run asks for one; without one the
        # firmware's scan runs and correctly finds nothing.
        f"esp-wifi-mac,base=0x{WIFI_MAC_BASE:x},irq={IRQ_WIFI_MAC}"
        + (f",beacon-ms={min(wifi_ap[1], 5)},ap-channel={wifi_ap[2] or 1}"
           f",frames={wifi_address.for_qemu()}" if wifi_ap else ""),
        # The chip's I2S controllers and Bluetooth core (ADR 0148).
        f"esp-i2s-master,name=i2s0,base=0x{I2S0_BASE:x},"
        f"periph={GDMA_PERIPH_I2S0}" + sound.format(name="i2s0"),
        f"esp-i2s-master,name=i2s1,base=0x{I2S1_BASE:x},"
        f"periph={GDMA_PERIPH_I2S1}" + sound.format(name="i2s1"),
        f"esp-ble-core,base=0x{BLE_CORE_BASE:x},irq={IRQ_RWBLE}"
        + (f",air={ble_air},airname={air_name or run.tag}" if ble_air else "")
        + (f",airhost={air_host()}" if ble_air and air_host() != AIR_LOOPBACK
           else ""),
    ]

    frames = None
    if wifi_ap:
        # The network, and the peer that answers for it (ADR 0064).
        # With the NAT and the forwarded ports, if asked for (ADRs 0097, 0164).
        from emu.devices.wifi_ap import FrameChannel, build_access_point
        frames = FrameChannel(wifi_address, build_access_point(wifi_ap))

    # The host on the cable to the chip's USB OTG controller (ADR 0166).
    usb = OtgCable.logging_to(run.socket("otg"),
                              run.log("otg"))

    return Board(regions=regions, gpio=gpio, spi=spi, i2c0=i2c0, i2c1=i2c1,
                 panel=panel, gps=receiver, gps_uart=2, modem=modem, clock=clock,
                 frames=frames, devices=devices, usb_otg=usb)


def attach_input(server: BusServer, board: Board, outdir: Path,
                 touch_int: int | None = TOUCH_INT_PIN) -> InputTail:
    """Route host input events to the devices that report them.

    The touch controller waits on a GPIO interrupt rather than polling, so
    delivering a touch means both giving it something to report and producing an
    edge. The keyboard is the opposite: it is polled, and nothing listens on its
    interrupt line at all (ADR 0010).
    """
    tail = InputTail(RunFolder.at(outdir).inputs)
    # By kind on either bus: a board description may put them elsewhere
    # (ADR 0184); on this board they are 0x34 and 0x1a on i2c0.
    parts = [d for bus in (board.i2c0, board.i2c1) for d in bus.devices.values()]
    keypad = next((d for d in parts if isinstance(d, TCA8418)), None)
    touch = next((d for d in parts if isinstance(d, CST328)), None)
    if touch_int is None:
        touch = None            # wired to no pin, it cannot interrupt

    # A key is held for as long as the host held it, on the guest's clock
    # (ADR 0187): the press goes in at once and the release when the guest
    # has run that long. V3.1 types a digit per scan of a held key, so a
    # hold the guest saw shorter or longer typed another password.
    pressed: dict[str, tuple[float, float]] = {}   # key -> (guest, wall) at press
    releases: list[tuple[float, str]] = []         # (guest due, key)

    def guest_now() -> float | None:
        return board.clock.seconds() if board.clock is not None else None

    def release_due() -> None:
        now = guest_now()
        for due, name in list(releases):
            if now is None or now >= due:
                releases.remove((due, name))
                keypad.key_event(name, False)

    def pump() -> None:
        for event in tail.drain():
            kind = event.get("type")
            if kind == "key" and isinstance(keypad, TCA8418):
                name = str(event.get("key", ""))
                down = bool(event.get("down", True))
                guest = guest_now()
                if down:
                    if not keypad.key_event(name, True):
                        log.warning("no key mapping for %r", name)
                    elif guest is not None:
                        pressed[name] = (guest, time.monotonic())
                elif name in pressed:
                    at_guest, at_wall = pressed.pop(name)
                    releases.append((at_guest + (time.monotonic() - at_wall), name))
                else:
                    keypad.key_event(name, False)
            elif kind == "touch" and isinstance(touch, CST328):
                down = bool(event.get("down", True))
                touch.touch = ((int(event.get("x", 0)), int(event.get("y", 0)))
                               if down else None)
                board.gpio.pulse_low(touch_int)
            elif kind == "touchkey" and isinstance(touch, CST328):
                # A glass touch key reports through the same controller and
                # the same INT line as a finger (ADR 0131).
                touch.key = (int(event.get("key", 0)), bool(event.get("down", True)))
                board.gpio.pulse_low(touch_int)
            elif kind == "serial":
                # Typed into a serial port (ADR 0156).
                serial = getattr(board, "serial_in", None)
                if serial is not None:
                    serial.write(str(event.get("port", "uart")), str(event.get("text", "")))
            else:
                log.warning("unknown input event %r", event)

    # The pump no longer has a bus to ride: with GPIO, SPI and I2C all serviced
    # in C, an idle UI produces almost no register-level traffic at all. Both
    # the event drain and the touch repeat run on their own clock.
    def ticker() -> None:
        period = 1.0 / TOUCH_REPORT_HZ
        while not tail._stop.is_set():
            pump()
            if releases:
                release_due()
            if isinstance(touch, CST328) and (
                    touch.touch is not None
                    or (touch.key is not None and touch.key[1])):
                board.gpio.pulse_low(touch_int)
            time.sleep(period)

    threading.Thread(target=ticker, name="input", daemon=True).start()
    tail.start()
    return tail
