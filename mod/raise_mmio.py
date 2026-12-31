#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Raises the CPU HOB's memory-space size in AMI's NbPei from 37 bits (128 GB) to 39 bits (512 GB).

Gap filler: no community tool edits this HOB. NbPei builds the EFI_HOB_TYPE_CPU with SizeOfMemorySpace = 0x25,
so the DXE GCD map, and with it the PCI window above 4 GB, ends at 128 GB. The data fabric routes MMIO from
top of RAM to 0xFCFFFFFFFF (D18F0x230, read on the laptop 2026-12-29); 0xFD00000000-0xFFFFFFFFFF is the
HyperTransport hole, so 40 bits would let the top-down PCI allocator place BARs there. 39 bits stays below it.

Usage: python3 -I raise_mmio.py IN.rom OUT.rom
Changes one byte in the PEI volume (sector 0xD90000-0xD90FFF on stock 306). NbPei's FFS has no data checksum
(attributes 0), so nothing else changes. Never writes to a chip; flashing is done by hand with an ISP programmer.
"""
import hashlib
import sys
import uuid

NBPEI_GUID = uuid.UUID("79AA6086-035A-4AD9-A89A-A6D5AA27F0E2").bytes_le
# CreateHob(type 6, length 0x10) result: mov byte [eax+8], 0x25 ; mov eax,[ebp-8] ; mov byte [eax+9], 0x10
OLD = bytes.fromhex("c64008258b45f8c6400910")
NEW_BITS = 0x27


def patch(rom):
    rom = bytearray(rom)
    assert len(rom) == 16 * 1024 * 1024, "expected a 16 MiB image"
    ffs = rom.find(NBPEI_GUID, 0xD80000)
    assert ffs > 0 and rom.find(NBPEI_GUID, ffs + 1) < 0, "NbPei FFS not found once in the PEI volume"
    assert rom[ffs + 19] == 0 and rom[ffs + 16 + 1] == 0xAA, "NbPei FFS carries a data checksum; patch would need it fixed"
    size = int.from_bytes(rom[ffs + 20:ffs + 23], "little")
    body = bytes(rom[ffs:ffs + size])
    assert body.count(OLD) == 1, "CPU HOB code not found exactly once (already patched, or not stock 306)"
    at = ffs + body.find(OLD) + 3
    rom[at] = NEW_BITS
    return bytes(rom), at


def _selftest():
    rom = bytearray(b"\xff" * (16 * 1024 * 1024))
    ffs = 0xD90558
    rom[ffs:ffs + 16] = NBPEI_GUID
    rom[ffs + 16:ffs + 24] = b"\x3e\xaa\x06\x00\xce\x05\x00\xf8"
    rom[ffs + 0x18b:ffs + 0x18b + len(OLD)] = OLD
    out, at = patch(bytes(rom))
    assert out[at] == NEW_BITS and sum(a != b for a, b in zip(out, rom)) == 1
    try:
        patch(out)
        raise SystemExit("patched twice")
    except AssertionError:
        pass


if __name__ == "__main__":
    _selftest()
    src = open(sys.argv[1], "rb").read()
    out, at = patch(src)
    open(sys.argv[2], "wb").write(out)
    sector = at & ~0xFFF
    print(f"byte {at:#x}: 0x25 -> {NEW_BITS:#x}; write {sector:#09x}-{sector + 0xFFF:#09x} (PEI volume)")
    print(f"zone sha256 {hashlib.sha256(out[sector:sector + 0x1000]).hexdigest()}")
    print(f"sha256 {hashlib.sha256(out).hexdigest()} {sys.argv[2]}")
