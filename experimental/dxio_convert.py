#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Converts the laptop's board tables to the donor's ComboAM4v2 layout, per CPU family. Data only: writes no ROM.

Usage: python3 -I dxio_convert.py LAPTOP_MODULE DONOR_ZP_MODULE DONOR_MTS_MODULE OUTDIR [--mts-nvme asus-reversed|asus|mirror]
Gap filled: am4ever has no reader for the laptop's 0x3C Summit descriptors. It follows am4ever's approach otherwise:
donor descriptors act as templates and only lanes, device, function and clock request change, each entry with its evidence.
"""
import argparse
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cpm_decode import dxio, gpio, tables

DONOR_DESC = 0x1A4
BASE = 0x14
SATA_EVIDENCE = "The laptop table overlaps x4 3..0 with SATA 2..3, but on hardware the NVMe links at x4 and the only SATA disk hangs from the chipset at 01.3. A SATA M.2 drive would then not work in that slot."


def table(path, sig, mask=None):
    for s, o, b, m in tables(open(path, "rb").read()):
        if s == sig and (mask is None or m == mask):
            return o, b, m
    raise SystemExit(f"{sig} mask={mask} not found in {path}")


def set_desc(tab, i, template=None, engine=None, lanes=None, dev=None, fn=None, clk=None):
    """Same semantics as am4ever's DxioTable.Set: a template copy keeps this slot's terminator flags."""
    o = BASE + i * DONOR_DESC
    if template is not None:
        flags = bytes(tab[o:o + 4])
        t = BASE + template * DONOR_DESC
        tab[o:o + DONOR_DESC] = tab[t:t + DONOR_DESC]
        tab[o:o + 4] = flags
    if engine is not None:
        tab[o + 4] = engine
    if lanes is not None:
        tab[o + 6], tab[o + 7] = lanes
    port = struct.unpack_from("<I", tab, o + 0xC)[0]
    if dev is not None:
        port = port & ~(0x1F << 3) | dev << 3 | 1
    if fn is not None:
        port = port & ~(7 << 8) | fn << 8
    if clk is not None:
        port = port & ~(0xF << 24) | clk << 24
    struct.pack_into("<I", tab, o + 0xC, port)


def laptop_ports(path):
    _, body, mask = table(path, "$A26")
    size, rows = dxio(body)
    assert size == 0x3C, f"expected the Summit layout, got {size}"
    by = {(r[5]["dev"], r[5]["fn"], r[1]): r for r in rows}
    gfx, nvme, sata, chip = by[(3, 1, "PCIe")], by[(1, 1, "PCIe")], by[(0, 0, "SATA")], by[(1, 3, "PCIe")]
    assert (gfx[2], gfx[3]) == (31, 16) and (nvme[2], nvme[3]) == (3, 0), "laptop table changed: review the maps"
    assert (sata[2], sata[3]) == (2, 3) and (chip[2], chip[3]) == (7, 4), "laptop table changed: review the maps"
    # Inferred: on the 0x3C layout the high nibble of byte +0x10 looks like the clock request (x16 reads 5, as on the donor).
    clk = {name: body[BASE + r[0] * 0x3C + 0x10] >> 4 for name, r in (("gfx", gfx), ("nvme", nvme), ("chip", chip))}
    return mask, clk


def convert(donor_body, family, clk, nvme_mode):
    tab = bytearray(donor_body)
    log = []

    def note(what, confidence, evidence):
        log.append({"port": what, "confidence": confidence, "evidence": evidence})

    set_desc(tab, 0, lanes=(31, 16), clk=clk["gfx"])
    note("RX 580 x16 at 03.1, lanes 31..16", "verified" if family == "ZP" else "inferred",
         "Laptop table, DSDT GPP8.VGA and lspci (x16 at 8 GT/s)." + ("" if family == "ZP" else " All 8 catalogued boards use the same GFX lanes on ZP and MTS; Gigabyte states 16..31 x16 in both tables."))
    set_desc(tab, 1, engine=0)
    note("Donor second x8 slot (03.2) disabled", "verified", "The laptop has one x16 device on those lanes.")
    if family == "ZP":
        lanes, conf, ev = (3, 0), "verified", "Laptop table."
    elif nvme_mode == "asus-reversed":
        lanes, conf, ev = (7, 0), "inferred", "Four ASUS B350 modules write M.2 x4 as 0..3 on ZP and 0..7 on MTS in code. The laptop's ZP entry is reversed (3..0), so the same reversal is assumed here."
    elif nvme_mode == "asus":
        lanes, conf, ev = (0, 7), "inferred", "Four ASUS B350 modules write M.2 x4 as 0..7 on MTS in code, without the laptop's reversal."
    else:
        lanes, conf, ev = (4, 7), "inferred", "am4ever's HP profile describes Matisse/Vermeer GPP lanes as mirrored. Contradicted by the ASUS code, kept as a last fallback."
    set_desc(tab, 2, lanes=lanes, dev=1, fn=1, clk=clk["nvme"])
    note(f"M.2 x4 at 01.1, lanes {lanes[0]}..{lanes[1]}", conf, ev)
    set_desc(tab, 3, engine=0)
    note("CPU SATA descriptor disabled", "verified" if family == "ZP" else "inferred", SATA_EVIDENCE)
    note("Chipset x4 at 01.3 kept from the donor (ZP 7..4, MTS 8..11)", "verified" if family == "ZP" else "inferred",
         "Laptop ZP lanes equal the donors'. All 8 catalogued boards map ZP 7..4 to MTS 8..11.")
    return bytes(tab), log


def merge_gpio(laptop, donor_zp, donor_mts):
    """Family delta: keep the laptop's value wherever it wires a pin; other pins take the donor's Matisse value."""
    merged = dict(donor_mts)
    merged.update(laptop)
    changed_by_family = sorted(p for p in donor_zp.keys() & donor_mts.keys() if donor_zp[p] != donor_mts[p])
    return merged, [p for p in changed_by_family if p in laptop]


def main():
    a = argparse.ArgumentParser()
    a.add_argument("laptop")
    a.add_argument("donor_zp")
    a.add_argument("donor_mts")
    a.add_argument("out")
    a.add_argument("--mts-nvme", choices=("asus-reversed", "asus", "mirror"), default="asus-reversed")
    args = a.parse_args()
    os.makedirs(args.out, exist_ok=True)

    mask, clk = laptop_ports(args.laptop)
    report = {"laptop_mask": hex(mask), "clock_requests_inferred": clk, "families": {}}
    for family, path, want in (("ZP", args.donor_zp, 0xBFBF00), ("MTS", args.donor_mts, 0)):
        _, body, m = table(path, "$A26")
        assert m == want, f"{family}: unexpected platform mask {m:#x}"
        new, log = convert(body, family, clk, args.mts_nvme)
        assert len(new) == len(body), "table size must not change"
        assert new[BASE + 16 * DONOR_DESC:] == body[BASE + 16 * DONOR_DESC:], "display block must not change"
        changed = sorted({(i - BASE) // DONOR_DESC for i in range(BASE, len(body)) if new[i] != body[i]})
        assert set(changed) <= {0, 1, 2, 3}, f"{family}: changed unexpected descriptors {changed}"
        open(f"{args.out}/A26_{family}.bin", "wb").write(new)
        _, rows = dxio(new)
        report["families"][family] = {"ports": log, "result": [f"{r[1]} {r[2]}..{r[3]} x{r[4]} dev={r[5]['dev']} fn={r[5]['fn']} clk={r[5].get('clkreq')}" for r in rows], "descriptors_changed": changed}

    lap_gpio = dict(gpio(table(args.laptop, "$A10", 0xFFFF00)[1]))
    zp_gpio = dict(gpio(table(args.donor_zp, "$A10", 0xFFFF00)[1]))
    mts_gpio = dict(gpio(table(args.donor_mts, "$A10", 0)[1]))
    merged, review = merge_gpio(lap_gpio, zp_gpio, mts_gpio)
    report["gpio"] = {"laptop_pins": len(lap_gpio), "donor_mts_pins": len(mts_gpio), "merged_pins": len(merged),
                      "donor_only_kept": sorted(mts_gpio.keys() - lap_gpio.keys()),
                      "pins_the_donor_changes_between_families_but_laptop_overrides": review, "confidence": "inferred"}
    capacity = (len(table(args.donor_mts, "$A10", 0)[1]) - 0x10) // 4 - 1
    assert len(merged) <= capacity, f"GPIO table overflow: {len(merged)} > {capacity}"
    report["gpio"]["capacity"] = capacity
    json.dump(report, open(f"{args.out}/report.json", "w"), indent=1)
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    assert merge_gpio({1: 9}, {1: 2, 2: 3}, {1: 4, 2: 5, 3: 6}) == ({1: 9, 2: 5, 3: 6}, [1])
    main()
