#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Bakes AMD's 65 W Eco limits into the defaults of the Matisse/Vermeer AMD CBS (`AmdSetup`, 0x611 bytes).

Default: PBO Manual with PPT 88 W, TDC 60 A, EDC 90 A. The values come from code, not from NVRAM `StdDefaults`, so a
variable reset or `Load Defaults` gives them back. A 65 W part already runs at these limits; a 105 W part such as the
5950X is held to 65 W Eco.

The CBS default writers store each field with fixed instructions, zeros through a register (`edx` = 0), so the new
immediates do not fit one for one. Each straight block of stores is decoded into the bytes it writes, the limits are
changed, and the block is re-encoded in the same space, writing exactly the same offsets. Gap filled: no community
tool re-encodes such blocks. Self-test: python3 -I cbs_defaults.py
"""
import hashlib
import struct

PBO, PPT, TDC, EDC = 0x156, 0x157, 0x15B, 0x15F
PBO_AUTO, PBO_MANUAL = 0x0F, 0x02
ECO65 = {PPT: 88, TDC: 60, EDC: 90}

# File GUID -> (block start, block end, modrm rm of the base register, known 8-bit regs, sha256 of the original block).
# Offsets are in the PE32 or TE body. Each block is straight-line code with no branch target, call or relocation
# inside, and `edx` is only set by the `xor %edx,%edx` at function entry (checked on the first build, 2026-12-22).
BLOCKS = {
    # DXE, has the CBS menu; x64, base rcx.
    "8E38A88A-C267-4131-A8CD-C0BC80A24CB5": (0x3E95, 0x3F0B, 1, {2: 0}, "0159fd76c227eb7f50704c09d042fe0cbfbde4c01cc257cfbe11a2db1bdadadf"),
    # DXE without a menu, same layout; x64, base rcx.
    "338E6713-0295-4C05-A0BB-D945A4595F11": (0xB79, 0xBEF, 1, {2: 0}, "0159fd76c227eb7f50704c09d042fe0cbfbde4c01cc257cfbe11a2db1bdadadf"),
    # PEI (TE, IA32), gated on Castle Peak, Matisse and Vermeer; base eax, cl = 0xFF from `mov $0xff,%cl` at entry.
    "ABCDFB96-ED90-4C7E-A82B-EC98F99305ED": (0xAD2, 0xB46, 0, {1: 0xFF, 2: 0}, "867bafb3edc89718998973aa9b36e9c0bd44e78ed3bedc160febde1be49489c3"),
}
NOPS = {1: b"\x90", 2: b"\x66\x90", 3: b"\x0f\x1f\x00", 4: b"\x0f\x1f\x40\x00"}


def decode(code, rm, regs8):
    """Returns {offset: byte} written by a run of `op disp32(base)` stores, in order. Stops at the first NOP."""
    mem, i = {}, 0
    while i < len(code):
        if any(code[i:i + len(n)] == n for n in NOPS.values()):
            pad = code[i:]
            while pad:
                n = next(n for n in sorted(NOPS.values(), key=len, reverse=True) if pad.startswith(n))
                pad = pad[len(n):]
            break
        o16 = code[i] == 0x66
        j = i + o16
        op, modrm = code[j], code[j + 1]
        assert modrm >> 6 == 2 and modrm & 7 == rm, f"unexpected addressing at +{i:#x}"
        reg = (modrm >> 3) & 7
        disp = struct.unpack_from("<i", code, j + 2)[0]
        k = j + 6
        if op in (0xC6, 0xC7):
            assert reg == 0, f"not a mov at +{i:#x}"
            n = 1 if op == 0xC6 else 2 if o16 else 4
            assert not (op == 0xC6 and o16)
            vals = code[k:k + n]
            k += n
        elif op == 0x88:
            assert not o16 and reg in regs8, f"8-bit store from unknown register {reg} at +{i:#x}"
            vals = bytes([regs8[reg]])
        elif op == 0x89:
            assert reg == 2 and regs8.get(2) == 0, f"store from a register other than zero edx at +{i:#x}"
            vals = bytes(2 if o16 else 4)
        else:
            raise AssertionError(f"opcode {op:#x} at +{i:#x} is not a store")
        for t, b in enumerate(vals):
            mem[disp + t] = b
        i = k
    return mem


def encode(mem, rm, length):
    """Shortest simple encoding of `mem`, writing exactly its offsets: zeros through edx, the rest as immediates."""
    out = bytearray()
    offs = sorted(mem)
    runs, start = [], offs[0]
    for a, b in zip(offs, offs[1:] + [None]):
        if b != a + 1:
            runs.append((start, a + 1))
            start = b
    for s, e in runs:
        p = s
        while p < e:
            n = 4 if e - p >= 4 else 2 if e - p >= 2 else 1
            chunk = bytes(mem[p + t] for t in range(n))
            disp = struct.pack("<i", p)
            if chunk == bytes(n):
                op = {4: b"\x89", 2: b"\x66\x89", 1: b"\x88"}[n]
                out += op + bytes([0x80 | 2 << 3 | rm]) + disp
            else:
                op = {4: b"\xc7", 2: b"\x66\xc7", 1: b"\xc6"}[n]
                out += op + bytes([0x80 | rm]) + disp + chunk
            p += n
    assert len(out) <= length, f"re-encoded block needs {len(out)} bytes, has {length}"
    while len(out) < length:
        out += NOPS[min(4, length - len(out))]
    return bytes(out)


def patch_block(body, guid):
    """Returns (new body, summary). Asserts the original fields hold CBS's stock defaults first."""
    s, e, rm, regs8, digest = BLOCKS[guid]
    old = bytes(body[s:e])
    if digest:
        assert hashlib.sha256(old).hexdigest() == digest, f"{guid[:8]}: block changed"
    mem = decode(old, rm, regs8)
    fields = {PBO: 1, PPT: 4, TDC: 4, EDC: 4}
    get = lambda off, n: int.from_bytes(bytes(mem[off + t] for t in range(n)), "little")
    assert all(off + t in mem for off, n in fields.items() for t in range(n)), f"{guid[:8]}: block lacks a PBO field"
    assert (get(PBO, 1), get(PPT, 4), get(TDC, 4), get(EDC, 4)) == (PBO_AUTO, 0, 0, 0), f"{guid[:8]}: unexpected stock defaults"
    want = dict(mem)
    want[PBO] = PBO_MANUAL
    for off, val in ECO65.items():
        for t, b in enumerate(val.to_bytes(4, "little")):
            want[off + t] = b
    new = encode(want, rm, len(old))
    assert decode(new, rm, regs8) == want and set(want) == set(mem)
    out = bytearray(body)
    out[s:e] = new
    changed = sorted(o for o in want if want[o] != mem[o])
    return bytes(out), f"{guid[:8]}: {len(old)}-byte store block re-encoded, bytes changed at {[hex(o) for o in changed]}"


