# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""How host input reaches a board's parts (ADR 0193).

Two ways, one per family of parts in the catalogue: `tdeck_way()` for the
T-Deck's (GT911 touch on a level interrupt, the I2C keyboard, the
trackball, and the backlights the window shows) and `max_way()` for the
Max's (CST328 touch pulsing its interrupt, the TCA8418 with keys held on the
guest's clock). A board description picks one by the parts it carries.

Both drain the run's input file on a ticker of their own: with GPIO, SPI and
I2C all serviced in C, an idle UI makes almost no register-level traffic, so
there is no bus activity for a pump to ride on.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

from emu.devices.i2c_devices import CST328, TCA8418
from emu.devices.sx1262 import Sx1262
from emu.devices.tdeck_i2c import GT911, TRACKBALL_KEYS, TDeckKeyboard
from emu.devices.tdeck_trackball import NOTCH, Trackball
from emu.inputs import InputTail
from emu.run_folder import RunFolder

log = logging.getLogger("input")

# A touch controller raises an interrupt for every frame it captures, so a
# held finger is a continuous stream of edges. The rate has to be comfortably
# above the rate the UI polls at, not merely close to it: a driver consumes
# the pending edge on each read and reports "not touched" when there is none,
# so a poll landing between edges looks like a finger lift.
TOUCH_REPORT_HZ = 500

# The T-Deck's interface size; the parts behind it are mounted the other way up.
DISPLAY_W, DISPLAY_H = 320, 240


# What the touch controller reports at the edges of the visible glass, in its
# own raster. Not the full 240x320: the active area sits inside it, and these
# are the bounds Meshtastic's driver carries as corner points measured on real
# hardware ({0,2, 0,314, 223,5, 224,314}). Averaged per edge (ADR 0030).
TOUCH_X_EDGES = (0.0, 223.5)        # bottom of the screen .. top
TOUCH_Y_EDGES = (3.5, 314.0)        # left of the screen .. right


def touch_point(x: int, y: int) -> tuple[int, int]:
    """Where a finger at display (x, y) lands in the touch controller's raster.

    The panel is 320x240 to the firmware and 240x320 to both the parts behind
    it, so the controller's x axis runs down the screen and its y axis across
    it, counting up the screen rather than down. Those measured corners give the
    spans: the pair sharing a raw x is a screen row, the pair sharing a raw y is
    a screen column, at a scale within a few per cent of one to one, which is
    the raster relation itself. Which way up the x axis runs was settled on the
    device, not read off the constants (ADR 0030).
    """
    x0, x1 = TOUCH_X_EDGES
    y0, y1 = TOUCH_Y_EDGES
    raw_x = x0 + (DISPLAY_H - 1 - y) * (x1 - x0) / (DISPLAY_H - 1)
    raw_y = y0 + x * (y1 - y0) / (DISPLAY_W - 1)
    return round(raw_x), round(raw_y)


