# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""The ESP32-S3 every board is built around (ADR 0193).

Its peripheral bases and interrupt sources, the C devices BoardEmul adds to
QEMU's machine, and the windows nothing models, each claimed so that an
access is visible and read-modify-write survives (ADR 0008) -- with what
goes behind each. None of it is a board's: a board description says which
parts are on which pins, and gets all of this (ADR 0184, decision 3).

Bases from components/soc/esp32s3/include/soc/reg_base.h, interrupt sources
from periph_defs.h.
"""

from __future__ import annotations

import os

from emu.bus import Region
from emu.devices.ledc import Ledc
from emu.peripherals.adc import SarAdc

GPIO_BASE = 0x60004000
I2C0_BASE = 0x60013000
I2C1_BASE = 0x60027000
SPI2_BASE = 0x60024000

IRQ_GPIO = 16
IRQ_I2C_EXT0 = 42
IRQ_I2C_EXT1 = 43

# Devices that change the SoC from what QEMU models, each a declared divergence
# from silicon argued in its own ADR. None is needed: the one there was, ADR
# 0013's FPU enable, went when QEMU took silicon's CPENABLE (ADR 0143).
SOC_DEVICES: list[str] = []

# Audio both ways, in C because completing a transfer means walking DMA
# descriptors in guest memory: the microphone captures on I2S1 and the speaker
# plays on I2S0. The firmware waits for each in turn during startup, so leaving
# either unmodelled stops it dead.
I2S0_BASE, GDMA_PERIPH_I2S0 = 0x6000F000, 3
I2S1_BASE, GDMA_PERIPH_I2S1 = 0x6002D000, 4

# Claimed with a model behind them, sized exactly. SENS is 0x400: the first cut
# took 0x1000 and ran into IO_MUX at 0x60009000, which the fork models -- the
# third bite from ADR 0008's amendment, this time by size rather than by base.
BLE_CORE_BASE = 0x60031000
# The WiFi MAC's page. A C device rather than a claimed window, because
# handing the driver a received frame means writing into guest memory and
# raising an interrupt, and neither is possible from the register bridge
# (ADR 0054). With no access point configured it behaves exactly as the window
# did; with one it beacons, and the firmware finds the network (ADR 0057).
WIFI_MAC_BASE = 0x60033000
IRQ_WIFI_MAC = 0            # ETS_WIFI_MAC_INTR_SOURCE
IRQ_RWBLE = 8          # ETS_RWBLE_INTR_SOURCE: the dispatcher's line (ADR 0024)

EXTRA_REGIONS = {
    "radio_unknown": (0x6000E000, 0x1000),   # ADR 0019: the radio state page
    # The SAR ADC, the battery read (ADR 0020), and the temperature sensor the
    # WiFi PHY reads as it starts, which spun the Max's scan forever (ADR 0152).
    "sens": (0x60008800, 0x400),
    # Bluetooth (ADR 0023, open items). Once the controller has its clock, ROM
    # link-layer code copies tables into the exchange memory it shares with the
    # baseband, at 0x3FC00100 and up: below the internal SRAM the machine maps
    # from 0x3FC80000, and backed by nothing, so the guest took a bus error
    # there. Claimed up to where SRAM starts, as memory that keeps what is
    # written, until what the controller expects of it is understood.
    "bt_em": (0x3FC00000, 0x80000),
    # 0x60031000, the link-layer core's page, is a C device now (ADR 0025).
    # The page after LCD_CAM, named by nothing in the fork or IDF, that the
    # controller code touches next to the exchange memory (literals 0x60042000,
    # +4, +8 in the function after btdm_lpclk_set_div).
    "bt_unknown": (0x60042000, 0x1000),
    # The exchange-memory base registers (ADR 0023, open items). The ROM link
    # layer maps exchange-memory pages through registers it addresses from a
    # literal (0x4000a354) plus the page index from its own table (0x4000a314),
    # writes them at init and later asserts (emi.c:164) unless each reads
    # back with the page offset in its top fourteen bits. Nothing claimed the
    # page, so the readback was the machine default, zero.
}

# The class a region in EXTRA_REGIONS is served by; a plain trace window unless
# something here knows better.
EXTRA_CLASSES = {"radio_unknown": "PhyGates", "sens": "SarAdc"}

UNMODELLED = {
    # The radio front end, and the busiest window nothing models: half a
    # million accesses. It is not a stall, whatever an older note here said --
    # the firmware brings its station up and scans, and most of the traffic is
    # a calibration table going in through +0xc8 and +0xcc and the scan hopping
    # channels. What it never does is hear anything (ADR 0054). Claimed because
    # this is where the vendor firmware stops: with these invisible, the last
    # bus access looked like PSRAM timing calibration on SPI0, which sent a
    # whole investigation the wrong way.
    # The MAC stage of esp_wifi_start(), once the PHY is up. IDF's own base list
    # names nothing at 0x60033000..0x60037FFF, but WDEV_RND_REG at 0x6003507C
    # places the MAC/WDEV block there. 0x60035000 itself is deliberately NOT
    # claimed: the fork's catch-all serves the hardware RNG at 0x6003507C, and
    # shadowing it with a trace window starves the bootloader of entropy and
    # stops the boot at "entry" (ADR 0008, amended).
    # 0x60034000 is NOT here any more: the WiFi MAC device claims it, because
    # the per-slot transmit result the driver reads after every frame is at
    # 0x60034320 and was being served -- as a zero that happens to mean
    # success -- by this window (ADR 0062).
    "wifi_mac3": 0x60036000,
    "wifi_mac4": 0x60037000,
    "bt": 0x60011000,
    "fe": 0x60006000,
    "nrx": 0x6001C000,
    "bb": 0x6001D000,
    "ledc": 0x60019000,
    "lcd_cam": 0x60041000,
    "uhci": 0x60014000,
    "pcnt": 0x60017000,
    "spi0": 0x60003000,
    "spi3": 0x60025000,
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

    Discovered on the T-Deck (ADR 0019, ADR 0054); the gates are the
    ESP32-S3's, not a board's: the same ROM and app polling loops run on the
    Max once its launcher's WiFi stack starts (ADR 0137).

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


def claim(name: str, base: int) -> Region:
    """What to put behind a window. Most are claimed only so that an access is
    visible rather than swallowed by the machine's catch-all; the backlight
    controller is modelled (ADR 0053), and the radio gates answer (ADR 0019)."""
    if name == "ledc":
        return Ledc(name, base)
    return PhyGates(name, base) if PhyGates.covers(base) else TraceRegion(name, base)


def regions() -> list[Region]:
    """Every window the chip's register bridge serves, each with its model."""
    found: list[Region] = [claim(n, b) for n, b in UNMODELLED.items()]
    classes = {"PhyGates": PhyGates, "SarAdc": SarAdc}
    for name, (base, size) in EXTRA_REGIONS.items():
        cls = classes.get(EXTRA_CLASSES.get(name, ""), TraceRegion)
        found.append(cls(name, base, size))
    return found