# IFR in the CBS menu module, so the menu shows the same defaults. Offsets from the start of the PE32 body.
IFR_GUID = "8E38A88A-C267-4131-A8CD-C0BC80A24CB5"
PBO_ONEOF = bytes.fromhex("05 91 25 03 26 03 fd 00 00 50 56 01 10 10 00 0f 00")
PBO_AUTO_OPT, PBO_MANUAL_OPT = bytes.fromhex("09 07 15 00 10 00 0f"), bytes.fromhex("09 07 2e 00 00 00 02")


def patch_ifr(body):
    b = bytearray(body)
    at = b.find(PBO_ONEOF)
    assert at > 0 and b.find(PBO_ONEOF, at + 1) < 0, "PBO question not found once"
    auto, manual = at + len(PBO_ONEOF), at + len(PBO_ONEOF) + 21
    assert b[auto:auto + 7] == PBO_AUTO_OPT and b[manual:manual + 7] == PBO_MANUAL_OPT
    b[auto + 4], b[manual + 4] = 0x00, 0x10  # EFI_IFR_OPTION_DEFAULT moves from Auto to Manual
    done = []
    for qid, off in ((0xFE, PPT), (0xFF, TDC), (0x100, EDC)):
        head = struct.pack("<HHH", qid, 0x5000, off)
        q = b.find(head)
        assert q > 0 and b.find(head, q + 1) < 0, f"numeric {off:#x} not found once"
        num = q - 6  # opcode 0x07, length 0x9A, prompt, help, then QuestionId
        assert b[num] == 0x07 and b[num + 1] == 0x9A
        d = num + 0x1A
        assert b[d:d + 9] == bytes.fromhex("5b0900000200000000"), f"default of {off:#x} is not 0"
        b[d + 5:d + 9] = ECO65[off].to_bytes(4, "little")
        done.append(f"{off:#x}={ECO65[off]}")
    return bytes(b), f"{IFR_GUID[:8]}: menu default PBO Manual, {', '.join(done)}"


def _selftest():
    # Block shaped like the PEI one: two 0xFF bytes from cl, PBO byte and three zero dwords, scalar fields.
    blk = bytes.fromhex(
        "888856020000" "888857020000" "c680560100000f" "899057010000" "89905b010000" "89905f010000"
        "c680630100000f" "c78064010000c8000000" "899063020000" "889035020000" "c680680100000f" "889069010000"
        "89906a010000" "889073010000" "889074010000" "899075010000" "889079010000" "c6807a01000002")
    BLOCKS["SELFTEST"] = (0, len(blk), 0, {1: 0xFF, 2: 0}, None)
    new, _ = patch_block(blk, "SELFTEST")
    mem = decode(new, 0, {1: 0xFF, 2: 0})
    assert mem[0x256] == mem[0x257] == 0xFF and mem[PBO] == PBO_MANUAL and mem[0x163] == 0x0F
    assert [int.from_bytes(bytes(mem[o + t] for t in range(4)), "little") for o in (PPT, TDC, EDC, 0x164)] == [88, 60, 90, 0xC8]
    assert mem[0x17A] == 2 and mem[0x16A] == 0 and len(new) == len(blk)
    del BLOCKS["SELFTEST"]
    print("self-test OK")


if __name__ == "__main__":
    _selftest()
