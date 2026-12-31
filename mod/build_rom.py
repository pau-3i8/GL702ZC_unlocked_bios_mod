#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Rebuilds the DXE volume of GL702ZC BIOS 306: adds BadRamDxe to FV_MAIN and gives the two Advanced tabs distinct names.

Usage: python3 -I build_rom.py BASE.rom OUT.rom [--no-rename] [--unlock] [--add-ffs FILE ...] [--logo GIF]
--unlock opens the hidden Setup tabs on stock 306 (unlock_menus.py); --add-ffs appends prebuilt drivers;
--logo replaces the boot logo with a GIF made by make_logo.py, drawn and animated by AMITSE itself.
Gap filler: UEFITool has no command-line editing mode, so this script unpacks, edits and repacks the volume.
Uses EDK2's GenSec, GenFfs and LzmaCompress. Never writes to a chip; flashing is done by hand with an ISP programmer.
"""
import argparse
import hashlib
import lzma
import os
import struct
import subprocess
import sys
import tempfile
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BIN = f"{ROOT}/tools/edk2/BaseTools/Source/C/bin"
OUTER_FV, OUTER_LEN = 0x607000, 0x779000
LZMA_GUID = uuid.UUID("EE4E5898-3914-4259-9D6E-DC7BD79403CF").bytes_le
SETUP_GUID = uuid.UUID("899407D7-99FE-43D8-9A21-79EC328CAC21").bytes_le
AMITSE_GUID = uuid.UUID("B1DA0ADF-4F77-4070-A88E-BFFE1C60529A").bytes_le
SETUPDATA_GUID = uuid.UUID("FE612B72-203C-47B1-8560-A66D946EB371").bytes_le
PCIDYN_GUID = uuid.UUID("2CE5604F-A982-4D2E-8FD0-D1600C2E1515").bytes_le
DRIVER_GUID = "517C9BF4-F5FF-441E-AA41-555343370151"
TOP_FORM = 0x2710
LOGO_GUID = "7BB28B99-61BB-11D5-9A5D-0090273FC14D"
# AMITSE hook table: logo hook id, its stub, ASUS's handler, a second handler. AMI's own routine animates GIFs.
LOGO_HOOK, ASUS_LOGO, AMI_LOGO = 0x143490, 0x3F9A0, 0x3DD08
# Short names keep the tab bar about as wide as two "Advanced" (1 character more); AMITSE's clipping cannot be tested off hardware.
# form id -> (string id to reuse, its current text, new text). Same length: nothing in the pack moves.
TABS = {0x2712: (0x04D5, "Fan Mode", "Adv. AMI"), 0x2717: (0x04D2, "Wizard OC", "Adv. ASUS")}


def run(*args):
    subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def fix_ffs_checksums(ffs):
    """Recomputes header and data checksums the way the PI specification defines them."""
    b = bytearray(ffs)
    state = b[23]
    b[16] = b[17] = b[23] = 0
    b[16] = -sum(b[:24]) & 0xFF
    b[17] = -sum(b[24:]) & 0xFF if b[19] & 0x40 else 0xAA
    b[23] = state
    return bytes(b)


def walk(fv):
    """Yields (offset, size) for each FFS file, pads included, stopping at free space. Files start after any extended header."""
    ext = struct.unpack_from("<H", fv, 52)[0]
    off = (ext + struct.unpack_from("<I", fv, ext + 16)[0] + 7) & ~7 if ext else struct.unpack_from("<H", fv, 48)[0]
    while off + 24 <= len(fv):
        size = int.from_bytes(fv[off + 20:off + 23], "little")
        # A pad file also has an all-FF GUID, so its type tells it apart from free space.
        if fv[off:off + 16] == b"\xff" * 16 and not (fv[off + 18] == 0xF0 and 24 <= size <= len(fv) - off):
            return
        if size < 24 or off + size > len(fv):
            raise ValueError(f"bad file at {off:#x}")
        yield off, size
        off = (off + size + 7) & ~7


def valid_state(ffs):
    """GenFfs writes the state for erase polarity 0. These volumes use polarity 1, where 0x07 reads as a deleted file."""
    b = bytearray(ffs)
    assert b[23] == 0x07, f"unexpected GenFfs state {b[23]:#x}"
    b[23] = 0xF8
    return bytes(b)


def make_driver_ffs(tmp, name="BadRamDxe", guid=DRIVER_GUID):
    efi, depex = f"{ROOT}/drivers/{name}.efi", f"{ROOT}/drivers/{name}.depex"  # prebuilt from src/, see README "Drivers"
    run(f"{BIN}/GenSec", "-s", "EFI_SECTION_PE32", "-o", f"{tmp}/pe.sec", efi)
    run(f"{BIN}/GenSec", "-s", "EFI_SECTION_DXE_DEPEX", "-o", f"{tmp}/dep.sec", depex)
    run(f"{BIN}/GenSec", "-s", "EFI_SECTION_USER_INTERFACE", "-n", name, "-o", f"{tmp}/ui.sec")
    run(f"{BIN}/GenFfs", "-t", "EFI_FV_FILETYPE_DRIVER", "-g", guid, "-o", f"{tmp}/driver.ffs",
        "-i", f"{tmp}/dep.sec", "-i", f"{tmp}/pe.sec", "-i", f"{tmp}/ui.sec")
    return valid_state(open(f"{tmp}/driver.ffs", "rb").read())



def repack_lzma(ffs, patch, tmp):
    """Decompresses a file's single LZMA guided section, applies patch(sections) and recompresses it."""
    sec = ffs[24:]
    size = int.from_bytes(sec[:3], "little")
    assert sec[3] == 0x02 and sec[4:20] == LZMA_GUID and 24 + size == len(ffs), "expected one LZMA guided section"
    data_off = struct.unpack_from("<H", sec, 20)[0]
    inner = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(sec[data_off:size])
    new_inner = patch(inner)
    assert len(new_inner) == len(inner)
    open(f"{tmp}/s.bin", "wb").write(new_inner)
    run(f"{BIN}/LzmaCompress", "-e", "-o", f"{tmp}/s.lzma", f"{tmp}/s.bin")
    comp = open(f"{tmp}/s.lzma", "rb").read()
    assert lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(comp) == new_inner, "LZMA round trip failed"
    new_sec = (data_off + len(comp)).to_bytes(3, "little") + sec[3:data_off] + comp
    hdr = bytearray(ffs[:24])
    hdr[20:23] = (24 + len(new_sec)).to_bytes(3, "little")
    return fix_ffs_checksums(bytes(hdr) + new_sec)


