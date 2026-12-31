#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Builds unlocked_bios_mod from ASUS's stock GL702ZC BIOS 306 and puts your identity into it, in one command.

Usage: python3 -I build.py READ.bin [READ2.bin READ3.bin] [--stock FILE] [--out DIR]

READ.bin is your own 16 MiB chip read (pass all your reads; they must be identical). It is only used for your
serial number, LAN MAC and Windows key (plus the two SPI mode bytes at 0x20043), and to work out which
zones your chip needs. --stock is ASUS's
GL702ZCAS306.zip, the GL702ZC-AS.306 inside it, or that file without its capsule header; the default is the zip
setup.sh downloads. One picture or animation in logo/ becomes the boot logo (settings in logo/settings.py); with
none, ASUS's logo stays. Run setup.sh once first. Never touches a chip: you write the result with a programmer.

Outputs in DIR (default out): unlocked_bios_mod.rom (nobody's data), unlocked_bios_mod_personal.rom (yours) and,
when your chip allows it, zones.txt for a zones-only write.
"""
import argparse
import glob
import hashlib
import os
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.path.insert(0, f"{ROOT}/mod")
from personalize import REGIONS, RELEASE_SHA, SIZE, write_outputs  # noqa: E402
from canon import check_build, digest  # noqa: E402

TOOLS = f"{ROOT}/tools"
STOCK_ZIP = f"{TOOLS}/GL702ZCAS306.zip"
DONOR_ZIP = f"{TOOLS}/ROG-STRIX-B350-F-GAMING-ASUS-6254.zip"  # source of the newer Zen 1 microcode
# GL702ZC-AS.306 without its capsule header.
STOCK_306_SHA = "9f8d3d48bf8f1ef9c3f1098e47ad992532541452aa2d1b9b564b548db7556bd5"
REBAR = f"{ROOT}/third_party/ReBarUEFI/ReBarDxe.ffs"
REBAR_SHA = "ce45bd4beebbc61a1b4f4ce89e79c2e25a0deda8530783e3a87c991eb2033a0d"  # xCuri0/ReBarUEFI release 0.3
# Our drivers as tested on the laptop; built from src/ (README, "Drivers").
DRIVERS = {"BadRamDxe.efi": "1c7637192416a77961950c8a2c9d184728884641da7bc859bde062a90ebb9a3f",
           "LinkRetrainDxe.efi": "7b6ea0975830463a2ec66f9175640de8db80afdc8fff5940822f9d7dafd843d5"}
LR_GUID = "30E51B01-1A9C-47B0-82F0-2B74DCAA444D"
# canon.py digest of the release: the same firmware, however its LZMA sections are compressed.
RELEASE_CONTENT = "83e78cff6b68ebffdb526fc0e3cd4b23e4ee472c76cc98e34b8059e6836bac0c"
LOGO_DEFAULTS = {"FPS": 10, "COLORS": 16, "BOX": (328, 281), "DITHER": "bayer", "MAX_KB": 800}
LOGO_SKIP = {"settings.py", "__pycache__"}
DXE_START, DXE_LEN = 0x607000, 0x779000


def load_capsule(path, name):
    """Returns the 16 MiB flash image from an ASUS zip, an ASUS capsule, or a bare image."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            big = [i for i in z.infolist() if SIZE <= i.file_size <= SIZE + 0x10000]
            if len(big) != 1:
                sys.exit(f"REFUSED: {path} does not hold exactly one BIOS file.")
            data = z.read(big[0])
    else:
        data = open(path, "rb").read()
    if not SIZE <= len(data) <= SIZE + 0x10000:
        sys.exit(f"REFUSED: {path} is not {name}.")
    rom = data[-SIZE:]
    if rom[0x20000:0x20004] != b"\xaa\x55\xaa\x55":
        sys.exit(f"REFUSED: {path} is not {name} (no AMD firmware table at 0x20000).")
    return rom


def check(path, sha, what, shown=None):
    got = hashlib.sha256(open(path, "rb").read()).hexdigest()
    if got != sha:
        sys.exit(f"REFUSED: {shown or path} is not {what} (sha256 {got[:16]}...).")


def find_logo():
    files = [f for f in sorted(glob.glob(f"{glob.escape(ROOT)}/logo/*")) if os.path.basename(f) not in LOGO_SKIP]
    if len(files) > 1:
        sys.exit(f"REFUSED: more than one file in logo/: {[os.path.basename(f) for f in files]}. Leave one.")
    return files[0] if files else None


def run(*cmd):
    subprocess.run([sys.executable, "-I", *cmd], check=True, cwd=ROOT, stdout=subprocess.DEVNULL)


def build(stock, donor, tmp, gif=None):
    """stock 306 -> menus, tab names, BadRamDxe, ReBarDxe, LinkRetrainDxe, [logo] -> microcode -> MMIO window."""
    sys.path.insert(0, f"{ROOT}/mod")
    from build_rom import make_driver_ffs
    lr_dir = tempfile.mkdtemp(dir=tmp)
    make_driver_ffs(lr_dir, "LinkRetrainDxe", LR_GUID)  # raw GenFfs output: --add-ffs sets the file state itself
    logo = ["--logo", gif] if gif else []
    run("mod/build_rom.py", stock, f"{tmp}/a.rom", "--unlock", "--add-ffs", REBAR, f"{lr_dir}/driver.ffs", *logo)
    run("mod/apply_microcode.py", f"{tmp}/a.rom", donor, f"{tmp}/b.rom")
    run("mod/raise_mmio.py", f"{tmp}/b.rom", f"{tmp}/c.rom")
    rom = open(f"{tmp}/c.rom", "rb").read()
    base = open(stock, "rb").read()
    for o in range(0, SIZE, 0x1000):
        if rom[o:o + 0x1000] != base[o:o + 0x1000]:
            assert any(s <= o < e for s, e in REGIONS.values()), f"changed outside the mod's regions at {o:#x}"
    return rom


def dxe_free(rom):
    return DXE_LEN - len(rom[DXE_START:DXE_START + DXE_LEN].rstrip(b"\xff"))


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("reads", nargs="+", help="your chip read(s)")
    a.add_argument("--stock", default=STOCK_ZIP, help="ASUS GL702ZCAS306.zip, GL702ZC-AS.306, or the bare image")
    a.add_argument("--out", default="out")
    args = a.parse_args()

    for path in (args.stock, DONOR_ZIP, f"{TOOLS}/edk2/BaseTools/Source/C/bin/LzmaCompress"):
        if not os.path.exists(path):
            sys.exit(f"missing {path}: run ./setup.sh first (or pass --stock).")
    check(REBAR, REBAR_SHA, "ReBarDxe 0.3")
    for name, sha in DRIVERS.items():
        check(f"{ROOT}/drivers/{name}", sha, f"the tested {name}")
    gif_src = find_logo()

    os.makedirs(args.out, exist_ok=True)
    # Absolute: run() works in ROOT, and before Python 3.12 mkdtemp returns a relative path for a relative dir.
    with tempfile.TemporaryDirectory(dir=os.path.abspath(args.out)) as tmp:
        stock = f"{tmp}/stock306.rom"
        open(stock, "wb").write(load_capsule(args.stock, "GL702ZC BIOS 306"))
        check(stock, STOCK_306_SHA, "ASUS GL702ZC BIOS 306", args.stock)
        donor = f"{tmp}/donor.rom"
        open(donor, "wb").write(load_capsule(DONOR_ZIP, "ASUS ROG STRIX B350-F GAMING BIOS 6254"))

        print("building unlocked_bios_mod (about a minute)...")
        mod = build(stock, donor, tmp)
        check_build(mod, RELEASE_SHA, RELEASE_CONTENT, "unlocked_bios_mod.rom")
        open(os.path.join(args.out, "unlocked_bios_mod.rom"), "wb").write(mod)

        if gif_src:
            sys.path.insert(0, f"{ROOT}/logo")
            import settings
            changed = {k: getattr(settings, k) for k, v in LOGO_DEFAULTS.items() if getattr(settings, k) != v}
            if changed:
                print(f"WARNING: logo/settings.py differs from the tested defaults {LOGO_DEFAULTS}: {changed}. "
                      "A bigger GIF may not fit, and a long one is cut short when POST ends.")
            from make_logo import make
            gif = f"{tmp}/logo.gif"
            w, h, n = make(gif_src, gif)
            size, free = os.path.getsize(gif), dxe_free(mod)
            print(f"logo: {os.path.basename(gif_src)} -> {w}x{h}, {n} frames, {size} bytes")
            if size > settings.MAX_KB * 1024:
                sys.exit(f"STOP: the logo GIF is {size // 1024} KB, over MAX_KB = {settings.MAX_KB} in "
                         "logo/settings.py. Use a shorter animation or a smaller one, or lower COLORS, FPS or BOX.")
            # The GIF replaces ASUS's 120 KB BMP; GIF data barely compresses, so it needs about its own size.
            if size + 0x10000 > free:
                sys.exit(f"STOP: the logo GIF is {size} bytes and the DXE volume has about {free} bytes free. "
                         "Lower COLORS, FPS or BOX in logo/settings.py, or use a shorter animation.")
            mod = build(stock, donor, tmp, gif)
            problems = digest(mod)[1]
            if problems:
                sys.exit(f"STOP: the image with the logo has broken structures: {'; '.join(problems[:5])}.")
            print(f"with logo: {dxe_free(mod)} bytes left in the DXE volume")
            open(os.path.join(args.out, "unlocked_bios_mod.rom"), "wb").write(mod)

    write_outputs(mod, args.reads, args.out)


if __name__ == "__main__":
    main()
