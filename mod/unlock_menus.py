#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Opens the hidden Setup tabs of the GL702ZC BIOS 306 (AMITSE) and shows AMD CBS and PBS, on ASUS's own modules.

Pure functions, called by build_rom.py --unlock. Each change was read from ASUS's AMITSE code (offsets are file
offsets in the AMITSE PE32, equal to RVAs); every write first checks the stock bytes.
Self-test: python3 -I unlock_menus.py
"""
import struct
import uuid

SETUP_FS = uuid.UUID("7B59104A-C00D-4158-87FF-F04D6396A915").bytes_le
CBS_FS = uuid.UUID("B04535E3-3004-4946-9EB7-149428983053").bytes_le
PBS_FS = uuid.UUID("B863B959-0EC6-4033-99C1-8FD89F040222").bytes_le
AMITSE_SIZE = 1570592
TABS, HIDDEN, PAGE_LIST, PAGE_IDS = 0x1438F0, 0x1439F0, 0xEEBA8, 0x11E140
ADV_AMI, CHIPSET = 0x2712, 0x2713
# Question opcodes: each starts with Prompt, Help and QuestionId after the 2-byte op header.
# shortcut: 0x19 is GRAY_OUT_IF (never matches), Time is 0x1B, so Time questions stay hidden; fixing it changes
# the DXE zone of every image already flashed, so do it with the next image that is retested on hardware.
QUESTION_OPS = {0x05, 0x06, 0x07, 0x08, 0x0C, 0x0F, 0x19, 0x1A, 0x1C, 0x23}
# Access bytes seen on ordinary controls; 0x04 is the bit UEFI-Editor's "Access Level 05" sets to show an item.
PLAIN_ACCESS = {0x01, 0x09, 0x21, 0x29}


def _put(pe, off, old, new):
    assert bytes(pe[off:off + len(old)]) == old, f"AMITSE {off:#x}: not stock 306"
    pe[off:off + len(new)] = new


def _entry(guid, page):
    return guid + struct.pack("<H", page) + bytes(14)


def patch_amitse(pe):
    pe = bytearray(pe)
    assert len(pe) == AMITSE_SIZE, "AMITSE is not the stock 306 build"
    # The tab builder skips these page ids by name (cmp ax,r8w / je). With the id set to 0 it skips formset roots
    # (page 0) instead, which keeps CBS and PBS from becoming tabs of their own.
    for at, page in ((0x8BD03, ADV_AMI), (0x8BD13, CHIPSET)):
        _put(pe, at, b"\x41\xb8" + struct.pack("<I", page), b"\x41\xb8" + bytes(4))
    # Tab table, 8 slots of {formset, page}: pages listed get parent 0, so they sit on the tab bar. Slots 1 and 2
    # hold 0x271B and 0x2716, the second Save & Exit and the second Main.
    _put(pe, TABS + 0x20, _entry(SETUP_FS, 0x271B), _entry(SETUP_FS, ADV_AMI))
    _put(pe, TABS + 0x40, _entry(SETUP_FS, 0x2716), _entry(SETUP_FS, CHIPSET))
    # Pages in this 5-slot list get flag bit 0, which hides them from the tab bar. 0x2711 and 0x271B no longer
    # need it; the CBS and PBS roots do, so that they are reached from Advanced and not as tabs.
    _put(pe, HIDDEN + 0x40, _entry(SETUP_FS, 0x2711), _entry(CBS_FS, 0))
    _put(pe, HIDDEN + 0x60, _entry(SETUP_FS, 0x271B), _entry(PBS_FS, 0))
    # 0xFFFF-terminated list of tab pages that one init routine (0x8CB94) walks. Two more ids reach into the dword
    # at 0xEEBB4, whose initial -1 becomes 0xFFFF2713, still no valid byte value; kept as in the build tested on the laptop.
    _put(pe, PAGE_LIST + 10, b"\xff" * 6, struct.pack("<3H", ADV_AMI, CHIPSET, 0xFFFF))
    # {formset, page, id} table of AMI pages; Advanced and Chipset leave it, the rest move up and the tail is zeroed.
    # No direct code reference to it was found, so its meaning is unread.
    rows = [bytes(pe[PAGE_IDS + 24 * i:PAGE_IDS + 24 * (i + 1)]) for i in range(6)]
    assert [struct.unpack_from("<H", r, 16)[0] for r in rows] == [0x2711, ADV_AMI, CHIPSET, 0x2715, 0x2714, 0x271B]
    assert pe[PAGE_IDS + 144:PAGE_IDS + 152] == b"\xff" * 8
    keep = [r for r in rows if struct.unpack_from("<H", r, 16)[0] not in (ADV_AMI, CHIPSET)]
    pe[PAGE_IDS:PAGE_IDS + 144] = b"".join(keep) + bytes(144 - 24 * len(keep))
    return bytes(pe)


def ifr_questions(blob):
    """{(prompt, help, qid)} for every question in the IFR form packages of a PE32 or raw blob."""
    keys = set()
    for i in range(len(blob) - 6):
        if blob[i + 3] != 0x02 or blob[i + 4] != 0x0E:
            continue
        end = i + int.from_bytes(blob[i:i + 3], "little")
        if not i + 30 < end <= len(blob):
            continue
        off, found = i + 4, set()
        while off + 2 <= end:
            op, ln = blob[off], blob[off + 1] & 0x7F
            if ln < 2:
                break
            if op in QUESTION_OPS and ln >= 8:
                found.add((blob[off + 2:off + 4], blob[off + 4:off + 6], blob[off + 6:off + 8]))
            off += ln
        if off == end:  # only a package walked to its exact end counts, which rejects false starts
            keys |= found
    return keys


def patch_setupdata(sd, keys):
    """Sets the 0x04 access bit on every plain control that UEFI-Editor's match finds exactly once."""
    sd = bytearray(sd)
    assert sd[:4] == b"$SPF", "not an AMITSESetupData blob"
    changed = 0
    for prompt, help_, qid in sorted(keys):
        # UEFI-Editor's layout: QuestionId at +0, access at +16, Help at +20, Prompt at +48, on even offsets.
        hits = [e for e in range(0, len(sd) - 56, 2) if sd[e:e + 2] == qid and sd[e + 20:e + 22] == help_ and sd[e + 48:e + 50] == prompt]
        if len(hits) == 1 and sd[hits[0] + 16] in PLAIN_ACCESS:
            sd[hits[0] + 16] |= 0x04
            changed += 1
    return bytes(sd), changed


