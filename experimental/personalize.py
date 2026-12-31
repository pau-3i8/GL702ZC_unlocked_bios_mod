#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Puts an owner's identity (serial, LAN MAC, Windows key) from their own GL702ZC chip read into the experimental image.

Usage: python3 -I experimental/personalize.py READ.bin EXPERIMENTAL.rom OUT.rom

READ.bin is the owner's 16 MiB chip read (three identical reads first). EXPERIMENTAL.rom is the published unlocked_bios_mod_experimental.rom, which holds
nobody's data. On the laptop, ASUS keeps these in its GPNV store at 0x37000-0x39FFF; the laptop's NVRAM driver serves
the records as variables of GUID 91B89306 (CNFG holds the MAC, MFG0, OA30 the Windows key, Col1). The donor's NVRAM
driver does not read GPNV, so this copies the GPNV area (free in the experimental image) and appends those variables to the
experimental image's NVRAM store, where AsusSmbios and OemActivation look them up. Everything else stays the experimental image's: Setup
settings and the fTPM start fresh (a BitLocker or Windows Hello key bound to the old fTPM is lost).
Write the whole OUT.rom to the chip. Never touches a chip: flashing is done by hand with a programmer.
"""
import hashlib
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from nvar import append, parse, store_at  # noqa: E402

SIZE = 16 << 20
GPNV = (0x37000, 0x3A000)
ASUS_GUID = uuid.UUID("91B89306-5BAC-4AE0-AAB3-207EC12E989B")
READ_STORE, IMAGE_STORE = 0x47078, 0x40078  # NVAR store FFS of the laptop's NVRAM volume, and of the donor's
EC = (0x0, 0xD000)


def main(read_path, image_path, out_path):
    rd, hy = open(read_path, "rb").read(), open(image_path, "rb").read()
    assert len(rd) == SIZE and len(hy) == SIZE, "expected two 16 MiB files"
    if rd[EC[0]:EC[1]] != hy[EC[0]:EC[1]]:
        sys.exit("REFUSED: the read's EC area differs from the GL702ZC one in the experimental image. Not a GL702ZC, or a bad read.")
    if rd[GPNV[0]:GPNV[0] + 4] != b"GPNV":
        sys.exit("REFUSED: no ASUS GPNV store at 0x37000 in the read.")
    if hy[GPNV[0]:GPNV[1]] != b"\xff" * (GPNV[1] - GPNV[0]):
        sys.exit("REFUSED: the experimental image already has data at 0x37000. Personalize the published file, not an output.")
    src = {n: (a, d) for (g, n), (a, d, _) in parse(rd, *store_at(rd, READ_STORE)).items() if g == ASUS_GUID}
    if "CNFG" not in src or "MFG0" not in src:
        sys.exit(f"REFUSED: the read's NVRAM lacks CNFG/MFG0 (found {sorted(src)}). Boot the laptop once on its own BIOS, then read again.")
    hs, he = store_at(hy, IMAGE_STORE)
    if any(g == ASUS_GUID for g, n in parse(hy, hs, he)):
        sys.exit("REFUSED: the experimental image's NVRAM already holds ASUS identity variables.")
    out = bytearray(hy)
    out[GPNV[0]:GPNV[1]] = rd[GPNV[0]:GPNV[1]]
    for name, (attr, data) in sorted(src.items()):
        at = append(out, hs, he, ASUS_GUID, name, data, attr & 0x01)
        print(f"NVRAM: {name} ({len(data)} bytes) at {at:#x}")
    # Self-check: the variables read back identical, and nothing else changed.
    back = {n: d for (g, n), (a, d, _) in parse(out, hs, he).items() if g == ASUS_GUID}
    assert back == {n: d for n, (a, d) in src.items()}, "variables do not read back"
    changed = [i for i in range(0, SIZE, 0x1000) if out[i:i + 0x1000] != hy[i:i + 0x1000]]
    assert all(GPNV[0] <= i < GPNV[1] or hs - 0x78 <= i < he for i in changed), "changed outside GPNV and the NVRAM store"
    open(out_path, "wb").write(out)
    print("sha256", hashlib.sha256(out).hexdigest(), out_path)
    print("Write the whole file to the chip (0x000000-0xFFFFFF).")


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
