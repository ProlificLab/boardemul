# ADR 0193 — Every board is a description

**Status:** Accepted — 2026-12-03. Completes ADR 0184; architecture review
track 3 (2026-12-02).

## Context

ADR 0184 wrote both boards as descriptions (`emu/boards/tdeck.toml`,
`emu/boards/tdeck-max.toml`) and kept the hand-written modules,
`emu/board_tdeck.py` and `emu/board.py`, "until the modules can be
retired", with a test holding each description to its module part by part.
Since then every change to a board has had to be made twice, and the two
modules also carried what is not a board at all: the ESP32-S3's addresses,
interrupts and windows, the region classes, the `Board` class and the two
ways host input reaches the parts.

An inventory of what the hand-written path does that the described one
does not found four differences that a person sees or the guest sees:

1. The described Max takes the T-Deck's chip windows (ADR 0184 decision 3):
   three more, `bt`, `bt_unknown` and `bt_em`, and a GPIO report channel.
2. The hand-written T-Deck drives GPIO 37 high at power-on: the Max's
   e-paper BUSY line, set by the `Board.start()` both modules share. Nothing
   on the T-Deck is wired there.
3. `BOARDEMUL_I2C`, a bring-up knob filtering the Max's I2C parts by
   address, exists only in the hand-written Max.
4. Only a described board reports what the firmware asked for and nobody
   answered ("not wired", ADR 0184 decision 5).

## Decision

1. **`tdeck` and `tdeck-max` name descriptions.** `run.py` builds every
   board through `described.module()`; a board name is the description
   `emu/boards/NAME.toml`. A device folder keeps its short name as `board`
   (the page's faces and titles key on it).
2. **The chip is one module, `emu/chip.py`**: the ESP32-S3's peripheral
   bases and interrupts, the windows nothing models, `TraceRegion`,
   `PhyGates`, and what goes behind each window.
3. **Host input is one module, `emu/board_input.py`**, with the two ways the
   catalogue's parts take it: the T-Deck's (GT911, keyboard, trackball,
   backlight state) and the Max's (CST328 pulses, TCA8418 keys held on the
   guest's clock).
4. **The four differences go the description's way**, decided 2026-12-03:
   the Max takes the chip's windows, once its WiFi, mesh and Bluetooth slow
   tests pass on the description; GPIO 37 is no longer driven on the T-Deck;
   `BOARDEMUL_I2C` is dropped (a description without the part does the same,
   readably); "not wired" is reported for every board.
5. **The modules go**: `emu/board.py`, `emu/board_tdeck.py` and
   `tdeck_max_devices()`. The test that compared descriptions to modules
   holds each description to the devices, regions and parts it must build,
   written as data.

## Consequences

**Good**

- A board changes in one place, and the boards BoardEmul ships are built
  the way its users' boards are: what is tested is what users run.
- The chip and the input routing are named for what they are.

**Costs, accepted**

- The Max's guest sees three more windows that read back what was written,
  where it saw the catch-all; ADR 0165 is why this waits on its slow tests.
- A T-Deck run's summary gains a "not wired" line (the GT911's other
  address, 0x14, which the firmware probes).
