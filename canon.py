#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Content digest of a flash image that does not depend on how its compressed parts were compressed.

Usage: python3 -I canon.py IMAGE.rom      (prints the digest and any structural problem)

Gap filled: a build whose compressor differs from ours (another zlib, a rebuilt LzmaCompress) gives other bytes and
another SHA-256 for the same firmware. This walks every firmware volume, file and section, decompressing the LZMA
sections and AMD's zlib boot blob, and hashes what is left: bytes outside the volumes, volume headers, each file's
name, type, attributes and content, in order. Positions, sizes, checksums, pad files and free space are left out,
because they follow from the compressed sizes; instead each one is checked here:
  - volume header checksum, file header and data checksums, file state, data alignment, free space erased;
  - sections fill their file exactly;
  - an LZMA header carries the real decompressed size (the firmware's decoder needs it) and the stream ends there;
  - the boot blob's zlib stream has the length its header gives.
So equal digests and no problems mean: the same firmware, packed differently, in valid structures. Whether the
firmware's own decoders accept the other streams is only known from booting them.
"""
import hashlib
import lzma
import struct
import sys
import uuid
import zlib

LZMA_GUID = uuid.UUID("EE4E5898-3914-4259-9D6E-DC7BD79403CF").bytes_le
SECTION_FILES = set(range(0x02, 0x10))  # file types that hold sections; RAW (0x01) and PAD (0xF0) do not
ALIGN = (1, 16, 128, 512, 1024, 4096, 32768, 65536)


class Walk:
    def __init__(self):
        self.h = hashlib.sha256()
        self.problems = []

    def put(self, tag, data=b""):
        self.h.update(tag.encode() + len(data).to_bytes(8, "little") + bytes(data))

    def bad(self, where, what):
        self.problems.append(f"{where}: {what}")

    def fv(self, fv, where):
        hlen = struct.unpack_from("<H", fv, 48)[0]
        if fv[40:44] != b"_FVH" or sum(struct.unpack_from(f"<{hlen // 2}H", fv)) & 0xFFFF:
            return self.bad(where, "volume header invalid")
        length = struct.unpack_from("<Q", fv, 32)[0]
        if length > len(fv):
            return self.bad(where, "volume longer than its container")
        fv = fv[:length]
        erase = 0xFF if struct.unpack_from("<I", fv, 44)[0] & 0x800 else 0x00
        ext = struct.unpack_from("<H", fv, 52)[0]
        off = (ext + struct.unpack_from("<I", fv, ext + 16)[0] + 7) & ~7 if ext else hlen
        self.put("FV", fv[:off])
        while off + 24 <= len(fv):
            head = fv[off:off + 24]
            if head == bytes([erase]) * 24:
                break
            size, ftype, attr, state = int.from_bytes(head[20:23], "little"), head[18], head[19], head[23]
            at = f"{where}+{off:#x}"
            if attr & 0x01 or size < 24 or off + size > len(fv):
                return self.bad(at, "file size invalid or large file")
            h = bytearray(head)
            h[17] = h[23] = 0
            if sum(h) & 0xFF:
                self.bad(at, "file header checksum")
            body = fv[off + 24:off + size]
            if (attr & 0x40 and (sum(body) + head[17]) & 0xFF) or (not attr & 0x40 and head[17] != 0xAA):
                self.bad(at, "file data checksum")
            if state != (0xF8 if erase == 0xFF else 0x07):
                self.bad(at, f"file state {state:#x}")
            if (off + 24) % ALIGN[(attr >> 3) & 7]:
                self.bad(at, "file data misaligned")
            if ftype != 0xF0:  # pad files only fill space
                self.put("FILE", head[:16] + bytes([ftype, attr]))
                if ftype in SECTION_FILES:
                    self.sections(body, at)
                else:
                    self.put("RAW", body)
            off = (off + size + 7) & ~7
        if any(b != erase for b in fv[min(off, len(fv)):]):
            self.bad(where, "free space not erased")

    def sections(self, data, where):
        off = 0
        while off + 4 <= len(data):
            size, t = int.from_bytes(data[off:off + 3], "little"), data[off + 3]
            at = f"{where}/s{off:#x}"
            if size == 0xFFFFFF or size < 4 or off + size > len(data):
                return self.bad(at, "section size invalid")
            body = data[off + 4:off + size]
            if t == 0x02:
                self.guided(body, at)
            elif t == 0x17:
                self.put("FVIMAGE")
                self.fv(body, at)
            else:
                self.put(f"SEC{t:02x}", body)
            off = (off + size + 3) & ~3
        if off < len(data):
            self.bad(where, "sections do not fill the file")

    def guided(self, body, at):
        guid, data_off = body[:16], struct.unpack_from("<H", body, 16)[0] - 4
        self.put("GUIDED", body[:data_off])
        payload = body[data_off:]
        if guid == LZMA_GUID:
            usize = struct.unpack_from("<Q", payload, 5)[0]
            d = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE)
            try:
                out = d.decompress(payload)
            except lzma.LZMAError as e:
                return self.bad(at, f"LZMA stream invalid ({e})")
            if usize != len(out):
                self.bad(at, f"LZMA header size {usize:#x}, data {len(out):#x}")
            if not d.eof or any(d.unused_data):
                self.bad(at, "LZMA stream does not end where its section does")
            self.put("LZMA")
            self.sections(out, at + "/lzma")
        elif len(payload) > 0x100 and payload[0x100] == 0x78:  # AMD boot blob: 0x100-byte header, then zlib
            clen = struct.unpack_from("<I", payload, 0x14)[0]
            try:
                out = zlib.decompress(payload[0x100:0x100 + clen])
            except zlib.error as e:
                return self.bad(at, f"zlib stream invalid ({e})")
            if 0x100 + clen != len(payload):
                self.bad(at, "boot blob length differs from its header")
            hdr = bytearray(payload[:0x100])
            hdr[0x14:0x18] = b"\0" * 4
            self.put("ZLIB", hdr + out)
        else:
            self.put("DATA", payload)


def volumes(rom):
    """Top-level firmware volumes: valid header checksum, not inside an earlier one."""
    found, end = [], 0
    pos = rom.find(b"_FVH")
    while pos >= 0:
        s = pos - 40
        if s >= end:
            length, hlen = struct.unpack_from("<Q", rom, s + 32)[0], struct.unpack_from("<H", rom, s + 48)[0]
            if (0x48 <= hlen <= 0x200 and hlen % 2 == 0 and 0x1000 <= length <= len(rom) - s
                    and not sum(struct.unpack_from(f"<{hlen // 2}H", rom, s)) & 0xFFFF):
                found.append((s, length))
                end = s + length
        pos = rom.find(b"_FVH", pos + 1)
    return found


def digest(rom):
    """Returns (hex digest, list of structural problems)."""
    w, at = Walk(), 0
    for s, length in volumes(rom):
        w.put(f"BYTES@{at:#x}", rom[at:s])
        w.put(f"VOLUME@{s:#x}:{length:#x}")
        w.fv(rom[s:s + length], f"{s:#x}")
        at = s + length
    w.put(f"BYTES@{at:#x}", rom[at:])
    return w.h.hexdigest(), w.problems


def check_build(img, exact_sha, content_sha, name):
    """Accepts a build that is byte for byte the release, or the same content in valid structures; exits otherwise."""
    sha = hashlib.sha256(img).hexdigest()
    if sha == exact_sha:
        print(f"{name}: same bytes as the tested release ({sha[:16]}...)")
        return
    d, problems = digest(img)
    if d == content_sha and not problems:
        print(f"NOTE: {name} is not byte for byte the release ({sha[:16]}...): your compressor packs differently. "
              "Its content is the release's exactly and every structure checks out, but these compressed bytes "
              "have never been booted. The release file is the tested one.")
        return
    why = "; ".join(problems[:5]) if problems else "its content differs from the release"
    sys.exit(f"STOP: {name} is not the tested release ({sha[:16]}...): {why}. Do not flash it. Please open an issue.")


def _self_test():
    """A one-file volume packed two ways must give one digest; an LZMA header without the size must be flagged."""
    payload = b"\x0c\x00\x00\x19" + b"RAW-DATA"  # one raw section
    def volume(stream):
        sec = bytearray(b"\0\0\0\x02" + LZMA_GUID + b"\x18\x00\x01\x00" + stream)
        sec[:3] = len(sec).to_bytes(3, "little")
        f = bytearray(b"\x11" * 16 + b"\0\0\x07\0" + (24 + len(sec)).to_bytes(3, "little") + b"\xf8") + sec
        f[17] = 0xAA  # no data checksum
        f[16] = -(sum(f[:16]) + sum(f[18:23])) & 0xFF  # header checksum leaves out bytes 17 and 23
        hdr = bytearray(0x48)
        hdr[40:44], hdr[44:48] = b"_FVH", (0x800).to_bytes(4, "little")
        hdr[32:40], hdr[48:50] = (0x1000).to_bytes(8, "little"), (0x48).to_bytes(2, "little")
        hdr[50:52] = (-sum(struct.unpack("<36H", bytes(hdr))) & 0xFFFF).to_bytes(2, "little")
        fv = bytes(hdr) + bytes(f)
        return fv + b"\xff" * (0x1000 - len(fv))
    def alone(preset, size):
        raw = lzma.compress(payload, format=lzma.FORMAT_RAW, filters=[{"id": lzma.FILTER_LZMA1, "preset": preset}])
        return bytes([93]) + (1 << 20).to_bytes(4, "little") + size.to_bytes(8, "little") + raw
    a, b = digest(volume(alone(0, len(payload)))), digest(volume(alone(9, len(payload))))
    try:
        lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(alone(0, len(payload)))
        assert a == b and not a[1] and volume(alone(0, 12)) != volume(alone(9, 12)), (a, b)
    except lzma.LZMAError:  # liblzma before 5.4 refuses the end marker Python's encoder writes even after a known size
        pass
    assert any("LZMA header size" in p for p in digest(volume(alone(0, 2**64 - 1)))[1])


if __name__ == "__main__":
    _self_test()
    d, problems = digest(open(sys.argv[1], "rb").read())
    print(d)
    for p in problems:
        print("PROBLEM:", p)
    sys.exit(1 if problems else 0)