def patch_section(stream, sec_type, skip, fn):
    """Applies fn to the body of the only section of sec_type in a section stream, keeping its size."""
    out, p, hits = bytearray(stream), 0, 0
    while p + 4 <= len(out):
        size, t = int.from_bytes(out[p:p + 3], "little"), out[p + 3]
        assert size >= 4 and p + size <= len(out), "section walk lost sync"
        if t == sec_type:
            body = fn(bytes(out[p + 4 + skip:p + size]))
            assert len(body) == size - 4 - skip
            out[p + 4 + skip:p + size] = body
            hits += 1
        p = (p + size + 3) & ~3
    assert hits == 1, f"{hits} sections of type {sec_type:#x}"
    return bytes(out)


def ami_logo(pe):
    """Points the logo hook at AMI's DrawQuietBootLogo instead of ASUS's BMP-only one (AMITSE hook table, read from its code)."""
    pe = bytearray(pe)
    assert struct.unpack_from("<4Q", pe, LOGO_HOOK) == (0xFFFF0001, 0x36D0, ASUS_LOGO, 0x40790), "unexpected logo hook table"
    struct.pack_into("<Q", pe, LOGO_HOOK + 16, AMI_LOGO)
    return bytes(pe)


def make_logo_ffs(tmp, gif):
    sys.path.insert(0, HERE)
    from make_logo import check_gif
    check_gif(open(gif, "rb").read())
    run(f"{BIN}/GenSec", "-s", "EFI_SECTION_RAW", "-o", f"{tmp}/logo.sec", gif)
    run(f"{BIN}/GenFfs", "-t", "EFI_FV_FILETYPE_FREEFORM", "-g", LOGO_GUID, "-o", f"{tmp}/logo.ffs", "-i", f"{tmp}/logo.sec")
    return valid_state(open(f"{tmp}/logo.ffs", "rb").read())