def _selftest():
    pe = bytearray(AMITSE_SIZE)
    pe[0x8BD03:0x8BD09] = b"\x41\xb8\x12\x27\x00\x00"
    pe[0x8BD13:0x8BD19] = b"\x41\xb8\x13\x27\x00\x00"
    for i, page in enumerate((0x2711, 0x271B, 0x2716)):
        pe[TABS + 32 * i:TABS + 32 * i + 32] = _entry(SETUP_FS, page)
    for i, page in ((2, 0x2711), (3, 0x271B)):
        pe[HIDDEN + 32 * i:HIDDEN + 32 * i + 32] = _entry(SETUP_FS, page)
    pe[PAGE_LIST + 10:PAGE_LIST + 16] = b"\xff" * 6
    for i, page in enumerate((0x2711, 0x2712, 0x2713, 0x2715, 0x2714, 0x271B)):
        pe[PAGE_IDS + 24 * i:PAGE_IDS + 24 * i + 24] = SETUP_FS + struct.pack("<II", page, 0x1007 + i)
    pe[PAGE_IDS + 144:PAGE_IDS + 152] = b"\xff" * 8
    out = patch_amitse(bytes(pe))
    assert struct.unpack_from("<H", out, PAGE_IDS + 24 + 16)[0] == 0x2715 and out[PAGE_IDS + 96:PAGE_IDS + 144] == bytes(48)
    try:
        patch_amitse(out)
        raise SystemExit("patched twice")
    except AssertionError:
        pass
    # One IFR package with a OneOf (prompt 0x10, help 0x11, qid 0x22) and a matching SetupData control.
    pkg = b"\x0e\x26" + bytes(36) + b"\x05\x0b\x10\x00\x11\x00\x22\x00" + bytes(3) + b"\x29\x02"
    ifr = (len(pkg) + 4).to_bytes(3, "little") + b"\x02" + pkg
    keys = ifr_questions(b"junk" + ifr + b"junk")
    assert keys == {(b"\x10\x00", b"\x11\x00", b"\x22\x00")}, keys
    sd = bytearray(b"$SPF" + bytes(200))
    sd[100:102], sd[116], sd[120:122], sd[148:150] = b"\x22\x00", 0x09, b"\x11\x00", b"\x10\x00"
    new, n = patch_setupdata(bytes(sd), keys)
    assert n == 1 and new[116] == 0x0D
    print("self-test OK")


if __name__ == "__main__":
    _selftest()
