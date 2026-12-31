#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Decodes DXIO, GPIO and GEVENT CPM tables from a module binary.

Usage: python3 -I cpm_decode.py MODULE [MODULE ...]
Layouts follow am4ever's reference (0x94 and 0x1A4 descriptors). The 0x3C Summit layout is not documented there;
its field meanings here are inferred from the laptop's own table, and marked as such in the output.
Gap filled: am4ever's CLI exposes no table dump, and it does not handle the Summit layout.
"""
import re
import struct
import sys

ENGINE = {0: "unused", 1: "PCIe", 2: "USB", 3: "SATA", 4: "DP"}
SIZES = (0x3C, 0x94, 0x1A4)


def desc_size(body):
    """Picks the descriptor size that divides the table body, as table sizes are header + 16 descriptors."""
    n = len(body) - 0x14
    for s in SIZES:
        if n % s == 0 and n // s in (8, 16, 32):
            return s
    return None


def dxio(body):
    size = desc_size(body)
    if size is None:
        # Newer tables carry a display block at the tail, so fall back on the known 16-descriptor span.
        for s in (0x1A4, 0x94, 0x3C):
            if len(body) >= 0x14 + 16 * s:
                size = s
                break
    rows = []
    if size is None:
        return None, rows
    for i in range((len(body) - 0x14) // size):
        o = 0x14 + i * size
        d = body[o:o + size]
        engine, start, end = d[4], d[6], d[7]
        if engine == 0 or engine > 4:
            continue
        p0, p1, p2 = d[0xC], d[0xD], d[0xE]
        word = struct.unpack_from("<I", d, 0xC)[0]
        if size == 0x3C:
            port = {"present": p0, "dev": p1, "fn": p2}   # inferred: byte fields on the laptop's Summit table
        else:
            port = {"present": word & 1, "dev": word >> 3 & 0x1F, "fn": word >> 8 & 7, "clkreq": word >> 24 & 0xF}
        rows.append((i, ENGINE.get(engine, engine), start, end, abs(end - start) + 1, port, d[0x10:0x18].hex()))
    return size, rows


def gpio(body):
    rows = []
    for o in range(0x10, len(body) - 3, 4):
        pin, setting = struct.unpack_from("<HH", body, o)
        if pin == 0xFF:
            break
        rows.append((pin, setting))
    return rows


def tables(d):
    out = []
    for m in re.finditer(rb"\$A[0-9A-Z]{2}", d):
        o = m.start()
        size = struct.unpack_from("<H", d, o + 4)[0]
        if 12 <= size <= 0x4000 and o + size <= len(d):
            out.append((m.group().decode(), o, d[o:o + size], struct.unpack_from("<I", d, o + 8)[0]))
    return out


def main(paths):
    for path in paths:
        d = open(path, "rb").read()
        print(f"=== {path.split('/')[-1][:60]} ({len(d)} bytes)")
        seen = set()
        for sig, off, body, mask in tables(d):
            if (sig, body) in seen:
                continue
            seen.add((sig, body))
            if sig == "$A26":
                size, rows = dxio(body)
                print(f" $A26 @{off:#x} table={len(body):#x} desc={size and hex(size)} mask={mask:#x}{' (inferred layout)' if size == 0x3C else ''}")
                for i, e, s, n, w, p, rest in rows:
                    print(f"   [{i:2}] {e:5} lanes {s:>3}..{n:<3} x{w:<2} port={p} next={rest}")
            elif sig in ("$A10", "$A19"):
                rows = gpio(body)
                print(f" {sig} @{off:#x} GPIO entries={len(rows)} mask={mask:#x}")
            elif sig == "$A11":
                print(f" {sig} @{off:#x} GEVENT size={len(body):#x} nonzero={sum(1 for b in body[0x10:] if b)}")


if __name__ == "__main__":
    # Self-check on a synthetic Summit-sized table: one x16 entry at lanes 31..16 on device 3 function 1.
    t = bytearray(0x14 + 16 * 0x3C)
    t[0x14 + 4], t[0x14 + 6], t[0x14 + 7], t[0x14 + 0xC], t[0x14 + 0xD], t[0x14 + 0xE] = 1, 31, 16, 1, 3, 1
    s, r = dxio(bytes(t))
    assert s == 0x3C and r[0][1:5] == ("PCIe", 31, 16, 16) and r[0][5]["dev"] == 3
    main(sys.argv[1:])
