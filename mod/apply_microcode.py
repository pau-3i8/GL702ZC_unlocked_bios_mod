#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Replaces Zen 1 microcode patches in place with the ones from an official ASUS BIOS.

Usage: python3 -I apply_microcode.py BASE.rom DONOR.rom OUT.rom
Sizes and offsets stay identical, so the PSP directories need no change. Never writes to a chip.
"""
import hashlib
import struct
import sys

SIZE = 0xC80
# Slot in BASE -> (patch expected there, processor_rev_id). Replacements are looked up in DONOR by rev id.
SLOTS = {0x399000: (0x08001207, 0x8012), 0x399D00: (0x08001137, 0x8011), 0x39AA00: (0x0800100B, 0x8010)}
# The only accepted replacements: the patches in ASUS ROG STRIX B350-F 6254, by SHA-256. Anything else (for example
# CPUMicrocodes' 0x08001279, which no official BIOS we hold carries) is refused.
PINNED = {0x8012: (0x08001250, "c00b6b19fd5c3960d5c3574654e4d1aaa8f71fa86a603ee327398e5330f84919"),
          0x8011: (0x08001139, "c4215a75ec44a9bc34b31ab73e23f123564ae2453482c95b98f15c5ec8f9a464"),
          0x8010: (0x0800100C, "7bff0c2e7f9ea81f0f5e1f943e51ed962edb221e827a733c6618b4ffb93b148d")}


def find_patches(rom):
    """Returns {processor_rev_id: patch bytes} for Zen 1 patches stored on 256-byte boundaries."""
    found = {}
    for off in range(0, len(rom) - SIZE, 0x100):
        pid = struct.unpack_from("<I", rom, off + 4)[0]
        rev = struct.unpack_from("<H", rom, off + 24)[0]
        if pid >> 16 == 0x0800 and rev in (0x8000, 0x8010, 0x8011, 0x8012):
            if rev in found and found[rev] != bytes(rom[off:off + SIZE]):
                raise ValueError(f"two different patches for rev {rev:#x}")
            found[rev] = bytes(rom[off:off + SIZE])
    return found


def main(base, donor, out):
    rom = bytearray(open(base, "rb").read())
    assert len(rom) == 16 * 1024 * 1024, "expected a 16 MiB image"
    patches = find_patches(open(donor, "rb").read())
    for off, (old, rev) in SLOTS.items():
        have = struct.unpack_from("<I", rom, off + 4)[0], struct.unpack_from("<H", rom, off + 24)[0]
        assert have == (old, rev), f"unexpected patch at {off:#x}: {have}"
        new = patches[rev]
        new_id = struct.unpack_from("<I", new, 4)[0]
        assert new_id > old, f"donor patch {new_id:#x} is not newer than {old:#x}"
        assert (new_id, hashlib.sha256(new).hexdigest()) == PINNED[rev], f"donor patch {new_id:#x} for rev {rev:#x} is not the pinned 6254 one"
        rom[off:off + SIZE] = new
        print(f"{off:#x}: rev {rev:#06x} {old:#010x} -> {new_id:#010x}")
    open(out, "wb").write(rom)
    print("sha256", hashlib.sha256(rom).hexdigest(), out)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3])