def rename_tabs(pe):
    """Points each Advanced tab at its own reused string, without changing any size."""
    pe = bytearray(pe)
    # "en-US" also appears in plain data, so only a real package header counts.
    candidates = [m - 46 for m in range(46, len(pe) - 6) if pe[m:m + 6] == b"en-US\0" and pe[m - 43] == 0x04]
    packs = [c for c in candidates if 46 < int.from_bytes(pe[c:c + 3], "little") and c + int.from_bytes(pe[c:c + 3], "little") <= len(pe)]
    assert len(packs) == 1, f"string pack not unique: {packs}"
    pack = packs[0]
    pack_len = int.from_bytes(pe[pack:pack + 3], "little")
    for _, old, new in TABS.values():
        assert len(old) == len(new)
        enc_old, enc_new = (old + "\0").encode("utf-16-le"), (new + "\0").encode("utf-16-le")
        region = bytes(pe[pack:pack + pack_len])
        assert region.count(enc_old) == 1, f"string {old!r} is not unique"
        at = pack + region.find(enc_old)
        pe[at:at + len(enc_old)] = enc_new
    forms = next(i for i in range(pack - 8, 0, -1) if pe[i + 3] == 0x02 and pe[i + 4] == 0x0E and i + int.from_bytes(pe[i:i + 3], "little") == pack)
    off, end = forms + 4, pack
    titles = refs = current = 0
    while off + 2 <= end:
        op, ln = pe[off], pe[off + 1] & 0x7F
        assert ln >= 2, "IFR walk lost sync"
        if op == 0x01:
            current = struct.unpack_from("<H", pe, off + 2)[0]
            if current in TABS:
                struct.pack_into("<H", pe, off + 4, TABS[current][0])
                titles += 1
        elif op == 0x0F and ln >= 15 and current == TOP_FORM:
            # Other forms hold unrelated refs to these pages, such as EZ Flash: only the tab bar changes.
            target = struct.unpack_from("<H", pe, off + 13)[0]
            if target in TABS:
                struct.pack_into("<H", pe, off + 2, TABS[target][0])
                refs += 1
        off += ln
    assert titles == 2 and refs == 2, (titles, refs)
    return bytes(pe), titles, refs


# AMITSE draws each tab's name from AMITSESetupData's page record (HII handle index 1, form id, 0, title token),
# not from the form's own title, which is all UEFI-Editor shows (found on hardware 2026-12-28).
ADVANCED_TOKEN = 0x001D


def retitle_pages(sd):
    """Points the page records of the TABS forms at the reused strings."""
    sd = bytearray(sd)
    assert sd[:4] == b"$SPF", "not an AMITSESetupData blob"
    for form, (token, _, _) in TABS.items():
        pat = struct.pack("<HHHH", 1, form, 0, ADVANCED_TOKEN)
        hits = [i for i in range(0, len(sd) - 8, 2) if sd[i:i + 8] == pat]
        assert len(hits) == 1, f"page record of form {form:#x}: {len(hits)} matches"
        struct.pack_into("<H", sd, hits[0] + 6, token)
    return bytes(sd)


