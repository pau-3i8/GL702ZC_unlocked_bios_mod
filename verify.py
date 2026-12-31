#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Checks a chip read-back against the image you wrote, after a zones-only or a whole-chip write.

Usage: python3 -I verify.py IMAGE.rom READBACK.bin

A read-back never has the same SHA-256 as the image once the laptop has booted, and after a zones-only write the
rest of the chip is still yours: the firmware keeps rewriting NVRAM (settings), the fTPM, the APCB copy and the
memory-training data. So this compares everything except those areas, and lists them apart. Exit code 0 = good.
For the experimental image (another flash layout) only an identical read-back, taken before the first boot, counts.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from personalize import RUNTIME, SIZE  # noqa: E402

NAMES = {0x047000: "NVRAM, NVRAM backup and fTPM", 0x220000: "PSP S3 data", 0x2FE000: "token unlock",
         0x379000: "APCB copy", 0x389000: "APOB (memory training data)", 0x3A5000: "core MCE data"}
AREAS = [(0x000000, 0x00D000, "EC firmware"), (0x399000, 0x39C000, "microcode"), (0x607000, 0xD80000, "DXE volume"),
         (0xD80000, SIZE, "PEI volume")]


def where(off):
    return next((n for a, b, n in AREAS if a <= off < b), "other")


def main(image_path, readback_path):
    img, rb = open(image_path, "rb").read(), open(readback_path, "rb").read()
    if len(img) != SIZE or len(rb) != SIZE:
        sys.exit("both files must be 16 MiB")
    if img == rb:
        print("IDENTICAL: the chip holds exactly the image.")
        return 0
    if img[0x607028:0x60702C] != b"_FVH":  # the run-time areas below are those of BIOS 306's layout
        print("BAD: not identical, and the image does not have BIOS 306's layout (the experimental image?), so only "
              "an identical read-back counts. Write it again before booting.")
        return 1
    runtime = [s for s, e in RUNTIME if img[s:e] != rb[s:e]]
    bad = [o for o in range(0, SIZE, 0x1000) if img[o:o + 0x1000] != rb[o:o + 0x1000]
           and not any(s <= o < e for s, e in RUNTIME)]
    for s in runtime:
        print(f"differs, expected: {s:#09x} {NAMES[s]} (written by the firmware, or your own data after a zones write)")
    if bad:
        runs = []
        for o in bad:
            if runs and runs[-1][1] == o:
                runs[-1][1] = o + 0x1000
            else:
                runs.append([o, o + 0x1000])
        for s, e in runs:
            print(f"MISMATCH: {s:#09x}-{e - 1:#09x} ({where(s)})")
        print("BAD: the chip does not hold the image. Write it again (or write your backup back) before booting.")
        return 1
    print("GOOD: everything outside those areas matches the image.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
