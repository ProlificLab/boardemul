# SPDX-FileCopyrightText: 2026 Prolific Lab
# SPDX-License-Identifier: Apache-2.0
"""Board descriptions (ADR 0184): read strictly, and the two BoardEmul ships
build what those boards are, part by part (ADR 0193)."""

from pathlib import Path

import pytest

from emu import described
from emu.described import DescriptionError, parse

TDECK = Path(described.__file__).parent / "boards" / "tdeck.toml"

def refused(text: str) -> str:
    with pytest.raises(DescriptionError) as caught:
        parse(text, where="b.toml")
    return str(caught.value)


def test_the_tdeck_description_reads():
    desc = described.load(TDECK)
    assert desc.name == "T-Deck (described)"
    assert [p.part for p in desc.spi] == ["st7789", "sx1262", "sdcard"]
    assert desc.spi[1].pins == {"cs": 9, "busy": 13, "reset": 17, "irq": 45}
    assert [(p.part, p.address) for p in desc.i2c[0]] == [
        ("gt911", 0x5D), ("tdeck-keyboard", 0x55), ("es7210", 0x40)]
    assert desc.i2c[1] == []
    assert desc.uart[1].part == "l76k"
    assert desc.screen().part == "st7789"
    assert desc.source.startswith("# SPDX")


def test_a_minimal_board_is_a_name():
    desc = parse('name = "bare"')
    assert desc.parts() == [] and desc.screen() is None


@pytest.mark.parametrize("text, says", [
    ('chip = "esp32s3"', "`name` is required"),
    ('name = "x"\nchip = "esp32c3"', "esp32s3 only"),
    ('name = "x"\ncolour = 1', "'colour'"),
    ('name = "x"\n[[spi2.parts]]\npart = "ili9341"\ncs = 1', "not in the catalogue"),
    ('name = "x"\n[[spi2.parts]]\npart = "sdcard"', "needs `cs`"),
    ('name = "x"\n[[spi2.parts]]\npart = "sdcard"\ncs = 49', "from 0 to 48"),
    ('name = "x"\n[[spi2.parts]]\npart = "sdcard"\ncs = 4\nbusy = 5', "'busy'"),
    ('name = "x"\n[[spi2.parts]]\npart = "sdcard"\ncs = 4\n'
     '[[spi2.parts]]\npart = "sx1262"\ncs = 4', "GPIO 4 is both"),
    ('name = "x"\n[[spi2.parts]]\npart = "st7789"\ncs = 4', "needs spi2's `dc`"),
    ('name = "x"\n[[i2c0.parts]]\npart = "sdcard"\ncs = 4', "goes on spi2, not i2c"),
    ('name = "x"\n[[i2c1.parts]]\npart = "gt911"\n'
     '[[i2c1.parts]]\npart = "es7210"\naddress = 0x5d', "both at 0x5d"),
    ('name = "x"\n[[i2c0.parts]]\npart = "es7210"\naddress = 0x80', "7-bit"),
    ('name = "x"\n[[spi2.parts]]\npart = "sdcard"\ncs = 4\nsize_mb = 0', "positive int"),
    ('name = "x"\n[uart1]\npart = "gt911"', "goes on i2c, not uart"),
    ('name = "x"\n' + "".join(f'[[spi2.parts]]\npart = "sdcard"\ncs = {n}\n'
                              for n in range(4)), "3 selects"),
    ('name = [', "not TOML"),
])
def test_a_wrong_description_is_refused_and_says_why(text, says):
    message = refused(text)
    assert message.startswith("b.toml: ")
    assert says in message


def _options(spec: str) -> tuple[str, frozenset[str]]:
    kind, _, rest = spec.partition(",")
    return kind, frozenset(o for o in rest.split(",") if not o.startswith(
        ("socket=", "report=", "frames=")))


# The chip's devices and windows, the same on every board (ADR 0184,
# decision 3; ADR 0193).
CHIP_DEVICES = [
    ("esp-i2c-master", "base=0x60013000,irq=42,name=i2c0"),
    ("esp-i2c-master", "base=0x60027000,irq=43,name=i2c1"),
    ("esp-i2s-master", "base=0x6000f000,name=i2s0,periph=3"),
    ("esp-i2s-master", "base=0x6002d000,name=i2s1,periph=4"),
    ("esp-wifi-mac", "base=0x60033000,irq=0"),
    ("esp-ble-core", "base=0x60031000,irq=8"),
]
CHIP_REGIONS = [
    ("wifi_mac3", "TraceRegion"), ("wifi_mac4", "TraceRegion"), ("bt", "TraceRegion"),
    ("fe", "PhyGates"), ("nrx", "TraceRegion"), ("bb", "TraceRegion"),
    ("ledc", "Ledc"), ("lcd_cam", "TraceRegion"), ("uhci", "TraceRegion"),
    ("pcnt", "TraceRegion"), ("spi0", "TraceRegion"), ("spi3", "TraceRegion"),
    ("radio_unknown", "PhyGates"), ("sens", "SarAdc"), ("bt_em", "TraceRegion"),
    ("bt_unknown", "TraceRegion"),
]

