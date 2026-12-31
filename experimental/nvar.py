#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Minimal reader and appender for AMI NVAR stores (Aptio V NVRAM).

Gap filled: UEFITool parses NVAR stores but cannot write them, and no community tool appends variables to an AMI store.
Format as UEFITool's nvram.h describes it: each entry is 'NVAR', UINT16 size, UINT24 next (relative offset of the next
entry of the same variable's chain, all ones if none), UINT8 attributes; then a GUID index byte (or a full GUID with
attribute 0x04), the name (ASCII with 0x02, else UCS-2) and the data. Entries with 0x08 carry data only, as updates in a
chain. The store's GUID list grows down from its end, index 0 being the last 16 bytes.
"""
import struct
import uuid

RUNTIME, ASCII_NAME, GUID, DATA_ONLY, EXT_HEADER, AUTH, VALID = 0x01, 0x02, 0x04, 0x08, 0x10, 0x40, 0x80
FFS_HDR = 24


def store_at(rom, ffs):
    """Returns (start, end) of the NVAR store body inside the raw FFS file at ffs."""
    size = int.from_bytes(rom[ffs + 20:ffs + 23], "little")
    assert rom[ffs + FFS_HDR:ffs + FFS_HDR + 4] == b"NVAR", f"no NVAR store at {ffs:#x}"
    return ffs + FFS_HDR, ffs + size


def entries(rom, start, end):
    """Yields (offset, size, next, attr) for every entry, in order, until free space."""
    o = start
    while o + 10 <= end and rom[o:o + 4] == b"NVAR":
        size, = struct.unpack_from("<H", rom, o + 4)
        nxt = int.from_bytes(rom[o + 6:o + 9], "little")
        assert size >= 10 and o + size <= end, f"bad NVAR size at {o:#x}"
        yield o, size, nxt, rom[o + 9]
        o += size


def free_at(rom, start, end):
    return max([o + s for o, s, _, _ in entries(rom, start, end)], default=start)


def guid_list(rom, end, count):
    return [uuid.UUID(bytes_le=bytes(rom[end - 16 * (i + 1):end - 16 * i])) for i in range(count)]


def parse(rom, start, end):
    """Returns {(guid, name): (attr, final data, offsets of the chain)} for valid variables."""
    ents = list(entries(rom, start, end))
    by_off = {o: (s, n, a) for o, s, n, a in ents}
    heads, linked = [], set()
    for o, s, n, a in ents:
        if n != 0xFFFFFF:
            linked.add(o + n)
    out = {}
    nguid = 0
    for o, s, n, a in ents:
        if a & DATA_ONLY or o in linked:
            continue
        p = o + 10
        if a & GUID:
            g = uuid.UUID(bytes_le=bytes(rom[p:p + 16]))
            p += 16
        else:
            g = rom[p]
            nguid = max(nguid, g + 1)
            p += 1
        if a & ASCII_NAME:
            z = rom.index(b"\0", p)
            name = rom[p:z].decode("ascii")
            p = z + 1
        else:
            z = p
            while rom[z:z + 2] != b"\0\0":
                z += 2
            name = rom[p:z].decode("utf-16le")
            p = z + 2
        # An extended header sits at the end of the entry and ends with its own UINT16 size.
        ext = lambda off, sz, at: struct.unpack_from("<H", rom, off + sz - 2)[0] if at & EXT_HEADER else 0
        chain, last, data = [o], o, bytes(rom[p:o + s - ext(o, s, a)])
        while by_off[last][1] != 0xFFFFFF:
            last = last + by_off[last][1]
            chain.append(last)
            ls, _, la = by_off[last]
            data = bytes(rom[last + 10:last + ls - ext(last, ls, la)])
            a = la if la & VALID else a & ~VALID
        if a & VALID:
            out[(g, name)] = (a, data, chain)
    guids = guid_list(rom, end, nguid)
    return {(guids[g] if isinstance(g, int) else g, name): v for (g, name), v in out.items()}


def append(rom, start, end, guid, name, data, attr):
    """Appends one variable as a single valid entry with an ASCII name, reusing or adding its GUID in the store."""
    vars_ = parse(rom, start, end)
    assert not any(n == name and g == guid for g, n in vars_), f"{name} already in this store"
    nguid = max([rom[o + 10] + 1 for o, s, n, a in entries(rom, start, end) if not a & (DATA_ONLY | GUID)], default=0)
    guids = guid_list(rom, end, nguid)
    if guid in guids:
        idx = guids.index(guid)
    else:
        idx = nguid
        gat = end - 16 * (idx + 1)
        assert rom[gat:gat + 16] == b"\xff" * 16, "GUID list slot not free"
        rom[gat:gat + 16] = guid.bytes_le
    body = bytes([idx]) + name.encode("ascii") + b"\0" + data
    entry = b"NVAR" + struct.pack("<H", 10 + len(body)) + b"\xff\xff\xff" + bytes([attr | VALID | ASCII_NAME]) + body
    at = free_at(rom, start, end)
    assert at + len(entry) <= end - 16 * (max(nguid, idx + 1)) and rom[at:at + len(entry)] == b"\xff" * len(entry), "no free space"
    rom[at:at + len(entry)] = entry
    return at


if __name__ == "__main__":
    # Self-check on a synthetic store: append two variables, parse them back.
    rom = bytearray(b"\xff" * 0x400)
    g = uuid.UUID("91B89306-5BAC-4AE0-AAB3-207EC12E989B")
    append(rom, 0, 0x400, g, "MFG0", b"\x01" * 8, RUNTIME)
    append(rom, 0, 0x400, g, "OA30", b"\x02" * 4, RUNTIME)
    v = parse(rom, 0, 0x400)
    assert v[(g, "MFG0")][1] == b"\x01" * 8 and v[(g, "OA30")][1] == b"\x02" * 4 and rom[0x3F0:0x400] == g.bytes_le
    print("nvar self-check OK")
