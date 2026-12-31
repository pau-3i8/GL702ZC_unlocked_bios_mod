#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Independent read-back of an experimental image: directories, volumes, tables, and the modules it should contain.

Usage: python3 -I experimental/check.py IMAGE.rom DONOR.rom [LAPTOP.rom]
Exit code 0 only when every check passes. Reads the image from disk, but reuses the builder's FV and section walkers.
"""
import lzma, re, struct, subprocess, sys, tempfile, os, shutil, uuid, zlib
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from assemble import dxio_writes, fletcher32, fv_files, sections, enclosing_fv, DXE_MODULES, PEI_MODULES, PIN_WRITES, MODULE_ZP, MODULE_VMR, WRAPPER, LZMA_GUID, PEI_RUN_BASE
from cpm_decode import dxio, gpio, tables
fails = []
def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
    if not ok:
        fails.append(name)
img = open(sys.argv[1], "rb").read()
don = open(sys.argv[2], "rb").read()
check("size", len(img) == 16 << 20)
n = bad = 0
bios = []
for m in re.finditer(rb"\$PSP|\$PL2|\$BHD|\$BL2", img):
    o = m.start()
    if o % 0x100:
        continue
    chk, cnt = struct.unpack_from("<II", img, o + 4)
    size = 24 if img[o:o + 4] in (b"$BHD", b"$BL2") else 16
    if cnt > 64:
        continue
    n += 1
    if fletcher32(img[o + 8:o + 16 + cnt * size]) != chk:
        bad += 1
    if size == 24:
        for i in range(cnt):
            e = o + 16 + i * 24
            if img[e] == 0x62:
                bios.append(struct.unpack_from("<IQ", img, e + 4))
check("directory checksums", bad == 0, f"{n} directories")
check("boot entries agree", len({(s, a & 0xFFFFFF) for s, a in bios}) == 1, str(len(bios)))
size, addr = bios[0]
addr &= 0xFFFFFF
clen = struct.unpack_from("<I", img, addr + 0x14)[0]
pei = zlib.decompress(img[addr + 0x100:addr + 0x100 + clen])
# Every zlib donor stores the decompressed size in the directory, not the size on flash.
check("directory holds the decompressed boot size", len(pei) == size, f"{size:#x}")
fv = pei[0x20:0x20 + struct.unpack_from("<Q", pei, 0x20 + 32)[0]]
files, _ = fv_files(fv)
def bad_files(volume, listing):
    """Counts files with a wrong header or data checksum, or not live. These volumes all have erase polarity 1."""
    bad = 0
    for o, s, g in listing:
        h = bytearray(volume[o:o + 24]); st = h[23]; fc = h[17]; h[17] = h[23] = 0
        if sum(h) & 0xFF or st != 0xF8:
            bad += 1
        if volume[o + 19] & 0x40 and (sum(volume[o + 24:o + s]) + fc) & 0xFF:
            bad += 1
    return bad
check("PEI FFS checksums and states", bad_files(fv, files) == 0, f"{len(files)} files")
dp = zlib.decompress(don[addr + 0x100:addr + 0x100 + struct.unpack_from('<I', don, addr + 0x14)[0]])
dfv = dp[0x20:0x20 + struct.unpack_from("<Q", dp, 0x20 + 32)[0]]
df, _ = fv_files(dfv)
pad_o, pad_s = max(((o, s) for o, s, g in df if g == "PAD"), key=lambda x: x[1])
behind = [(o, s, g) for o, s, g in df if o >= pad_o + pad_s]
check("PEI files behind the pad unchanged", behind and all(fv[o:o + s] == dfv[o:o + s] for o, s, g in behind), f"{len(behind)} files")
outer = enclosing_fv(img, addr)
of, _ = fv_files(img[outer:outer + struct.unpack_from("<Q", img, outer + 32)[0]])
ends = [(outer + o, outer + o + s) for o, s, g in of]
check("boot FFS files do not overlap", all(ends[i][1] <= ends[i + 1][0] for i in range(len(ends) - 1)))
check("blob ends before the next file", any(a <= addr and addr + 0x100 + clen <= b for a, b in ends))
check("boot volume FFS checksums and states", bad_files(img[outer:outer + struct.unpack_from("<Q", img, outer + 32)[0]], of) == 0, f"{len(of)} files")
def te_of(guid, volume=fv, listing=files):
    o, s = [(o, s) for o, s, g in listing if g == guid][0]
    so, ss, _ = [x for x in sections(volume[o + 24:o + s]) if x[2] == 0x12][0]
    return volume[o + 24 + so + 4:o + 24 + so + ss]
for fam, guid, want in (("ZP", MODULE_ZP, [("PCIe", 31, 16, 3, 1), ("PCIe", 3, 0, 1, 1), ("PCIe", 7, 4, 1, 3)]), ("VMR", MODULE_VMR, [("PCIe", 31, 16, 3, 1), ("PCIe", 7, 0, 1, 1), ("PCIe", 8, 11, 1, 3)])):
    te = te_of(guid)
    body = [b for s, o, b, m in tables(te) if s == "$A26"][0]
    _, rows = dxio(body)
    got = [(r[1], r[2], r[3], r[5]["dev"], r[5]["fn"]) for r in rows]
    check(f"{fam} DXIO table", got == want, str(got))
    check(f"{fam} GPIO present", all(len(gpio(b)) > 0 for s, o, b, m in tables(te) if s == "$A10"))
def ui_names(volume, listing):
    """Exact name per file, from its UI section, so a short name cannot match inside a longer one."""
    names = {}
    for o, s, g in listing:
        if g != "PAD":
            for so, ss, t in sections(volume[o + 24:o + s]):
                if t == 0x15:
                    names.setdefault(volume[o + 24 + so + 4:o + 24 + so + ss].decode("utf-16-le").rstrip("\0"), []).append((o, s))
    return names
pei_ui = ui_names(fv, files)
check("laptop PEI modules present once, by exact UI name", all(len(pei_ui.get(n, [])) == 1 for n in PEI_MODULES))
tes = 0
for o, s, g in files:
    for so, ss, t in sections(fv[o + 24:o + s]) if g != "PAD" else []:
        if t == 0x12:
            te = fv[o + 24 + so + 4:o + 24 + so + ss]
            base, strip = struct.unpack_from("<Q", te, 16)[0], struct.unpack_from("<H", te, 6)[0]
            if base != PEI_RUN_BASE + o + 24 + so + 4 - strip + 0x28:
                fails.append(f"TE base {g}")
            tes += 1
check("all PEI TE images at their run address", not any(f.startswith("TE base") for f in fails), f"{tes} images")
found = None
for m in re.finditer(b"_FVH", img):
    st = m.start() - 40
    if st < 0:
        continue
    ln = struct.unpack_from("<Q", img, st + 32)[0]
    if 0x1000 < ln <= len(img) - st:
        try:
            ff, _ = fv_files(img[st:st + ln])
        except Exception:
            continue
        hit = [x for x in ff if x[2] == WRAPPER]
        if hit:
            found = (st, ln, ff, hit[0])
            break
check("DXE wrapper present", found is not None)
st, ln, ff, (wo, ws, _) = found
sec = img[st + wo + 24:st + wo + ws]
data_off = struct.unpack_from("<H", sec, 20)[0]
pl = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE).decompress(sec[data_off:])
main = None
for so, ss, t in sections(pl):
    if t == 0x17:
        fvb = pl[so + 4:so + ss]
        fl, _ = fv_files(fvb)
        if any(g == "B1DA0ADF-4F77-4070-A88E-BFFE1C60529A" for _, _, g in fl):
            main = (fvb, fl)
check("FV_MAIN present", main is not None)
fvb, fl = main
hl = struct.unpack_from("<H", fvb, 48)[0]
check("FV_MAIN header checksum", sum(struct.unpack(f"<{hl // 2}H", fvb[:hl])) & 0xFFFF == 0)
check("FV_MAIN length", struct.unpack_from("<Q", fvb, 32)[0] == len(fvb), hex(len(fvb)))
dxe_ui = ui_names(fvb, fl)
check("all laptop modules present once, by exact UI name", all(len(dxe_ui.get(n, [])) == 1 for n in DXE_MODULES), f"{len(DXE_MODULES)} modules")
ec_o, ec_s = dxe_ui["AsusEcDxeBs"][0]
ec_pe = next(ec_o + 24 + so + 4 for so, ss, t in sections(fvb[ec_o + 24:ec_o + ec_s]) if t == 0x10)
check("AsusEcDxeBs no longer reads or writes Setup", fvb[ec_pe + 0x4FC:ec_pe + 0x50C] == bytes.fromhex("c684248200000001c684248300000001") and fvb[ec_pe + 0x50C:ec_pe + 0x55C] == b"\x90" * 0x50)
badram = [(o, s) for o, s, g in fl if g == "517C9BF4-F5FF-441E-AA41-555343370151"]
check("BadRamDxe present once, with its UI name", len(badram) == 1 and "BadRamDxe".encode("utf-16-le") in fvb[badram[0][0]:sum(badram[0])])
check("FV_MAIN FFS checksums and states", bad_files(fvb, fl) == 0, f"{len(fl)} files")
check("outer DXE volume FFS checksums and states", bad_files(img[st:st + ln], ff) == 0, f"{len(ff)} files")
oc = [(o, s) for o, s, g in fl if g == "A0327FE0-1FDA-4E5B-905D-B510C45A61D0"]
check("one GPU container", len(oc) == 1)
co, cs = oc[0]
# Board data blocks name a container section by GUID right after the container's GUID; each must resolve to a real section.
container_sections = {fvb[co + 24 + so + 4:co + 24 + so + 20] for so, ss, t in sections(fvb[co + 24:co + cs]) if t == 0x18}
refs = [m.start() for m in re.finditer(re.escape(uuid.UUID("A0327FE0-1FDA-4E5B-905D-B510C45A61D0").bytes_le), fvb) if not co <= m.start() < co + cs]
refs = [r for r in refs if fvb[r + 16:r + 32].strip(b"\0")]
check("GPU container section lookups resolve", refs != [] and all(fvb[r + 16:r + 32] in container_sections for r in refs), f"{len(refs)} lookups, {len(container_sections)} sections")
tail = outer + struct.unpack_from("<Q", img, outer + 32)[0]
check("SEC and reset vector untouched", img[-0x1000:] == don[-0x1000:])
same_nv = img[0x40000:0x60000] == don[0x40000:0x60000]
check("donor NVRAM region untouched", same_nv)
lap = open(sys.argv[3], "rb").read() if len(sys.argv) > 3 else None
from assemble import apcb_walk
if lap:
    check("laptop EC firmware at the start of the chip", img[:0xD000] == lap[:0xD000] and b"$ECDH$" in img[:0xD000])
    lap_fv = lap[0xD80000:0xD80000 + struct.unpack_from("<Q", lap, 0xD80000 + 32)[0]]
    lo, ls = next((o, s) for o, s, g in fv_files(lap_fv)[0] if g == MODULE_ZP)
    def board(te):
        return {(s, m): b for s, o, b, m in tables(te)}
    def only(tabs, sig):
        found = [b for (s, m), b in tabs.items() if s == sig]
        assert len(found) == 1, f"{sig}: {len(found)} tables"
        return found[0]
    lt, zp, vmr = board(lap_fv[lo:lo + ls]), board(te_of(MODULE_ZP)), board(te_of(MODULE_VMR))
    donor_a10 = only(board(te_of(MODULE_VMR, dfv, df)), "$A10")
    check("ZP board tables are the laptop's", all(zp[k] == lt[k] for k in (("$A10", 0xFF), ("$A10", 0xFFFF00), ("$A17", 0xFF), ("$A17", 0xFFFF00), ("$A81", 0xBF), ("$A81", 0xBF00), ("$A81", 0xBF0000))))
    check("ZP $A80 body is the laptop's, with an empty tail", all(zp[("$A80", m)][16:len(lt[("$A80", m)])] == lt[("$A80", m)][16:] and not zp[("$A80", m)][len(lt[("$A80", m)]):].strip(b"\0") for m in (0xFF00, 0xFF00FF)))
    check("$A11 and $A29 are the laptop's on both families", all(only(t, s) == only(lt, s) for t in (zp, vmr) for s in ("$A11", "$A29")))
    check("VMR $A17 body is the laptop's Summit one", only(vmr, "$A17")[16:] == lt[("$A17", 0xFFFF00)][16:])
    # Rule from am4ever: the laptop's value wherever it has a pin, the donor's Vermeer value for the rest.
    check("VMR GPIO is the donor's overlaid with every laptop pin", dict(gpio(only(vmr, "$A10"))) == {**dict(gpio(donor_a10)), **dict(gpio(lt[("$A10", 0xFFFF00)]))})
    def sod(blob):
        return {struct.unpack_from("<HH", e, 2)[0:1] + struct.unpack_from("<H", e, 6): e for gh, es in apcb_walk(blob)[2] if gh[:4] == b"MEMG" for e in es if struct.unpack_from("<H", e, 2)[0] in range(0x41, 0x46) or struct.unpack_from("<H", e, 2)[0] in range(0x59, 0x5E)}
    want = sod(lap[0x149000:0x14D000])
    donor_tables = sod(don[0x25A000:0x25E000])
    want[(0x5B, 0)] = donor_tables[(0x5B, 0)]
    # Every SODIMM table instance the donor has must survive, carrying the laptop's body.
    want[(0x5C, 1)] = want[(0x5C, 0)][:6] + donor_tables[(0x5C, 1)][6:8] + want[(0x5C, 0)][8:]
    check("every donor SODIMM table instance is present", set(donor_tables) == set(want), str(sorted(donor_tables)))
    check("SODIMM DataBus rows are the 52 bytes the donor ABL uses", (len(want[(0x5B, 0)]) - 16) % 52 == 0, hex(len(want[(0x5B, 0)])))
    zero = same = other = 0
    addrs = []
    for m in re.finditer(rb"\$BHD", img):
        o = m.start()
        if o % 0x1000 == 0:
            chk, cnt = struct.unpack_from("<II", img, o + 4)
            if cnt <= 64 and fletcher32(img[o + 8:o + 16 + cnt * 24]) == chk:
                ents = [o + 16 + i * 24 for i in range(cnt)]
                if any(img[e] == 0x66 and struct.unpack_from("<H", img, (struct.unpack_from("<Q", img, e + 8)[0] & 0xFFFFFF) + 24)[0] == 0x8011 for e in ents):
                    addrs = [(struct.unpack_from("<Q", img, e + 8)[0] & 0xFFFFFF, struct.unpack_from("<I", img, e + 4)[0]) for e in ents if img[e] in (0x60, 0x68)]
    for a, sz in addrs:
        blob = img[a:a + sz]
        size = struct.unpack_from("<I", blob, 8)[0]
        zero += sum(blob[:size]) & 0xFF == 0
        same += sod(blob) == want
        def rest(b):
            return [e for gh, es in apcb_walk(b)[2] for e in es if struct.unpack_from("<H", e, 2)[0] not in list(range(0x41, 0x46)) + list(range(0x59, 0x5E))]
        other += rest(blob) == rest(don[a:a + sz])
    # Group 0x1704, type 0x5C: the Vermeer APCB already carries its own SODIMM tables, so it must stay untouched.
    check("Vermeer APCB untouched, with its SODIMM tables", all(img[a:a + 0x4000] == don[a:a + 0x4000] and b"\x04\x17\x5c\x00" in img[a:a + 0x4000] for a in (0x5F9000, 0x60D000)))
    check("Zen 1 APCB checksums", zero == len(addrs) and addrs != [], f"{zero}/{len(addrs)}")
    check("Zen 1 APCB memory tables are the laptop's, with the donor's DataBus", same == len(addrs), f"{same}/{len(addrs)}")
    check("every other APCB entry unchanged", other == len(addrs), f"{other}/{len(addrs)}")
alc = struct.pack("<I", 0x10EC0256)
for fam, guid in (("ZP", MODULE_ZP), ("VMR", MODULE_VMR)):
    te = te_of(guid)
    i = te.find(alc)
    old = te.count(struct.pack("<I", 0x10EC0899)) + te.count(struct.pack("<I", 0x10EC0898))
    check(f"{fam} audio is ALC256 only", i >= 0 and old == 0 and b"\x60\x20\x17\x00\x1a\x21\x17\x00\x43\x22\x17\x00\x10\x23\x17\x00" in te)
    t17 = [b for s_, o_, b, m in tables(te) if s_ == "$A17"]
    check(f"{fam} clock table holds the laptop's single Summit entry", any(t[16:19] == b"\x84\x00\xfe" for t in t17))
check("SMBIOS static data is the laptop's", any(g == "DAF4BF89-CE71-4917-B522-C89D32FBC59F" and b"CHA_FAN1" not in fvb[o:o + s_] for o, s_, g in fl))
def raw_dsdts():
    out = {}
    for o, s_, g in fl:
        if g == "PAD":
            continue
        for so, ss, t in sections(fvb[o + 24:o + s_]):
            d = fvb[o + 24 + so + 4:o + 24 + so + ss]
            if t == 0x19 and d[:4] == b"DSDT":
                out[g[:8]] = d
    return out
ds = raw_dsdts()
# C118F50D is the default, 3642B53D is selected on Summit and Pinnacle, 8FF19984 on Matisse and Vermeer.
zen = {k: v for k, v in ds.items() if k in ("C118F50D", "3642B53D", "8FF19984")}
check("all three DSDT slots for the planned CPUs present", len(zen) == 3, str(sorted(ds)))
check("Summit slots have Summit bridges", all(b"GP17" in zen.get(k, b"") and b"GP18" in zen.get(k, b"") and b"GP13" not in zen.get(k, b"") for k in ("C118F50D", "3642B53D")))
check("Vermeer slot has Vermeer bridges", all(n in zen.get("8FF19984", b"") for n in (b"GP10", b"GP11", b"GP12", b"GP13", b"GP30", b"GP31")) and b"GP17" not in zen.get("8FF19984", b"") and b"GP18" not in zen.get("8FF19984", b""))
for fam, guid in (("ZP", MODULE_ZP), ("VMR", MODULE_VMR)):
    donor_te = te_of(guid, dfv, df)
    check(f"{fam} override no longer writes FCH pins", all(donor_te[a:a + 3] == bytes.fromhex(code) and te_of(guid)[a:a + 3] == b"\x90\x90\x90" for a, code in PIN_WRITES[fam]))
    check(f"{fam} override no longer writes lanes", len(dxio_writes(donor_te, fam)) >= 8 and dxio_writes(te_of(guid), fam) == [], f"{len(dxio_writes(donor_te, fam))} in the donor")
check("Zen DSDTs have no static Processor objects", all(not re.search(rb"\x5b\x83", d) for d in zen.values()))
check("Zen DSDTs carry the laptop's EC and GPU paths", all(d[10:16] == b"_ASUS_" and b"EC0_" in d and b"GPP8" in d for d in zen.values()))
check("Zen DSDT checksums", all(sum(d) & 0xFF == 0 for d in zen.values()))
print("FAILED:" if fails else "ALL PASSED", fails)
sys.exit(1 if fails else 0)