# What each shipped board is: its GPIO block's reported pins, SPI2's selects
# and lines, the part on each select and address, and its serial parts. The
# T-Deck's pins are the vendor's examples/UnitTest/utilities.h; the Max's are
# lib/TDeckMaxBoard/src/TDeckMaxBoard.h, the card's select read off the
# firmware (ADR 0043) and the radio's confirmed by the factory image (ADR 0102).
SHIPPED = {
    "tdeck": {
        "gpio": "base=0x60004000,irq=16,report_pins=0x40000000000",   # backlight, 42
        "spi": "base=0x60024000,busy1_gpio=13,cs1_gpio=9,cs2_gpio=39,cs_gpio=12,"
               "dc_gpio=11,irq1_gpio=45,miso=off,miso_mask=6,name=spi2,reset1_gpio=17",
        "selects": {0: "St7789Panel", 1: "Sx1262", 2: "SdCard"},
        "i2c0": {0x5D: "GT911", 0x55: "TDeckKeyboard", 0x40: "Es7210"},
        "serials": [],          # the L76K only with --gps (ADR 0052)
        "held_high": [],
    },
    "tdeck-max": {
        "gpio": "base=0x60004000,irq=16,report_pins=0x0",
        "spi": "base=0x60024000,busy1_gpio=6,cs1_gpio=3,cs2_gpio=8,cs_gpio=34,"
               "dc_gpio=35,irq1_gpio=5,miso=off,miso_mask=6,name=spi2,reset1_gpio=4",
        "selects": {0: "EPaperPanel", 1: "Sx1262", 2: "SdCard"},
        "i2c0": {0x18: "ES8311", 0x1A: "CST328", 0x20: "XL9555", 0x28: "BHI260AP",
                 0x34: "TCA8418", 0x55: "BQ27220", 0x5A: "DRV2605", 0x6A: "SY6970"},
        "serials": ["modem.sock", "gps.sock"],     # modem on uart1, u-blox on uart2
        "held_high": [37],                         # the e-paper's BUSY rests high
    },
}


def _serials(board) -> list[str]:
    args = board.qemu_args()
    return [Path(args[i + 1].removeprefix("unix:")).name
            for i, a in enumerate(args) if a == "-serial"]


@pytest.mark.parametrize("name", sorted(SHIPPED))
def test_a_shipped_board_builds_what_the_board_is(name, tmp_path, monkeypatch):
    # The wiring is compared, not the transport: name the channels by path
    # on every host (ADR 0190).
    from emu import channel
    monkeypatch.setattr(channel, "unix_sockets", lambda: True)
    want = SHIPPED[name]
    board = described.module(described.named(name)).build(tmp_path / name)
    try:
        expected = [("esp-gpio-block", want["gpio"]), ("esp-spi-master", want["spi"])]
        expected += CHIP_DEVICES
        assert sorted(map(_options, board.devices)) == \
            sorted(_options(f"{kind},{opts}") for kind, opts in expected)
        assert {s: type(d).__name__ for s, d in board.spi.devices.items()} == want["selects"]
        assert {a: type(d).__name__ for a, d in board.i2c0.devices.items()} == want["i2c0"]
        assert board.i2c1.devices == {}
        assert [(r.name, type(r).__name__) for r in board.regions] == CHIP_REGIONS
        assert _serials(board) == want["serials"]
        assert board.held_high == want["held_high"]
        assert board.not_wired() == []
    finally:
        for link in (board.gpio, board.spi, board.i2c0, board.i2c1, board.gps,
                     board.modem, getattr(board, "reports", None), board.clock,
                     board.usb_otg):
            stop = getattr(link, "stop", None) or getattr(link, "close", None)
            if stop:
                try:
                    stop()
                except Exception:
                    pass


def test_a_board_is_named_or_described():
    assert described.named("tdeck").name == "T-Deck (described)"
    with pytest.raises(DescriptionError, match="tdeck-max, tdeck"):
        described.named("tdeck-plus")


def test_a_board_has_one_satellite_receiver():
    assert "two satellite receivers" in refused(
        'name = "x"\n[uart1]\npart = "l76k"\n[uart2]\npart = "ublox-m10"')


def test_a_device_keeps_its_description(tmp_path, monkeypatch):
    """The folder holds the text as board.toml and the card the description
    wires, at its size (ADR 0184, decision 6)."""
    from emu import device as device_folder, run

    def build(firmware, outdir, mac, overlays):
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "flash.bin").write_bytes(b"f")
        (outdir / "efuse.bin").write_bytes(b"e")
        return outdir / "flash.bin", outdir / "efuse.bin"

    monkeypatch.setattr(run, "build_images", build)
    firmware = tmp_path / "fw.bin"
    firmware.write_bytes(b"\xe9" + bytes(31))
    text = ('name = "logger"\n[spi2]\n[[spi2.parts]]\npart = "sdcard"\n'
            'cs = 10\nsize_mb = 8\n')
    device = device_folder.create(tmp_path / "devices", "l1", firmware,
                                  description=parse(text))
    assert device.board == "logger"
    assert device.board_file.read_text() == text
    assert device_folder.card_bytes(device) == 8 * 1024 * 1024
    assert len(device.sdcard.read_bytes()) == 8 * 1024 * 1024
    loaded = device_folder.load(device.root)
    assert loaded.description().spi[0].options == {"size_mb": 8}

    plain = device_folder.create(tmp_path / "devices", "p1", firmware, board="tdeck")
    assert plain.description() is None

    # A clone is the same board; and a device goes as any device goes, its
    # description with it.
    twin = device_folder.clone(loaded, "l2")
    assert twin.description().name == "logger"
    device_folder.remove(loaded)
    assert not device.root.exists()


def test_the_library_sends_a_description_by_its_path(tmp_path):
    from boardemul.lab import LabError, _board

    path = tmp_path / "mine.toml"
    path.write_text('name = "mine"')
    assert _board(path) == {"board_description": 'name = "mine"'}
    assert _board(str(path)) == {"board_description": 'name = "mine"'}
    assert _board("tdeck") == {"board": "tdeck"}
    with pytest.raises(LabError):
        _board(tmp_path / "absent.toml")