def main():
    a = argparse.ArgumentParser()
    a.add_argument("base_rom")
    a.add_argument("out_rom")
    a.add_argument("--no-rename", action="store_true")
    a.add_argument("--unlock", action="store_true", help="open hidden tabs and items (stock 306 only)")
    a.add_argument("--add-ffs", nargs="*", default=[], help="prebuilt FFS files to append, such as ReBarDxe")
    a.add_argument("--logo", help="GIF from make_logo.py to show at boot")
    args = a.parse_args()

    rom = open(args.base_rom, "rb").read()
    assert len(rom) == 16 * 1024 * 1024, "expected a 16 MiB image"
    outer = rom[OUTER_FV:OUTER_FV + OUTER_LEN]
    assert outer[40:44] == b"_FVH"
    files = list(walk(outer))
    assert len(files) == 5 and all(outer[o + 19] & 0x38 == 0 for o, _ in files), "unexpected outer layout or alignment"
    w_off, w_size = files[1]
    sec = outer[w_off + 24:w_off + w_size]
    assert sec[3] == 0x02 and sec[4:20] == LZMA_GUID, "wrapper is not LZMA guided"
    data_off = struct.unpack_from("<H", sec, 20)[0]
    payload = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(sec[data_off:])

    fv_at = payload.find(b"_FVH") - 40
    assert fv_at == 0x10 and payload[0xC + 3] == 0x17, "unexpected inner layout"
    fv = bytearray(payload[fv_at:])
    assert fv[0x38:0x40] == struct.pack("<II", len(fv) // 0x1000, 0x1000) and struct.unpack_from("<Q", fv, 32)[0] == len(fv)
    inner_hlen = struct.unpack_from("<H", fv, 48)[0]
    assert sum(struct.unpack(f"<{inner_hlen // 2}H", bytes(fv[:inner_hlen]))) & 0xFFFF == 0, "FV_MAIN header checksum"
    inner = list(walk(bytes(fv)))

    report = {}
    if not args.no_rename:
        for o, s in inner:
            if bytes(fv[o:o + 16]) == SETUP_GUID:
                p = o + 24
                while p < o + s:
                    size, t = int.from_bytes(fv[p:p + 3], "little"), fv[p + 3]
                    if t == 0x10:
                        new_pe, titles, refs = rename_tabs(bytes(fv[p + 4:p + size]))
                        assert len(new_pe) == size - 4
                        fv[p + 4:p + size] = new_pe
                        fv[o:o + s] = fix_ffs_checksums(bytes(fv[o:o + s]))
                        report["rename"] = f"{titles} titles, {refs} refs, {len(TABS)} page records"
                    p = (p + size + 3) & ~3
        assert "rename" in report, "Setup module not found"

    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(args.out_rom))) as tmp:
        blobs = [bytes(fv[o:o + s]) for o, s in inner]
        by_guid = {b[:16]: i for i, b in enumerate(blobs)}
        sd_steps = [] if args.no_rename else [retitle_pages]
        tse_steps = []
        if args.unlock:
            sys.path.insert(0, HERE)
            from unlock_menus import ifr_questions, patch_amitse, patch_setupdata
            keys = ifr_questions(blobs[by_guid[SETUP_GUID]]) | ifr_questions(blobs[by_guid[PCIDYN_GUID]])
            tse_steps.append(patch_amitse)
            counted = []
            def sd_patch(body):
                new, n = patch_setupdata(body, keys)
                counted.append(n)
                return new
            sd_steps.append(sd_patch)
        if args.logo:
            tse_steps.append(ami_logo)
            blobs[by_guid[uuid.UUID(LOGO_GUID).bytes_le]] = make_logo_ffs(tmp, args.logo)
            report["logo"] = f"AMI hook, {os.path.getsize(args.logo)}-byte GIF"
        if tse_steps:
            def tse_all(pe):
                for step in tse_steps:
                    pe = step(pe)
                return pe
            i = by_guid[AMITSE_GUID]
            blobs[i] = repack_lzma(blobs[i], lambda s: patch_section(s, 0x10, 0, tse_all), tmp)
        if sd_steps:
            def sd_all(body):
                for step in sd_steps:
                    body = step(body)
                return body
            i = by_guid[SETUPDATA_GUID]
            blobs[i] = repack_lzma(blobs[i], lambda s: patch_section(s, 0x18, 16, sd_all), tmp)
        if args.unlock:
            report["unlock"] = f"AMITSE tabs; {counted[0]} of {len(keys)} questions made visible"
        new_files = [make_driver_ffs(tmp)]
        for path in args.add_ffs:
            ffs = open(path, "rb").read()
            assert ffs[:16] not in {b[:16] for b in blobs}, f"{path}: GUID already in FV_MAIN"
            new_files.append(fix_ffs_checksums(valid_state(ffs)))
        # No file in these volumes needs alignment, so files can be laid out again one after another.
        assert all(b[19] & 0x38 == 0 for b in blobs), "an FV_MAIN file needs alignment"
        body = bytes(fv[:inner[0][0]])
        for b in blobs:
            body += b"\xff" * (-len(body) & 7) + b
        for f in new_files:
            body += b"\xff" * (-len(body) & 7) + f
        new_len = (len(body) + 0xFFF) & ~0xFFF
        new_fv = bytearray(body + b"\xff" * (new_len - len(body)))
        struct.pack_into("<Q", new_fv, 32, new_len)
        struct.pack_into("<I", new_fv, 0x38, new_len // 0x1000)
        struct.pack_into("<H", new_fv, 50, 0)
        chk = -sum(struct.unpack(f"<{inner_hlen // 2}H", bytes(new_fv[:inner_hlen]))) & 0xFFFF
        struct.pack_into("<H", new_fv, 50, chk)
        new_payload = payload[:0xC] + (len(new_fv) + 4).to_bytes(3, "little") + b"\x17" + bytes(new_fv)

        open(f"{tmp}/p.bin", "wb").write(new_payload)
        run(f"{BIN}/LzmaCompress", "-e", "-o", f"{tmp}/p.lzma", f"{tmp}/p.bin")
        comp = open(f"{tmp}/p.lzma", "rb").read()
    assert lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(comp) == new_payload, "LZMA round trip failed"
    assert struct.unpack_from("<Q", comp, 5)[0] == len(new_payload), "LZMA size field must be explicit"

    new_sec = (data_off + len(comp)).to_bytes(3, "little") + sec[3:data_off] + comp
    hdr = bytearray(outer[w_off:w_off + 24])
    hdr[20:23] = (24 + len(new_sec)).to_bytes(3, "little")
    new_wrap = fix_ffs_checksums(bytes(hdr) + new_sec)

    new_outer = outer[:w_off] + new_wrap
    for o, s in files[2:]:
        new_outer += b"\xff" * (-len(new_outer) & 7) + outer[o:o + s]
    assert len(new_outer) <= OUTER_LEN, "outer volume overflow"
    new_outer += b"\xff" * (OUTER_LEN - len(new_outer))

    out = rom[:OUTER_FV] + new_outer + rom[OUTER_FV + OUTER_LEN:]
    assert len(out) == len(rom)
    open(args.out_rom, "wb").write(out)

    first = next(i for i in range(len(rom)) if rom[i] != out[i])
    last = next(i for i in range(len(rom) - 1, -1, -1) if rom[i] != out[i])
    print(f"LZMA dict: {struct.unpack_from('<I', comp, 1)[0]:#x} (original {struct.unpack_from('<I', sec, data_off + 1)[0]:#x})")
    print(f"FV_MAIN: {len(fv):#x} -> {new_len:#x}; wrapper: {w_size:#x} -> {len(new_wrap):#x}; {report}")
    print(f"changed range: {first:#x}-{last:#x} ({last - first + 1} bytes), outside {OUTER_FV:#x}-{OUTER_FV + OUTER_LEN:#x}: {rom[:OUTER_FV] != out[:OUTER_FV] or rom[OUTER_FV + OUTER_LEN:] != out[OUTER_FV + OUTER_LEN:]}")
    print("free left in outer volume:", OUTER_LEN - len(new_outer.rstrip(b'\xff')))
    print("sha256", hashlib.sha256(out).hexdigest(), args.out_rom)


if __name__ == "__main__":
    main()
