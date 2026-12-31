#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Assembles the experimental image: ASUS's PRIME B350-PLUS BIOS 6254 carrying the GL702ZC's board data and ASUS modules.

Called by experimental/build.py, which prepares the inputs. Usage: python3 -I experimental/assemble.py DONOR.rom
LAPTOP.rom LAPTOP_DUMP CONVERTED_DIR DSDT.aml OUT.rom (LAPTOP_DUMP is UEFIExtract's dump of LAPTOP.rom).
Writes OUT.rom, OUT.rom.report.md and the patched board modules beside it.
Gap filled: am4ever (github.com/asadityas67/am4ever) has no adapter for this donor and no path for laptop modules. Its method
is followed where it applies.
"""
import hashlib
import json
import lzma
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import uuid
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, f"{ROOT}/mod")
from build_rom import DRIVER_GUID, make_driver_ffs, valid_state  # noqa: E402
from build import DRIVERS, LR_GUID, REBAR as REBAR_FFS, REBAR_SHA  # noqa: E402  the tested drivers and ReBarDxe 0.3, pinned
from cbs_defaults import BLOCKS as CBS_BLOCKS, IFR_GUID as CBS_IFR_GUID, patch_block, patch_ifr
from cpm_decode import gpio, tables
from dxio_convert import merge_gpio

BIN = f"{ROOT}/tools/edk2/BaseTools/Source/C/bin"
LZMA_GUID = uuid.UUID("EE4E5898-3914-4259-9D6E-DC7BD79403CF").bytes_le
MODULE_ZP, MODULE_VMR = "D617467B-1FF7-403F-A87D-29F61C80EE7C", "2E3C89F7-A519-4570-AB2B-91AC503CB312"
WRAPPER = "9E21FD93-9C72-4C15-8C4B-E77F1DB2D792"
EC_SIZE = 0xD000
PEI_RUN_BASE = 0x09D00000  # donor copies the boot blob to 0x9CFFFE0, and the volume starts 0x20 in.
PEI_MODULES = ["AsusEcPei", "AsusEcPeiBiosReady"]
# Matisse/Vermeer CBS: PEI module whose defaults apply when AmdSetup is missing; the DXE ones are in CBS_BLOCKS too.
CBS_PEI = "ABCDFB96-ED90-4C7E-A82B-EC98F99305ED"
DXE_MODULES = ["AsusAcpiDxeInit", "AsusAcpiDxeSmi", "AsusEcDxeBs", "AsusEcDxeRt", "AsusEcDxeSmm", "AsusEcSmmCallback", "AsusVgaDxeBs", "AsusVgaDxeSmi", "AsusSerialIO", "SetupIoDetect", "SmmThunk", "KbcEmul", "KbcEmulDxe", "I2cController", "I2cHid", "AsusSmbios", "AsusSsidUpdate", "OemActivation", "CountryCode", "ReBarDxe"]
# Replaced by GUID with the laptop's file. The GPU container A0327FE0 stays the donor's: board data blocks name its
# sections by GUID, and neither board binds a GOP from it to the RX 580's slot.
REPLACE_DXE = {"C118F50D-391D-45F4-B3D3-11BC931AA56D": "laptop DSDT", "DAF4BF89-CE71-4917-B522-C89D32FBC59F": "laptop SMBIOS static data"}
# The DSDT is chosen per CPU family: C118F50D is the default, 3642B53D is Summit and Pinnacle, 8FF19984 is Matisse and
# Vermeer. All three must hold the laptop's DSDT, and 8FF19984 its Vermeer variant from make_dsdt.py, because that IO die
# is laid out differently. The two 89D41B4B files serve APUs, which are not in the plan.
ALSO_DSDT = ("8FF19984-0343-4FC7-9059-B41D", "3642B53D-2697-4909-AEA2-796546B2ABAE")
DXIO_FIELDS = {0x18, 0x1A, 0x1B} | {0x14 + i * 0x1A4 + off for i in range(1, 16) for off in (4, 6, 7)}
GUARD_FUNCS = {"ZP": (0x2A5, 0x6C2, "edi"), "VMR": (0x318, 0x656, "esi")}
PIN_WRITES = {"ZP": ((0x625, "ff5050"), (0x63B, "ff5038"), (0x64B, "ff5050"), (0x658, "ff5038")), "VMR": ((0x5BC, "ff5050"), (0x5D2, "ff5038"), (0x5E2, "ff5050"), (0x5EF, "ff5038"))}

report = []


def log(line):
    report.append(line)
    print(line, flush=True)


def fix_ffs(ffs):
    b = bytearray(ffs)
    state = b[23]
    b[16] = b[17] = b[23] = 0
    b[16] = -sum(b[:24]) & 0xFF
    b[17] = -sum(b[24:]) & 0xFF if b[19] & 0x40 else 0xAA
    b[23] = state
    return bytes(b)


def fv_files(fv):
    ext = struct.unpack_from("<H", fv, 52)[0]
    off = (ext + struct.unpack_from("<I", fv, ext + 16)[0] + 7) & ~7 if ext else struct.unpack_from("<H", fv, 48)[0]
    files = []
    while off + 24 <= len(fv):
        size = int.from_bytes(fv[off + 20:off + 23], "little")
        # A pad file also has an all-FF name, so the type tells it apart from real free space.
        is_pad = fv[off:off + 16] == b"\xff" * 16 and fv[off + 18] == 0xF0 and 24 <= size <= len(fv) - off
        if fv[off:off + 16] == b"\xff" * 16 and not is_pad:
            break
        if size < 24 or off + size > len(fv):
            raise ValueError(f"bad FFS at {off:#x}")
        files.append((off, size, "PAD" if is_pad else str(uuid.UUID(bytes_le=bytes(fv[off:off + 16]))).upper()))
        off = (off + size + 7) & ~7
    return files, off


def sections(data):
    off, out = 0, []
    while off + 4 <= len(data):
        size, t = int.from_bytes(data[off:off + 3], "little"), data[off + 3]
        if size < 4 or off + size > len(data):
            break
        out.append((off, size, t))
        off = (off + size + 3) & ~3
    return out


def patch_cbs_file(ffs, guid, sec_type):
    """Bakes the 65 W Eco limits (cbs_defaults.py) into one CBS file's PE32 or TE section."""
    b = bytearray(ffs)
    secs = [x for x in sections(b[24:]) if x[2] == sec_type]
    assert len(secs) == 1, f"{guid[:8]}: expected one section of type {sec_type:#x}"
    so, ss, _ = secs[0]
    at, end = 24 + so + 4, 24 + so + ss
    body, msg = patch_block(bytes(b[at:end]), guid)
    log(f"- CBS defaults: {msg}")
    if guid == CBS_IFR_GUID:
        body, msg = patch_ifr(body)
        log(f"- CBS defaults: {msg}")
    assert len(body) == end - at
    b[at:end] = body
    return fix_ffs(bytes(b))


def fletcher32(b):
    s1 = s2 = 0xFFFF
    for i in range(0, len(b) - 1, 2):
        s1 = (s1 + b[i] + (b[i + 1] << 8)) % 0xFFFF
        s2 = (s2 + s1) % 0xFFFF
    return (s2 << 16) | s1


def enclosing_fv(rom, offset):
    """Finds the volume holding offset. Only a valid header checksum counts, since _FVH also appears in plain data."""
    found = []
    for m in re.finditer(b"_FVH", rom):
        start = m.start() - 40
        if start < 0:
            continue
        length = struct.unpack_from("<Q", rom, start + 32)[0]
        hlen = struct.unpack_from("<H", rom, start + 48)[0]
        if not (0x48 <= hlen <= 0x200 and hlen % 2 == 0 and 0x1000 <= length <= len(rom) - start):
            continue
        if sum(struct.unpack(f"<{hlen // 2}H", bytes(rom[start:start + hlen]))) & 0xFFFF:
            continue
        if start <= offset < start + length:
            found.append(start)
    assert len(found) == 1, f"volumes enclosing {offset:#x}: {[hex(x) for x in found]}"
    return found[0]


def laptop_verbs(lap_rom, codec=0x10EC0256):
    """Reads the codec's verb list from the laptop's Summit SoC module: {codec id, u64 pointer}, verbs end at that entry."""
    start = 0xD80000
    fv = lap_rom[start:start + struct.unpack_from("<Q", lap_rom, start + 32)[0]]
    target = None
    for o, s, g in fv_files(fv)[0]:
        data = fv[o:o + s]
        if "AmdSocAm4SmPei".encode("utf-16-le") in data:
            target = (o, s)
    assert target, "AmdSocAm4SmPei not found in the laptop"
    o, s = target
    needle = struct.pack("<I", codec)
    hits = [m.start() for m in re.finditer(re.escape(needle), fv[o:o + s])]
    assert len(hits) == 1, f"codec entries: {len(hits)}"
    entry = o + hits[0]
    ptr = struct.unpack_from("<Q", fv, entry + 4)[0]
    assert 0xFF000000 <= ptr < 0x100000000, f"unexpected verb pointer {ptr:#x}"
    rom_off = ptr - 0xFF000000
    assert start <= rom_off < start + len(fv), "verb pointer outside the PEI volume"
    q = rom_off - start
    verbs = []
    while struct.unpack_from("<I", fv, q)[0] >> 28 == 0:
        verbs.append(struct.unpack_from("<I", fv, q)[0])
        q += 4
    # On this laptop each list ends with its own terminator, unlike the HP layout am4ever documents.
    assert struct.unpack_from("<I", fv, q)[0] == 0xFFFFFFFF and 8 <= len(verbs) <= 0x400, f"verb list ends oddly at {q:#x}, {len(verbs)} verbs"
    ssid = {(w >> 8) & 0xFFF: w & 0xFF for w in verbs if (w >> 20) & 0xFF == 0x01}
    assert [ssid.get(0x720 + i) for i in range(4)] == [0x60, 0x1A, 0x43, 0x10], f"unexpected subsystem verbs {ssid}"
    return verbs


def replace_verbs(te, verbs, codec=0x10EC0256):
    """Swaps the donor's codec list for one block with the laptop's codec, as am4ever's VerbTable.Replace does."""
    first = struct.pack("<I", 0x10EC0899)
    alt = struct.pack("<I", 0x10EC0898)
    starts = [m.start() for m in re.finditer(re.escape(first), te)] + [m.start() for m in re.finditer(re.escape(alt), te)]
    start = min(starts)
    END = 0xFFFFFFFF
    p, codecs = start, []
    while struct.unpack_from("<I", te, p)[0] != END:
        codecs.append(struct.unpack_from("<I", te, p)[0])
        p += 4
        while struct.unpack_from("<I", te, p)[0] != END:
            p += 4
        p += 4
    end = p + 4
    assert set(codecs) <= {0x10EC0898, 0x10EC0899}, f"unexpected donor codecs {[hex(c) for c in codecs]}"
    new = [codec] + list(verbs) + [END, END]
    data = struct.pack(f"<{len(new)}I", *new)
    assert len(data) <= end - start, f"verbs do not fit: {len(data)} > {end - start}"
    te[start:start + len(data)] = data
    te[start + len(data):end] = b"\xff" * (end - start - len(data))
    return codecs, len(data), end - start


def set_table(te, sig, mask, body):
    hits = [(o, b) for s, o, b, m in tables(bytes(te)) if s == sig and (mask is None or m == mask)]
    assert len(hits) == 1, f"{sig} mask={mask}: {len(hits)} tables"
    o, old = hits[0]
    assert len(old) == len(body), f"{sig}: size {len(body):#x} != {len(old):#x}"
    te[o:o + len(body)] = body


def gpio_body(template, pins):
    b = bytearray(template)
    capacity = (len(b) - 0x10) // 4 - 1
    assert len(pins) <= capacity, "GPIO table overflow"
    pos = 0x10
    for pin, setting in sorted(pins.items()):
        struct.pack_into("<HH", b, pos, pin, setting)
        pos += 4
    struct.pack_into("<HH", b, pos, 0xFF, 0)
    pos += 4
    b[pos:] = b"\0" * (len(b) - pos)
    return bytes(b)


def dxio_writes(te, family):
    """Lists the override's instructions writing DXIO lane and engine fields, as (address, size, field)."""
    start, end, reg = GUARD_FUNCS[family]
    with tempfile.NamedTemporaryFile(suffix=".te") as t:
        t.write(bytes(te))
        t.flush()
        asm = subprocess.run(["objdump", "-D", "-b", "binary", "-mi386", f"--start-address={start}", f"--stop-address={end}", t.name], capture_output=True, text=True).stdout
    done = []
    for line in asm.splitlines():
        p = line.split("\t")
        if len(p) < 3:
            continue
        m = re.match(r"mov[bwl]?\s+\S+,(0x[0-9a-f]+)\(%([a-z]+)\)$", re.sub(r"\s+", " ", p[2].strip()))
        if m and m.group(2) == reg and int(m.group(1), 16) in DXIO_FIELDS:
            done.append((int(p[0].strip().rstrip(":"), 16), len(p[1].split()), m.group(1)))
    return done


def nop_dxio_writes(te, family):
    """Removes only those instructions, so control flow and registers stay intact."""
    done = dxio_writes(te, family)
    for addr, size, _ in done:
        te[addr:addr + size] = b"\x90" * size
    assert len(done) >= 8, f"{family}: expected the DXIO block, patched only {done}"
    return done


def nop_pin_writes(te, family):
    """Removes the four FCH pin writes before the override's GPIO reads, which only steer the lane writes removed above.

    They would overwrite pin 116 and, per CPU, pin 70 on Summit and Pinnacle or 143 on Matisse and Vermeer, undoing what
    the laptop's $A10 sets on 70 and 116. Only the calls go: their pushed arguments stay, so the stack cleanup still balances.
    """
    done = []
    for addr, code in PIN_WRITES[family]:
        assert te[addr:addr + 3] == bytes.fromhex(code), f"{family}: unexpected code at {addr:#x}"
        te[addr:addr + 3] = b"\x90\x90\x90"
        done.append(hex(addr))
    return done


def rebase_te(te, new_file_addr):
    """Rebases a TE image to run at new_file_addr: PEI modules execute in place at a fixed address."""
    assert te[:2] == b"VZ" and struct.unpack_from("<H", te, 2)[0] == 0x14C, "not an i386 TE image"
    stripped = struct.unpack_from("<H", te, 6)[0]
    old_base = struct.unpack_from("<Q", te, 16)[0]
    new_base = new_file_addr - stripped + 0x28
    reloc_rva, reloc_size = struct.unpack_from("<II", te, 24)
    delta = (new_base - old_base) & 0xFFFFFFFF
    out = bytearray(te)
    struct.pack_into("<Q", out, 16, new_base)
    if reloc_size:
        off = reloc_rva - stripped + 0x28
        end = off + reloc_size
        count = 0
        while off < end:
            page, block = struct.unpack_from("<II", out, off)
            if block < 8:
                break
            for i in range((block - 8) // 2):
                entry = struct.unpack_from("<H", out, off + 8 + i * 2)[0]
                kind, rel = entry >> 12, entry & 0xFFF
                if kind == 0:
                    continue
                assert kind == 3, f"unexpected TE relocation type {kind}"
                at = page + rel - stripped + 0x28
                value = struct.unpack_from("<I", out, at)[0]
                struct.pack_into("<I", out, at, (value + delta) & 0xFFFFFFFF)
                count += 1
            off += block
        return bytes(out), count
    return bytes(out), 0


def named_file(dump, name):
    for root, _, files in os.walk(dump):
        if re.fullmatch(rf"\d+ {re.escape(name)}", os.path.basename(root)) and "header.bin" in files and "body.bin" in files:
            return open(root + "/header.bin", "rb").read() + open(root + "/body.bin", "rb").read()
    raise SystemExit(f"module {name} not found in the laptop dump")


def guid_file(dump, guid):
    for root, _, files in os.walk(dump):
        if guid in os.path.basename(root) and "header.bin" in files and "body.bin" in files:
            h = open(root + "/header.bin", "rb").read()
            if len(h) >= 24:
                return h + open(root + "/body.bin", "rb").read()
    raise SystemExit(f"file {guid} not found in the laptop dump")


def patch_boot(rom, laptop_mod, conv, dump, outdir):
    entries = []
    for m in re.finditer(rb"\$BHD|\$BL2", rom):
        o = m.start()
        if o % 0x100 == 0:
            chk, cnt = struct.unpack_from("<II", rom, o + 4)
            if cnt <= 64 and fletcher32(rom[o + 8:o + 16 + cnt * 24]) == chk:
                entries.append((o, cnt))
    bios = []
    for o, cnt in entries:
        for i in range(cnt):
            e = o + 16 + i * 24
            if rom[e] == 0x62:
                size, addr = struct.unpack_from("<IQ", rom, e + 4)
                bios.append((o, cnt, e, size, addr & 0xFFFFFF))
    blobs = {b[4] for b in bios}
    assert len(blobs) == 1, f"expected one boot blob, found {[hex(x) for x in blobs]}"
    blob_off = blobs.pop()
    header = bytes(rom[blob_off:blob_off + 0x100])
    clen = struct.unpack_from("<I", header, 0x14)[0]
    pei = bytearray(zlib.decompress(bytes(rom[blob_off + 0x100:blob_off + 0x100 + clen])))
    assert pei[0x20 + 40:0x20 + 44] == b"_FVH"
    fvlen = struct.unpack_from("<Q", pei, 0x20 + 32)[0]
    fv = bytearray(pei[0x20:0x20 + fvlen])
    files, free_at = fv_files(fv)
    by_guid = {g: (o, s) for o, s, g in files}
    # Read before the Zen 1 table is replaced: the merge needs the donor's own values.
    o2, s2 = by_guid[MODULE_ZP]
    donor_zp = {}
    for sg, _, b, m in tables(bytes(fv[o2:o2 + s2])):
        if sg == "$A10" and m == 0xFFFF00:
            donor_zp = dict(gpio(b))
    assert donor_zp, "donor Zen 1 GPIO table not found"

    lap = {s_m: b for s, o, b, m in tables(laptop_mod) for s_m in [(s, m)]}
    verbs = laptop_verbs(LAP_BYTES)
    log(f"- Audio: {len(verbs)} ALC256 verbs read from the laptop, subsystem 1043:1A60 confirmed")
    zp_gpio_lap = dict(gpio(lap[("$A10", 0xFFFF00)]))
    for family, guid, conv_file in (("ZP", MODULE_ZP, "A26_ZP.bin"), ("VMR", MODULE_VMR, "A26_MTS.bin")):
        o, s = by_guid[guid]
        secs = sections(fv[o + 24:o + s])
        te_sec = [x for x in secs if x[2] == 0x12]
        assert len(te_sec) == 1, f"{family}: expected one TE section"
        so, ss, _ = te_sec[0]
        at = o + 24 + so + 4
        te = bytearray(fv[at:o + 24 + so + ss])
        set_table(te, "$A26", None, open(f"{conv}/{conv_file}", "rb").read())
        if family == "ZP":
            set_table(te, "$A10", 0xFF, lap[("$A10", 0xFF)])
            set_table(te, "$A10", 0xFFFF00, lap[("$A10", 0xFFFF00)])
        else:
            tmpl = [b for sg, _, b, m in tables(bytes(te)) if sg == "$A10"][0]
            merged, review = merge_gpio(zp_gpio_lap, donor_zp, dict(gpio(tmpl)))
            set_table(te, "$A10", None, gpio_body(tmpl, merged))
            log(f"- Vermeer GPIO: {len(merged)} pins merged (inferred); pins to review: {review}")
        set_table(te, "$A11", None, lap[("$A11", 0)] if ("$A11", 0) in lap else [b for (sg, m), b in lap.items() if sg == "$A11"][0])
        set_table(te, "$A29", None, lap[("$A29", 0)])
        if family == "ZP":
            for mask in (0xFF, 0xFFFF00):
                set_table(te, "$A17", mask, lap[("$A17", mask)])
            for mask in (0xBF, 0xBF00, 0xBF0000):
                set_table(te, "$A81", mask, lap[("$A81", mask)])
            for mask in (0xFF00, 0xFF00FF):
                old = [b for sg, _, b, m in tables(bytes(te)) if sg == "$A80" and m == mask][0]
                # Laptop's table is shorter; the donor's extra tail is all zeros and its header keeps the donor's size.
                assert old[len(lap[("$A80", mask)]):].strip(b"\0") == b"", "$A80 tail not empty"
                set_table(te, "$A80", mask, old[:16] + lap[("$A80", mask)][16:] + old[len(lap[("$A80", mask)]):])
        else:
            tmpl17 = [b for sg, _, b, m in tables(bytes(te)) if sg == "$A17"][0]
            set_table(te, "$A17", None, tmpl17[:16] + lap[("$A17", 0xFFFF00)][16:])
        codecs, used, room = replace_verbs(te, verbs)
        log(f"- {family}: audio verbs for ALC256 replace {[hex(c) for c in codecs]}, {used}/{room} bytes; tables $A11 $A17 $A29{' $A80 $A81' if family == 'ZP' else ''} ported")
        patched = nop_dxio_writes(te, family)
        pins = nop_pin_writes(te, family)
        log(f"- {family}: tables ported, {len(patched)} lane writes and {len(pins)} FCH pin writes removed in the override function")
        fv[at:o + 24 + so + ss] = te
        fv[o:o + s] = fix_ffs(bytes(fv[o:o + s]))
        open(f"{outdir}/{family}.patched.te", "wb").write(te)

    o, s = by_guid[CBS_PEI]
    fv[o:o + s] = patch_cbs_file(bytes(fv[o:o + s]), CBS_PEI, 0x12)

    # Formula check: every donor TE must already satisfy the address used for the rebase.
    checked = 0
    for o, s, g in files:
        if fv[o + 18] not in (0x06, 0x03, 0x08):
            continue
        for so, ss, t in sections(fv[o + 24:o + s]):
            if t == 0x12:
                te = fv[o + 24 + so + 4:o + 24 + so + ss]
                base, strip = struct.unpack_from("<Q", te, 16)[0], struct.unpack_from("<H", te, 6)[0]
                expect = PEI_RUN_BASE + o + 24 + so + 4 - strip + 0x28
                assert base == expect, f"rebase formula wrong for {g}: {base:#x} != {expect:#x}"
                checked += 1
    log(f"- Rebase formula confirmed on {checked} donor PEI modules")

    pads = [(o, s) for o, s, g in files if g == "PAD"]
    assert pads, "no pad file in the boot volume"
    pad_off, pad_size = max(pads, key=lambda x: x[1])
    pad_end = pad_off + pad_size
    pos = pad_off
    fv[pad_off:pad_off + 24] = b"\xff" * 24
    for name in PEI_MODULES:
        ffs = bytearray(named_file(dump, name))
        assert ffs[19] & 0x38 == 0, f"{name}: needs alignment, which is not handled"
        secs = sections(ffs[24:])
        te_sec = [x for x in secs if x[2] == 0x12]
        assert len(te_sec) == 1, f"{name}: expected a TE section"
        so, ss, _ = te_sec[0]
        te_at = 24 + so + 4
        pos = (pos + 7) & ~7
        new_te, fixes = rebase_te(bytes(ffs[te_at:24 + so + ss]), PEI_RUN_BASE + pos + te_at)
        ffs[te_at:24 + so + ss] = new_te
        ffs = bytearray(fix_ffs(bytes(ffs)))
        assert pos + len(ffs) + 24 <= pad_end and fv[pos:pos + len(ffs)] == b"\xff" * len(ffs), f"{name}: no free space at {pos:#x}"
        fv[pos:pos + len(ffs)] = ffs
        log(f"- PEI: added {name}, {len(ffs)} bytes at {pos:#x}, {fixes} relocations applied")
        pos += len(ffs)
    pos = (pos + 7) & ~7
    assert pos + 24 <= pad_end, f"no room left for the pad file header at {pos:#x}"
    new_pad = bytearray(b"\xff" * 24)
    new_pad[18:20] = b"\xf0\x00"
    new_pad[20:23] = (pad_end - pos).to_bytes(3, "little")
    new_pad[23] = 0xF8
    fv[pos:pos + 24] = fix_ffs(bytes(new_pad))
    after, _ = fv_files(fv)
    assert [o for o, s, g in after if o >= pad_end] == [o for o, s, g in files if o >= pad_end], "files after the pad moved"
    pei[0x20:0x20 + fvlen] = fv

    comp = zlib.compress(bytes(pei), 9)
    new_header = bytearray(header)
    struct.pack_into("<I", new_header, 0x14, len(comp))
    new_blob = bytes(new_header) + comp
    wrap = blob_off - 0x30
    old_size = int.from_bytes(rom[wrap + 20:wrap + 23], "little")
    new_size = 0x30 + len(new_blob)
    # The blob's FFS file sits inside the boot FV; it must end before the next file there.
    outer = enclosing_fv(rom, blob_off)
    outer_len = struct.unpack_from("<Q", rom, outer + 32)[0]
    of, _ = fv_files(rom[outer:outer + outer_len])
    next_files = sorted((o, s, g) for o, s, g in of if outer + o > wrap)
    assert next_files, "boot blob must be followed by a file in its volume"
    # A pad right after the blob can shrink: what must stay in place is the first real file behind it.
    follow_pad = next_files[0][2] == "PAD"
    limit = outer + next_files[0][0] + (next_files[0][1] if follow_pad else 0)
    log(f"- Boot volume at {outer:#x}, {outer_len:#x} bytes; blob followed by {'a pad' if follow_pad else next_files[0][2]}, must end by {limit:#x}")
    aligned_end = (wrap + new_size + 7) & ~7
    assert aligned_end + (24 if follow_pad else 0) <= limit or aligned_end == limit, f"boot blob too large: ends {aligned_end:#x}, limit {limit:#x}"
    # Clears the old file, and the old pad header if there is one.
    rom[wrap:limit if follow_pad else wrap + old_size] = b"\xff" * ((limit if follow_pad else wrap + old_size) - wrap)
    head = bytearray(WRAP_HEADERS[wrap])
    head[20:23] = new_size.to_bytes(3, "little")
    head[0x18:0x1B] = (new_size - 0x18).to_bytes(3, "little")
    rom[wrap:wrap + 0x30] = head
    rom[blob_off:blob_off + len(new_blob)] = new_blob
    rom[wrap:wrap + new_size] = fix_ffs(bytes(rom[wrap:wrap + new_size]))
    if follow_pad and aligned_end < limit:
        pad = bytearray(b"\xff" * 24)
        pad[18:20] = b"\xf0\x00"
        pad[20:23] = (limit - aligned_end).to_bytes(3, "little")
        pad[23] = 0xF8
        rom[aligned_end:aligned_end + 24] = fix_ffs(bytes(pad))
    # Directory entries hold the decompressed size, which does not change, so they stay as they are.
    assert all(size == len(pei) for _, _, _, size, _ in bios), f"directory size differs from the decompressed {len(pei):#x}"
    log(f"- Boot blob: {clen + 0x100:#x} -> {len(new_blob):#x} bytes, room for {limit - blob_off:#x}; {len(bios)} directory entries unchanged at {len(pei):#x}")


WRAP_HEADERS = {}


def apcb_walk(blob):
    """Returns (header_size, apcb_size, groups); each group is (header bytes, [raw entries])."""
    hdr, ver, size = struct.unpack_from("<HHI", blob, 4)
    assert blob[:4] == b"APCB" and ver == 0x20, "only APCB v2 is handled here"
    groups, off = [], hdr
    while off < size:
        ghdr, gsize = struct.unpack_from("<H", blob, off + 6)[0], struct.unpack_from("<I", blob, off + 12)[0]
        assert ghdr >= 16 and gsize >= ghdr and off + gsize <= size, f"bad APCB group at {off:#x}"
        entries, o, end = [], off + ghdr, off + gsize
        while o < end:
            esize = struct.unpack_from("<H", blob, o + 4)[0]
            assert esize >= 16 and o + esize <= end, f"bad APCB entry at {o:#x}"
            entries.append(bytes(blob[o:o + esize]))
            o += (esize + 3) & ~3
        groups.append((bytes(blob[off:off + ghdr]), entries))
        off += gsize
    return hdr, size, groups


def apcb_rebuild(blob, slot, sodimm):
    """Swaps desktop DIMM tables for the laptop's SODIMM ones, keeping every other entry byte for byte."""
    hdr, _, groups = apcb_walk(blob)
    out = bytearray(blob[:hdr])
    for ghead, entries in groups:
        gh = bytearray(ghead)
        if ghead[:4] == b"MEMG":
            kept = [e for e in entries if struct.unpack_from("<H", e, 2)[0] not in range(0x41, 0x46) and struct.unpack_from("<H", e, 2)[0] not in range(0x59, 0x5E)]
            entries = sorted(kept + sodimm, key=lambda e: struct.unpack_from("<H", e, 2) + struct.unpack_from("<H", e, 6))
        body = b"".join(e + b"\0" * (-len(e) & 3) for e in entries)
        struct.pack_into("<I", gh, 12, len(gh) + len(body))
        out += gh + body
    assert len(out) <= slot, f"APCB grew past its slot: {len(out):#x} > {slot:#x}"
    struct.pack_into("<I", out, 8, len(out))
    out[0x10] = 0
    out[0x10] = -sum(out) & 0xFF
    return bytes(out) + b"\xff" * (slot - len(out))


def patch_apcb(rom, lap_rom):
    """Gives every Zen 1 APCB the laptop's SODIMM tables, since which instance gets used on this board is unknown."""
    lap = lap_rom[0x149000:0x14D000]
    _, _, lg = apcb_walk(lap)
    sodimm = [e for gh, es in lg if gh[:4] == b"MEMG" for e in es if struct.unpack_from("<H", e, 2)[0] in range(0x59, 0x5E)]
    assert sorted(struct.unpack_from("<H", e, 2)[0] for e in sodimm) == list(range(0x59, 0x5E)), "laptop SODIMM tables not found"
    target = None
    for m in re.finditer(rb"\$BHD", rom):
        o = m.start()
        if o % 0x1000:
            continue
        chk, cnt = struct.unpack_from("<II", rom, o + 4)
        if cnt > 64 or fletcher32(rom[o + 8:o + 16 + cnt * 24]) != chk:
            continue
        for i in range(cnt):
            e = o + 16 + i * 24
            if rom[e] == 0x66:
                a = struct.unpack_from("<Q", rom, e + 8)[0] & 0xFFFFFF
                if struct.unpack_from("<H", rom, a + 24)[0] == 0x8011:
                    target = (o, cnt)
    assert target, "Zen 1 BIOS directory not found"
    o, cnt = target
    slots = []
    for i in range(cnt):
        e = o + 16 + i * 24
        if rom[e] in (0x60, 0x68):
            size, addr = struct.unpack_from("<IQ", rom, e + 4)
            slots.append((addr & 0xFFFFFF, size))
    # The laptop's DataBus rows are 44 bytes and the donor ABL's are 52, so the donor's own table must stay.
    donor_bus = [e for a, s in slots for gh, es in apcb_walk(bytes(rom[a:a + s]))[2] if gh[:4] == b"MEMG" for e in es if struct.unpack_from("<H", e, 2)[0] == 0x5B]
    assert donor_bus and (len(donor_bus[0]) - 16) % 52 == 0, "donor SODIMM DataBus table not found or in another format"
    sodimm = [donor_bus[0] if struct.unpack_from("<H", e, 2)[0] == 0x5B else e for e in sodimm]
    # The donor has MaxFreq instance 1 as well, with the same body as instance 0, so it must not disappear.
    maxfreq = bytearray(next(e for e in sodimm if struct.unpack_from("<H", e, 2)[0] == 0x5C))
    struct.pack_into("<H", maxfreq, 6, 1)
    sodimm.append(bytes(maxfreq))
    for a, s in slots:
        rom[a:a + s] = apcb_rebuild(bytes(rom[a:a + s]), s, sodimm)
    log(f"- Memory: laptop SODIMM tables placed in {len(slots)} Zen 1 APCB entries of directory {o:#x}, except DataBus, which keeps the donor's format; desktop DIMM tables removed there. Vermeer APCB left as is")


def patch_dxe(rom, dump):
    fvh = [m.start() - 40 for m in re.finditer(b"_FVH", rom)]
    for start in fvh:
        if start < 0:
            continue
        fvlen = struct.unpack_from("<Q", rom, start + 32)[0]
        if not 0x1000 < fvlen <= len(rom) - start:
            continue
        fv = rom[start:start + fvlen]
        try:
            files, free_at = fv_files(fv)
        except (ValueError, struct.error):
            continue
        target = [f for f in files if f[2] == WRAPPER]
        if target:
            break
    else:
        raise SystemExit("DXE wrapper not found")
    w_off, w_size, _ = target[0]
    assert all(fv[o + 19] & 0x38 == 0 for o, s, g in files if o > w_off), "a moved outer file needs alignment"
    sec = bytes(fv[w_off + 24:w_off + w_size])
    assert sec[3] == 0x02 and sec[4:20] == LZMA_GUID
    data_off = struct.unpack_from("<H", sec, 20)[0]
    payload = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(sec[data_off:])

    out = bytearray()
    log(f"- DXE payload: {len(payload):#x} bytes, sections {[(hex(o), hex(s), hex(t)) for o, s, t in sections(payload)]}")
    changed = False
    for so, ss, t in sections(payload):
        body = payload[so + 4:so + ss]
        while len(out) < so and not changed:
            out += b"\0"
        out += b"\0" * (-len(out) & 3)
        if t == 0x17 and body[40:44] == b"_FVH":
            files2, end = fv_files(body)
            if any(g == "B1DA0ADF-4F77-4070-A88E-BFFE1C60529A" for _, _, g in files2):
                body = rebuild_main(bytearray(body), files2, end, dump)
                changed = True
        out += (len(body) + 4).to_bytes(3, "little") + bytes([t]) + body
    assert changed, "FV with AMITSE not found in the DXE payload"
    with tempfile.TemporaryDirectory(dir=os.path.dirname(OUT_ROM)) as tmp:
        open(f"{tmp}/p", "wb").write(out)
        subprocess.run([f"{BIN}/LzmaCompress", "-e", "-o", f"{tmp}/z", f"{tmp}/p"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        comp = open(f"{tmp}/z", "rb").read()
    assert lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(comp) == bytes(out)
    new_sec = (data_off + len(comp)).to_bytes(3, "little") + sec[3:data_off] + comp
    hdr = bytearray(fv[w_off:w_off + 24])
    hdr[20:23] = (24 + len(new_sec)).to_bytes(3, "little")
    wrap = fix_ffs(bytes(hdr) + new_sec)
    new_fv = bytearray(fv[:w_off]) + wrap
    for o, s, g in files:
        if o > w_off:
            new_fv += b"\xff" * (-len(new_fv) & 7) + fv[o:o + s]
    assert len(new_fv) <= fvlen, "outer DXE volume overflow"
    tail_free = fvlen - len(new_fv)
    new_fv += b"\xff" * tail_free
    rom[start:start + fvlen] = new_fv
    log(f"- DXE wrapper: {w_size:#x} -> {len(wrap):#x} bytes, {tail_free} bytes free in the outer volume")


def ffs_with_dsdt(ffs, aml):
    """Swaps the DSDT in a raw section of an FFS file, keeping any other sections."""
    head = bytearray(ffs[:24])
    body = ffs[24:]
    parts, swapped = [], 0
    for so, ss, t in sections(body):
        data = body[so + 4:so + ss]
        if t == 0x19 and data[:4] == b"DSDT":
            data = aml
            swapped += 1
        sec = (len(data) + 4).to_bytes(3, "little") + bytes([t]) + data
        parts.append(sec + b"\0" * (-len(sec) & 3))
    assert swapped == 1, f"expected one raw DSDT section, found {swapped}"
    new = b"".join(parts)
    head[20:23] = (24 + len(new)).to_bytes(3, "little")
    return fix_ffs(bytes(head) + new)


def patch_ec_setup(ffs):
    """Stops AsusEcDxeBs reading and rewriting Setup: it uses the laptop's 0x14F size unchecked, and the donor's Setup is 0x1C6.

    It only needs two laptop options from there, Internal Pointing Device and Wake On Lid Open, so they get the laptop's
    default, Enabled, in the stack slots the following code reads. The patched range holds no relocations.
    """
    b = bytearray(ffs)
    so = next(x for x in sections(ffs[24:]) if x[2] == 0x10)[0]
    pe = 24 + so + 4
    assert b[pe + 0x4AA:pe + 0x4AF] == bytes.fromhex("bb4f010000") and b[pe + 0x526:pe + 0x529] == bytes.fromhex("ff5048") and b[pe + 0x559:pe + 0x55C] == bytes.fromhex("ff5058"), "AsusEcDxeBs is not the expected build"
    code = bytes.fromhex("c684248200000001" "c684248300000001")  # movb $1,0x82(%rsp); movb $1,0x83(%rsp)
    b[pe + 0x4FC:pe + 0x55C] = code + b"\x90" * (0x60 - len(code))
    return fix_ffs(bytes(b))


def rebuild_main(fv, files, end, dump):
    laptop = {}
    for guid, why in REPLACE_DXE.items():
        laptop[guid] = guid_file(dump, guid)
    dsdt_guid = "C118F50D-391D-45F4-B3D3-11BC931AA56D"
    laptop[dsdt_guid] = ffs_with_dsdt(laptop[dsdt_guid], open(DSDT_AML, "rb").read())
    log(f"- DSDT: laptop's, without static Processor objects ({os.path.getsize(DSDT_AML)} bytes)")
    existing = {g for _, _, g in files}
    new = bytearray(fv[:files[0][0]])
    replaced = []
    cbs_done = []
    for o, s, g in files:
        blob = bytes(fv[o:o + s])
        src = laptop.get(g)
        if g.startswith(ALSO_DSDT):
            base = laptop["C118F50D-391D-45F4-B3D3-11BC931AA56D"]
            if g.startswith("8FF19984"):
                base = ffs_with_dsdt(base, open(DSDT_AML.replace(".aml", "_vermeer.aml"), "rb").read())
            b = bytearray(base)
            b[:16] = fv[o:o + 16]
            src = fix_ffs(bytes(b))
        if src is not None:
            blob = src
            replaced.append(g[:8])
        if g in CBS_BLOCKS:
            blob = patch_cbs_file(blob, g, 0x10)
            cbs_done.append(g)
        assert fv[o + 19] & 0x38 == 0, f"{g}: needs alignment, which is not handled"
        new += b"\xff" * (-len(new) & 7) + blob
    assert sorted(cbs_done) == sorted(g for g in CBS_BLOCKS if g != CBS_PEI), f"CBS DXE files patched: {cbs_done}"
    log(f"- FV_MAIN: replaced {replaced}")
    for name in DXE_MODULES:
        if name == "ReBarDxe":
            raw = open(REBAR_FFS, "rb").read()
            assert hashlib.sha256(raw).hexdigest() == REBAR_SHA, "ReBarDxe.ffs is not upstream 0.3"
            ffs = valid_state(raw)
        else:
            ffs = named_file(dump, name)
        g = str(uuid.UUID(bytes_le=ffs[:16])).upper()
        assert g not in existing, f"{name}: {g} already exists in the donor"
        if name == "AsusEcDxeBs":
            ffs = patch_ec_setup(ffs)
        new += b"\xff" * (-len(new) & 7) + ffs
    log(f"- FV_MAIN: added {len(DXE_MODULES) - 1} laptop modules and ReBarDxe 0.3: {', '.join(DXE_MODULES)}")
    # The same platform-neutral builds as in unlocked_bios_mod.
    for rel, sha in DRIVERS.items():
        assert hashlib.sha256(open(f"{ROOT}/drivers/{rel}", "rb").read()).hexdigest() == sha, f"{rel} is not the tested build"
    for name, guid in (("BadRamDxe", DRIVER_GUID), ("LinkRetrainDxe", LR_GUID)):
        assert guid not in existing, f"{name} already exists in the donor"
        with tempfile.TemporaryDirectory(dir=os.path.dirname(OUT_ROM)) as tmp:
            driver = make_driver_ffs(tmp, name, guid)
        new += b"\xff" * (-len(new) & 7) + driver
        log(f"- FV_MAIN: added {name}, {len(driver)} bytes")
    blocks = (len(new) + 0xFFF) // 0x1000
    size = blocks * 0x1000
    new += b"\xff" * (size - len(new))
    struct.pack_into("<Q", new, 32, size)
    struct.pack_into("<I", new, 0x38, blocks)
    hlen = struct.unpack_from("<H", new, 48)[0]
    struct.pack_into("<H", new, 50, 0)
    struct.pack_into("<H", new, 50, -sum(struct.unpack(f"<{hlen // 2}H", bytes(new[:hlen]))) & 0xFFFF)
    log(f"- FV_MAIN: {len(fv):#x} -> {size:#x} bytes")
    return bytes(new)


OUT_ROM = None
DSDT_AML = None
LAP_BYTES = None


def main(donor, laptop, dump, conv, dsdt, out):
    global OUT_ROM, DSDT_AML, LAP_BYTES
    OUT_ROM = os.path.abspath(out)
    DSDT_AML = os.path.abspath(dsdt)
    outdir = os.path.dirname(OUT_ROM)
    os.makedirs(outdir, exist_ok=True)
    rom = bytearray(open(donor, "rb").read())
    assert len(rom) == 16 << 20, "expected a 16 MiB donor"
    log(f"# unlocked_bios_mod experimental build report\n\nNever booted on any laptop.\n\n- Donor SHA-256: `{hashlib.sha256(rom).hexdigest()}`\n- Laptop SHA-256: `{hashlib.sha256(open(laptop, 'rb').read()).hexdigest()}`")
    lap_bytes = open(laptop, "rb").read()
    LAP_BYTES = lap_bytes
    # The laptop's EC firmware sits at the start of the chip. The donor has nothing there, because its board has no such EC.
    assert rom[:EC_SIZE] == b"\xff" * EC_SIZE and lap_bytes[EC_SIZE:0x20000] == b"\xff" * (0x20000 - EC_SIZE), "EC area is not where expected"
    rom[:EC_SIZE] = lap_bytes[:EC_SIZE]
    log(f"- EC firmware: laptop's {EC_SIZE:#x} bytes copied to the start of the chip")
    # Laptop board tables live in its uncompressed PEI volume.
    lap_fv_at = 0xD80000
    lap_fv = lap_bytes[lap_fv_at:lap_fv_at + struct.unpack_from("<Q", lap_bytes, lap_fv_at + 32)[0]]
    lfiles, _ = fv_files(lap_fv)
    lo, ls = [(o, s) for o, s, g in lfiles if g == MODULE_ZP][0]
    laptop_mod = lap_fv[lo:lo + ls]
    # Capture the wrapper header of the boot blob before patch_boot clears the file.
    for m in re.finditer(rb"\$BHD|\$BL2", rom):
        o = m.start()
        if o % 0x100 == 0:
            chk, cnt = struct.unpack_from("<II", rom, o + 4)
            if cnt <= 64:
                for i in range(cnt):
                    e = o + 16 + i * 24
                    if rom[e] == 0x62:
                        a = struct.unpack_from("<Q", rom, e + 8)[0] & 0xFFFFFF
                        WRAP_HEADERS[a - 0x30] = bytes(rom[a - 0x30:a])
    patch_apcb(rom, lap_bytes)
    patch_boot(rom, laptop_mod, conv, dump, outdir)
    patch_dxe(rom, dump)
    open(OUT_ROM, "wb").write(rom)
    log(f"\n- Output SHA-256: `{hashlib.sha256(rom).hexdigest()}`")
    open(OUT_ROM + ".report.md", "w").write("\n".join(report) + "\n")


if __name__ == "__main__":
    assert fletcher32(b"\x01\x02") == ((0xFFFF + 0x0201) % 0xFFFF + 0xFFFF) % 0xFFFF << 16 | (0xFFFF + 0x0201) % 0xFFFF
    main(*sys.argv[1:7])
