#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Builds the laptop's DSDT for the experimental image: static CPU objects removed, _PSL made independent of how CPUs get declared.

Usage: python3 -I make_dsdt.py INPUT.dsl OUTDIR DONOR_VERMEER.dsl
Why: the donor's AcpiUpdateCpuInfo creates a CPUSSDT at boot with one object per thread, as \\_PR.Cxxx or
\\_SB.PLTF.Cxxx depending on a PCD. Keeping the laptop's 16 static P00x objects would declare the CPUs twice.
Compiles with iasl and checks the signature, the checksum and that no Processor object remains. Writes OUTDIR/laptop_dsdt.aml, and laptop_dsdt_vermeer.aml for Matisse and Vermeer. Never touches firmware.
"""
import os
import re
import subprocess
import sys

PSL = '''            Method (_PSL, 0, NotSerialized)  // _PSL: Passive List
            {
                // CPU objects come from the firmware's CPUSSDT, whose style is only known at runtime.
                If (CondRefOf (\\_SB.PLTF.C000))
                {
                    Return (Package (0x04)
                    {
                        \\_SB.PLTF.C000,
                        \\_SB.PLTF.C001,
                        \\_SB.PLTF.C002,
                        \\_SB.PLTF.C003
                    })
                }

                If (CondRefOf (\\_PR.C000))
                {
                    Return (Package (0x04)
                    {
                        \\_PR.C000,
                        \\_PR.C001,
                        \\_PR.C002,
                        \\_PR.C003
                    })
                }

                Return (Package (0x00){})
            }
'''
EXTERNALS = "".join(f"    External (\\_SB.PLTF.C00{i}, DeviceObj)\n    External (\\_PR.C00{i}, ProcessorObj)\n" for i in range(4))


def block_end(lines, start):
    depth, seen = 0, False
    for i in range(start, len(lines)):
        depth += lines[i].count("{") - lines[i].count("}")
        seen = seen or "{" in lines[i]
        if seen and depth == 0:
            return i
    raise ValueError(f"unbalanced block at line {start + 1}")


def transform(text):
    # The decompiler lacks M009's argument count; the SSDT that defines it declares one argument.
    assert "External (M009, IntObj)" in text, "M009 declaration not found"
    text = text.replace("External (M009, IntObj)", "External (M009, MethodObj)    // 1 Arguments")
    text, n = re.subn(r"Return \(M009\) /\* External reference \*/\s*\n\s*Arg1", "Return (M009 (Arg1))", text)
    assert n == 1, f"M009 call sites: {n}"
    lines = text.split("\n")
    starts = [i for i, l in enumerate(lines) if l.strip() == "Scope (_PR)"]
    assert len(starts) == 1, f"Scope (_PR) blocks: {len(starts)}"
    s = starts[0]
    e = block_end(lines, s)
    removed = lines[s:e + 1]
    assert sum(1 for l in removed if l.strip().startswith("Processor (")) == 16, "expected 16 Processor objects"
    lines[s:e + 1] = []
    psl = [i for i, l in enumerate(lines) if "Name (_PSL, Package (0x04)" in l]
    assert len(psl) == 1, f"_PSL objects: {len(psl)}"
    p = psl[0]
    pe = block_end(lines, p)
    body = "\n".join(lines[p:pe + 1])
    assert all(f"\\_PR.P00{i}" in body for i in range(4)), "unexpected _PSL contents"
    lines[p:pe + 1] = PSL.rstrip("\n").split("\n")
    out = "\n".join(lines)
    first = out.index("{", out.index("DefinitionBlock"))
    out = out[:first + 1] + "\n" + EXTERNALS + out[first + 1:]
    assert not re.search(r"\\_PR\.P00|\bHNDL\b|\bTBLD\b", out), "references to the removed scope remain"
    return out, len(removed)


def named_table(lines, name):
    """Returns the start and end lines of a routing table; an empty table fits on one line."""
    i = next(n for n, l in enumerate(lines) if f"Name ({name}, Package" in l)
    return i, (i if "{}" in lines[i] else block_end(lines, i))


def block(lines, name):
    i = next(n for n, l in enumerate(lines) if l.strip() == f"Device ({name})")
    return i, block_end(lines, i)


def to_vermeer(text, donor):
    """The Matisse and Vermeer IO die is laid out differently from Summit's, so that DSDT slot needs its own devices.

    Bridges 05.x, 07.1 and 08.x, plus the root routing and their tables, come from the donor's table for that slot.
    Everything else stays the laptop's. GPP0 to GPPF have the same routing on both, so they are left alone.
    """
    ll, dl = text.split("\n"), donor.split("\n")
    dev_s = block(dl, "GP10")[0]
    dev_e = block(dl, "GP31")[1]
    devices = [re.sub(r"\bPD(11|13|14|30|31)\b", r"PR\1", l) for l in dl[dev_s:dev_e + 1]]
    lap_s = block(ll, "GP17")[0]
    lap_e = block(ll, "GP18")[1]
    ll[lap_s:lap_e + 1] = devices
    tables = {}
    for lap_name, don_name in (("AR00", "AR00"), ("PR00", "PD00"), ("AR11", "AR11"), ("PR11", "PD11"), ("AR13", "AR13"), ("PR13", "PD13"), ("AR14", "AR14"), ("PR14", "PD14"), ("AR30", "AR30"), ("PR30", "PD30"), ("AR31", "AR31"), ("PR31", "PD31")):
        s, e = named_table(dl, don_name)
        tables[lap_name] = [l.replace(f"Name ({don_name},", f"Name ({lap_name},") for l in dl[s:e + 1]]
    for name in ("AR00", "PR00", "AR11", "PR11"):
        s, e = named_table(ll, name)
        ll[s:e + 1] = tables[name]
    for name in ("AR12", "PR12"):
        s, e = named_table(ll, name)
        del ll[s:e + 1]
    s = named_table(ll, "AR11")[1] + 1
    ll[s:s] = [l for name in ("PR13", "AR13", "PR14", "AR14", "PR30", "AR30", "PR31", "AR31") for l in tables[name]]
    out = "\n".join(ll)
    # Wake events follow the donor's table for this slot.
    for old, new in ((r"Notify (\_SB.PCI0.GP18, 0x02) // Device Wake", ["GP10", "GP11"]), (r"Notify (\_SB.PCI0.GP17, 0x02) // Device Wake", ["GP12", "GP13"]), (r"Notify (\_SB.PCI0.GP17.XHC0, 0x02) // Device Wake", ["GP13.XHC0", "GP30", "GP31"])):
        assert out.count(old) == 1, old
        indent = re.search(r"( *)" + re.escape(old), out).group(1)
        out = out.replace(indent + old, "\n".join(f"{indent}Notify (\\_SB.PCI0.{n}, 0x02) // Device Wake" for n in new))
    assert out.count("Scope (_SB.PCI0.GP17.XHC0)") == 1, "USB port scope not found"
    out = out.replace("Scope (_SB.PCI0.GP17.XHC0)", "Scope (_SB.PCI0.GP13.XHC0)")
    assert not re.search(r"\bGP1[78]\b", out), "Summit bridge names remain"
    # The Vermeer board module has no $A80, so the driver that loads the AFN7 SSDTs exits early.
    call = re.search(r"( *)AFN7 \(Local0\)", out)
    assert call and len(re.findall(r"AFN7 \(", out)) == 1, "AFN7 call not found"
    i = call.group(1)
    return out.replace(call.group(0), f"{i}If (CondRefOf (AFN7))\n{i}{{\n{i}    AFN7 (Local0)\n{i}}}")


def canon(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return [re.sub(r"\s+", " ", l).strip() for l in text.split("\n") if l.strip() and "External (" not in l and "DefinitionBlock" not in l]


def compile_dsl(text, outdir, name):
    path = f"{outdir}/{name}.dsl"
    open(path, "w").write(text)
    # -f: the template has zeroed resource descriptors that the DSDT fills in at runtime, which iasl reports as an error.
    r = subprocess.run(["iasl", "-f", "-p", f"{outdir}/{name}", "-oa", path], capture_output=True, text=True)
    print(r.stdout.strip().split("\n")[-1][:120])
    errors = [l for l in r.stdout.split("\n") + r.stderr.split("\n") if re.search(r"Error\s+\d+", l)]
    extra = [e for e in errors if "6090" not in e]
    assert not extra, f"unexpected compile errors: {extra[:6]}"
    aml = open(f"{outdir}/{name}.aml", "rb").read()
    assert aml[:4] == b"DSDT" and sum(aml) & 0xFF == 0, "bad AML output"
    assert not re.search(rb"\x5b\x83[\x01-\x7f]P0", aml), "Processor objects still present"
    return aml


def main(src, outdir, donor_vermeer):
    os.makedirs(outdir, exist_ok=True)
    new, removed = transform(open(src, errors="replace").read())
    aml = compile_dsl(new, outdir, "laptop_dsdt")
    print(f"removed {removed} lines, AML {len(aml)} bytes, checksum ok, OEM {aml[10:16]!r} {aml[16:24]!r}")
    vermeer = compile_dsl(to_vermeer(new, open(donor_vermeer, errors="replace").read()), outdir, "laptop_dsdt_vermeer")
    print(f"Vermeer variant: AML {len(vermeer)} bytes, checksum ok")


if __name__ == "__main__":
    t = 'DefinitionBlock ("", "DSDT", 2, "x", "y", 1)\n{\n External (M009, IntObj)\n Scope (_PR)\n {\n' + "".join(f" Processor (P00{i:X}, {i}, 0x810, 6) {{}}\n" for i in range(16)) + " }\n Method (A) { Return (M009) /* External reference */\n Arg1\n }\n Name (_PSL, Package (0x04) {\n \\_PR.P000, \\_PR.P001, \\_PR.P002, \\_PR.P003\n })\n}\n"
    out, n = transform(t)
    assert "Processor (" not in out and "Method (_PSL" in out and "M009 (Arg1)" in out and n == 19
    main(sys.argv[1], sys.argv[2], sys.argv[3])
