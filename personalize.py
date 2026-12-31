#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Puts your laptop's identity (serial number, LAN MAC, Windows key) from your own chip read into unlocked_bios_mod.

Usage: python3 -I personalize.py MOD.rom READ.bin [READ2.bin READ3.bin] [--out DIR]

MOD.rom is unlocked_bios_mod.rom, from the GitHub release or from build.py. It holds nobody's data. READ.bin is your
own 16 MiB chip read; give all your reads and they must be identical. ASUS keeps serial, MAC and Windows key in its
GPNV store at 0x37000-0x39FFF, which the laptop's own NVRAM driver serves to the OS, so that area is copied, plus the
two bytes at 0x20043 (SPI read mode and speed, set on the laptop's chip and blank in ASUS's update file). Nothing
else is.

Writes DIR/unlocked_bios_mod_personal.rom (default DIR: out) for a whole-chip write, and DIR/zones.txt, a flashrom
layout, when only some zones need writing on your chip (keeps your BIOS settings and fTPM). Never touches a chip.
"""
import argparse
import hashlib
import os
import shlex
import sys

SIZE = 16 << 20
SECTOR = 0x1000
EC = (0x0, 0xD000)
IDENTITY = [(0x20043, 0x20045), (0x37000, 0x3A000)]
# Written by the firmware at run time or machine data: NVRAM and its backup, PSP NV (fTPM), PSP S3 NV, token unlock,
# the APCB copy (6 bytes rewritten at boot), the APOB NV copy, core MCE data. This mod never changes them.
RUNTIME = [(0x047000, 0x0B7000), (0x220000, 0x223000), (0x2FE000, 0x2FF000), (0x379000, 0x37A000),
           (0x389000, 0x399000), (0x3A5000, 0x3A6000)]
# unlocked_bios_mod.rom as released: stock 306 plus the mod, ASUS logo, no identity (build.py rebuilds it byte for byte).
RELEASE_SHA = "23aeca3c61926f5f4f89db8785114fadde13d9fddaac0586e489699523684ce2"
# The only places the mod differs from stock 306: microcode patches, DXE volume, PEI volume.
REGIONS = {"ucode": (0x399000, 0x39C000), "dxe": (0x607000, 0xD80000), "pei": (0xD80000, SIZE)}


def load_reads(paths):
    reads = [open(p, "rb").read() for p in paths]
    for p, r in zip(paths, reads):
        if len(r) != SIZE:
            sys.exit(f"REFUSED: {p} is {len(r)} bytes, not a 16 MiB chip read.")
    if len({hashlib.sha256(r).digest() for r in reads}) != 1:
        sys.exit("REFUSED: your reads differ from each other. Fix the clip contact and read again until they match.")
    if len(reads) == 1:
        print("note: one read only. Read the chip at least twice more and pass all of them: a bad clip contact "
              "gives reads that look fine but differ.")
    return reads[0]


def personalize(mod, read):
    if read[EC[0]:EC[1]] != mod[EC[0]:EC[1]]:
        sys.exit("REFUSED: the read's EC area (0x0-0xCFFF) differs from GL702ZC BIOS 306. Not a GL702ZC, a bad read, "
                 "or an EC firmware this mod was not built for.")
    if read[0x37000:0x37004] != b"GPNV":
        sys.exit("REFUSED: no ASUS GPNV store at 0x37000 in the read, so no serial, MAC or Windows key to copy.")
    if mod[0x37000:0x3A000] != b"\xff" * 0x3000:
        sys.exit("REFUSED: the image already holds data at 0x37000. Personalize unlocked_bios_mod.rom, not an output.")
    out = bytearray(mod)
    for s, e in IDENTITY:
        out[s:e] = read[s:e]
    for s, e in IDENTITY:
        assert out[s:e] == read[s:e]
    rest = [(0, IDENTITY[0][0]), (IDENTITY[0][1], IDENTITY[1][0]), (IDENTITY[1][1], SIZE)]
    assert all(out[s:e] == mod[s:e] for s, e in rest), "changed outside the identity areas"
    return bytes(out)


def zones(mod, read):
    """Returns {name: (start, end)} to write on the chip READ came from, or None if a zone write cannot give MOD."""
    found = {}
    for name, (s, e) in REGIONS.items():
        diff = [o for o in range(s, e, SECTOR) if read[o:o + SECTOR] != mod[o:o + SECTOR]]
        if diff:
            found[name] = (diff[0], diff[-1] + SECTOR)
    after = bytearray(read)
    for s, e in found.values():
        after[s:e] = mod[s:e]
    skip = sorted(RUNTIME + IDENTITY)
    pos = 0
    for s, e in skip + [(SIZE, SIZE)]:
        if after[pos:s] != mod[pos:s]:
            return None
        pos = max(pos, e)
    return found


def q(path):
    """The path as it must be typed in the printed commands (it may hold spaces)."""
    return shlex.quote(path) if os.name != "nt" else f'"{path}"' if " " in path else path


def write_outputs(mod, reads, outdir):
    read = load_reads(reads)
    personal = personalize(mod, read)
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, "unlocked_bios_mod_personal.rom")
    open(path, "wb").write(personal)
    print(f"\n{path}\n  sha256 {hashlib.sha256(personal).hexdigest()}\n  holds YOUR serial, MAC and Windows key: "
          "do not share it.")
    z = zones(personal, read)
    layout = os.path.join(outdir, "zones.txt")
    if os.path.exists(layout):
        os.remove(layout)
    print("\nWhole chip (BIOS settings reset to defaults, fTPM starts empty: suspend BitLocker first):")
    print(f"  flashrom -p <programmer> -w {q(path)}")
    if z is None:
        print("\nZones only: NOT possible. Your chip is not on BIOS 306 (or holds something else), so writing only "
              "some zones would leave a mix. Write the whole chip.")
    elif not z:
        print("\nYour chip already holds exactly this image. Nothing to write.")
    else:
        with open(layout, "w") as f:
            for name, (s, e) in z.items():
                f.write(f"{s:08x}:{e - 1:08x} {name}\n")
        inc = " ".join(f"-i {n}" for n in z)
        print("\nZones only (recommended: keeps your BIOS settings, fTPM and everything else):")
        for name, (s, e) in z.items():
            print(f"  {name:5} {s:#09x}-{e - 1:#09x}  sha256 {hashlib.sha256(personal[s:e]).hexdigest()}")
        print(f"  flashrom -p <programmer> -l {q(layout)} {inc} -w {q(path)}")
    print("\nAfter writing, read the chip back and check it (any time, before or after booting):")
    print("  flashrom -p <programmer> -r readback.bin")
    verify = os.path.join(os.path.dirname(os.path.abspath(__file__)), "verify.py")
    print(f"  python3 -I {'verify.py' if os.path.abspath('verify.py') == verify else q(verify)} {q(path)} readback.bin")


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("mod_rom")
    a.add_argument("reads", nargs="+")
    a.add_argument("--out", default="out")
    args = a.parse_args()
    mod = open(args.mod_rom, "rb").read()
    if len(mod) != SIZE:
        sys.exit(f"REFUSED: {args.mod_rom} is not a 16 MiB image.")
    if mod[0x607028:0x60702C] != b"_FVH" or mod[0xD80028:0xD8002C] != b"_FVH":
        sys.exit(f"REFUSED: {args.mod_rom} does not have BIOS 306's layout. For the experimental image use "
                 "experimental/personalize.py.")
    if hashlib.sha256(mod).hexdigest() != RELEASE_SHA:
        print("note: not the released unlocked_bios_mod.rom (a build with your own logo is fine).")
    write_outputs(mod, args.reads, args.out)