def write_state(path: Path, state: dict) -> None:
    """Replace the board's state file whole: written beside it and renamed
    onto it, as the panel writes `latest.png`, so a reader never sees half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(state), encoding="utf-8")
    os.replace(part, path)


def tdeck_way(server, board, outdir: Path, touch_int: int | None,
              backlight_pin: int | None,
              trackball_pins: dict[str, int] | None) -> InputTail:
    """Route host input to the T-Deck's parts: the GT911, the keyboard, the
    trackball, and the backlights the window shows. A part the board does not
    carry, or wires to no pin, is passed as None.

    The same reason for the ticker as the Max's way: with
    GPIO, SPI and I2C all serviced in C, an idle UI produces almost no
    register-level traffic, so there is no bus activity for a pump to ride on.

    The touch controller raises an interrupt when it has something to report,
    which is why a held finger has to keep producing edges rather than being
    delivered once.
    """
    radio = next((d for d in board.spi.devices.values() if isinstance(d, Sx1262)), None)
    on_air = radio if getattr(radio, "air", None) is not None else None

    tail = InputTail(RunFolder.at(outdir).inputs)
    parts = [d for bus in (board.i2c0, board.i2c1) for d in bus.devices.values()]
    touch = next((d for d in parts if isinstance(d, GT911)), None)
    keypad = next((d for d in parts if isinstance(d, TDeckKeyboard)), None)
    # Rolls and clicks, paced onto the five lines by the ticker (ADR 0128).
    trackball = (Trackball(board.gpio.drive, trackball_pins)
                 if trackball_pins is not None else None)
    # What the window needs that is not pixels, beside the frames (ADR 0129).
    state_path = RunFolder.at(outdir).board_state
    shown: dict = {}

    backlight = getattr(board, "backlight", None)
    reports = getattr(board, "reports", None)
    heard = [0]                 # the latest guest time a report carried

    def publish() -> None:
        state = {}
        if isinstance(keypad, TDeckKeyboard):
            state["keyboard_backlight"] = round(keypad.pwm / 255, 3)
        if backlight is not None and reports is not None:
            # The screen's backlight, from what drives its pin (ADR 0151).
            for pin, level, out_sel, ns in reports.poll():
                if pin == backlight_pin:
                    log.debug("backlight pin: level %d, signal %d, at guest %d ns",
                              level, out_sel, ns)
                    backlight.report(level, out_sel, ns)
                    heard[0] = max(heard[0], ns)
            seconds = board.clock.seconds() if board.clock else None
            now = max(heard[0], int(seconds * 1e9) if seconds is not None else 0)
            bright = backlight.brightness(now)
            if bright is not None:
                state["screen_backlight"] = round(bright, 3)
        if state != shown:
            write_state(state_path, state)
            shown.clear()
            shown.update(state)

    def pump() -> None:
        for event in tail.drain():
            kind = event.get("type")
            if kind == "key" and trackball is not None and event.get("key") in TRACKBALL_KEYS:
                # A direction's name is a notch of roll that way.
                if bool(event.get("down", True)):
                    trackball.roll(str(event["key"]).lower())
            elif kind == "trackball" and trackball is not None:
                if "press" in event:
                    trackball.press(bool(event["press"]), time.monotonic())
                elif not trackball.roll(str(event.get("roll", "")),
                                        int(event.get("steps", NOTCH))):
                    log.warning("no such roll %r", event)
            elif kind == "key" and isinstance(keypad, TDeckKeyboard):
                # The firmware reads the keyboard by polling (ADR 0132):
                # UnitTest's keypad_read and Meshtastic's kbI2cBase loop both
                # ask 0x55 on their own clocks, and no interrupt is awaited.
                if not keypad.key_event(str(event.get("key", "")),
                                        bool(event.get("down", True))):
                    log.debug("no character for key %r", event.get("key"))
            elif kind == "text" and isinstance(keypad, TDeckKeyboard):
                # Characters, each pressed as the chord that types it on the
                # device (ADR 0127).
                keypad.type_text(str(event.get("text", "")))
            elif kind == "touch" and touch is not None and touch_int is not None:
                down = bool(event.get("down", True))
                if down:
                    touch.touch(*touch_point(int(event.get("x", 0)),
                                             int(event.get("y", 0))))
                else:
                    touch.release()
                # Recorded so a verbose bus log shows where the host's finger
                # sat among the controller's polls, which is what decides
                # whether the firmware could have seen it.
                log.debug("touch %s at %s", "down" if down else "up", touch.point)
                # A level, and the model's to state: it follows the trigger
                # mode the firmware wrote, or rests low until one is written
                # (ADR 0029). The Max's CST328 next door pulses instead.
                board.gpio.drive(touch_int, touch.int_level)
            elif kind == "serial":
                # Typed into a serial port (ADR 0156).
                serial = getattr(board, "serial_in", None)
                if serial is not None:
                    serial.write(str(event.get("port", "uart")), str(event.get("text", "")))
            else:
                log.warning("unknown input event %r", event)

    def ticker() -> None:
        period = 1.0 / TOUCH_REPORT_HZ
        while not tail._stop.is_set():
            pump()
            if on_air is not None:
                # On the ticker rather than the bus pumps: an idle guest makes
                # almost no register accesses, which is the same reason the
                # touch controller is driven from here.
                on_air.pump()
            if trackball is not None:
                trackball.tick(time.monotonic())
            publish()
            if touch is not None and touch_int is not None:
                # Idempotent: the client sends nothing for an unchanged level.
                # This is where a mode write with no finger down moves the
                # line's rest level (ADR 0029).
                board.gpio.drive(touch_int, touch.int_level)
            time.sleep(period)

    threading.Thread(target=ticker, name="input", daemon=True).start()
    tail.start()
    return tail


def max_way(server, board, outdir: Path, touch_int: int | None) -> InputTail:
    """Route host input to the Max's parts: the CST328 touch controller and
    its touch keys, and the TCA8418 keyboard.

    The touch controller waits on a GPIO interrupt rather than polling, so
    delivering a touch means both giving it something to report and producing an
    edge. The keyboard is the opposite: it is polled, and nothing listens on its
    interrupt line at all (ADR 0010).
    """
    tail = InputTail(RunFolder.at(outdir).inputs)
    # By kind on either bus: a board description may put them anywhere
    # (ADR 0184); on the Max they are 0x34 and 0x1a on i2c0.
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
