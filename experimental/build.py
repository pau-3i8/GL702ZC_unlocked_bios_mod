#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Builds the experimental image (Zen 1 to Zen 3) from ASUS's official BIOS files, in one command.

Usage: python3 -I experimental/build.py [--out DIR]

Run `./setup.sh --experimental` once first. From GL702ZC BIOS 306 (board data and ASUS modules), PRIME B350-PLUS
BIOS 6254 (the base: AGESA, PSP, SMU, ABL) and ROG STRIX B350-F GAMING BIOS 6254 (its Matisse/Vermeer DSDT, as the
template for the laptop's DSDT on those CPUs), it:
  1. dumps 306 and STRIX with UEFIExtract and takes the two DSDTs, disassembled with iasl;
  2. builds the laptop's DSDT variants (make_dsdt.py) and converts its PCIe and GPIO tables (dxio_convert.py);
  3. assembles the image (assemble.py) and checks it (check.py);
  4. stops unless the result is byte for byte the published unlocked_bios_mod_experimental.rom, or the same
     content in valid structures (canon.py).
Writes DIR/unlocked_bios_mod_experimental.rom (nobody's data), its build report and its lane report (.ports.json).
Personalize it with experimental/personalize.py. Never touches a chip.
"""
import argparse
import hashlib
import os
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, ROOT)
from build import STOCK_306_SHA, STOCK_ZIP, DONOR_ZIP as STRIX_ZIP, TOOLS, load_capsule  # noqa: E402
from assemble import MODULE_VMR, MODULE_ZP, fletcher32, fv_files  # noqa: E402
from canon import check_build  # noqa: E402

PRIME_ZIP = f"{TOOLS}/PRIME-B350-PLUS-ASUS-6254.zip"
PRIME_SHA = "3b01ebeda5b323f2b5884bb9ef70b2e82bcf7b657897d4fe3656cfe350a3abff"  # the flash image inside, no capsule header
STRIX_SHA = "008897ea4fcbef6fb72edaf4bae57378caf030463fa590ee2f11e0ba522bf066"
EXPERIMENTAL_SHA = "5b93842d787b81e7e4f2943ac7be7d4a976ec52671c184d4da3c8540564d0cdb"  # the published image
# canon.py digest: the same firmware, however its zlib boot blob and LZMA sections are compressed.
EXPERIMENTAL_CONTENT = "54427866f1d658fec5bdbce96175bed79221f69eba2a2225d0131b39ed52a3d0"
UEFIEXTRACT = f"{TOOLS}/UEFITool/build/UEFIExtract/uefiextract"
ACPICA_BIN = f"{TOOLS}/acpica/generate/unix/bin"  # iasl 20230628: its version goes into the AML header
DSDT_LAPTOP = "C118F50D-391D-45F4-B3D3-11BC931AA56D"   # 306's DSDT file
DSDT_VERMEER = "8FF19984-0343-4FC7-9059-B41D13F01B89"  # STRIX's DSDT for Matisse and Vermeer
NAME = "unlocked_bios_mod_experimental.rom"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*cmd, cwd=None):
    env = dict(os.environ, PATH=f"{ACPICA_BIN}{os.pathsep}{os.environ['PATH']}")
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"FAILED: {' '.join(map(str, cmd))}\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
    return r.stdout


def dsdt_from_dump(dump, guid):
    """The raw DSDT section of one FFS file in a UEFIExtract dump."""
    hits = []
    for root, _, files in os.walk(dump):
        parent = os.path.basename(os.path.dirname(root))
        if parent.endswith(guid) and os.path.basename(root).endswith("Raw section") and "body.bin" in files:
            d = open(f"{root}/body.bin", "rb").read()
            if d[:4] == b"DSDT":
                hits.append(d[:struct.unpack_from("<I", d, 4)[0]])
    assert len(hits) == 1, f"expected one DSDT in file {guid}, found {len(hits)}"
    return hits[0]


def pei_volume(rom):
    """The PEI volume inside the BIOS boot blob (type 0x62) of the checksummed $BHD/$BL2 directories, as assemble.py reads it."""
    blobs = set()
    for sig in (b"$BHD", b"$BL2"):
        o = rom.find(sig)
        while o >= 0:
            if o % 0x100 == 0:
                chk, cnt = struct.unpack_from("<II", rom, o + 4)
                if cnt <= 64 and fletcher32(rom[o + 8:o + 16 + cnt * 24]) == chk:
                    blobs |= {struct.unpack_from("<Q", rom, o + 24 + i * 24)[0] & 0xFFFFFF
                              for i in range(cnt) if rom[o + 16 + i * 24] == 0x62}
            o = rom.find(sig, o + 1)
    assert len(blobs) == 1, f"expected one boot blob, found {[hex(b) for b in blobs]}"
    a = blobs.pop()
    pei = zlib.decompress(rom[a + 0x100:a + 0x100 + struct.unpack_from("<I", rom, a + 0x14)[0]])
    return pei[0x20:0x20 + struct.unpack_from("<Q", pei, 0x20 + 32)[0]]


def ffs(fv, guid):
    files, _ = fv_files(fv)
    hit = [fv[o:o + s] for o, s, g in files if g == guid]
    assert len(hit) == 1, f"expected one file {guid}"
    return hit[0]


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--out", default=f"{ROOT}/out")
    args = a.parse_args()
    for path, what in ((UEFIEXTRACT, "UEFIExtract"), (f"{ACPICA_BIN}/iasl", "iasl"), (PRIME_ZIP, "PRIME B350-PLUS 6254")):
        if not os.path.exists(path):
            sys.exit(f"REFUSED: {what} is missing ({path}). Run ./setup.sh --experimental first.")
    if not shutil.which("objdump"):
        sys.exit("REFUSED: objdump (binutils) is needed.")
    roms = {"stock": (STOCK_ZIP, STOCK_306_SHA, "ASUS GL702ZC BIOS 306"),
            "prime": (PRIME_ZIP, PRIME_SHA, "ASUS PRIME B350-PLUS BIOS 6254"),
            "strix": (STRIX_ZIP, STRIX_SHA, "ASUS ROG STRIX B350-F GAMING BIOS 6254")}
    with tempfile.TemporaryDirectory() as tmp:
        for key, (path, want, name) in roms.items():
            rom = load_capsule(path, name)
            if sha(rom) != want:
                sys.exit(f"REFUSED: {path} is not {name}.")
            open(f"{tmp}/{key}.rom", "wb").write(rom)
        print("dumping 306 and STRIX with UEFIExtract...")
        for key in ("stock", "strix"):
            run(UEFIEXTRACT, f"{key}.rom", "all", cwd=tmp)

        os.makedirs(f"{tmp}/dsdt")
        open(f"{tmp}/dsdt/laptop.aml", "wb").write(dsdt_from_dump(f"{tmp}/stock.rom.dump", DSDT_LAPTOP))
        open(f"{tmp}/dsdt/vermeer.aml", "wb").write(dsdt_from_dump(f"{tmp}/strix.rom.dump", DSDT_VERMEER))
        for n in ("laptop", "vermeer"):
            # iasl exits non-zero on the STRIX DSDT (a name defined twice in it) but still writes the whole listing.
            r = subprocess.run([f"{ACPICA_BIN}/iasl", "-d", f"{n}.aml"], cwd=f"{tmp}/dsdt", capture_output=True, text=True)
            if not os.path.exists(f"{tmp}/dsdt/{n}.dsl"):
                sys.exit(f"FAILED: iasl -d {n}.aml\n{r.stdout[-2000:]}{r.stderr[-2000:]}")
        print("building the laptop's DSDT variants...")
        run(sys.executable, "-I", f"{HERE}/make_dsdt.py", f"{tmp}/dsdt/laptop.dsl", f"{tmp}/dsdt/out", f"{tmp}/dsdt/vermeer.dsl")

        stock = open(f"{tmp}/stock.rom", "rb").read()
        lap_fv = stock[0xD80000:0xD80000 + struct.unpack_from("<Q", stock, 0xD80000 + 32)[0]]  # 306's PEI volume
        donor_fv = pei_volume(open(f"{tmp}/prime.rom", "rb").read())
        for name, data in (("laptop_zp", ffs(lap_fv, MODULE_ZP)), ("donor_zp", ffs(donor_fv, MODULE_ZP)),
                           ("donor_mts", ffs(donor_fv, MODULE_VMR))):
            open(f"{tmp}/{name}.bin", "wb").write(data)
        print("converting the laptop's PCIe and GPIO tables...")
        run(sys.executable, "-I", f"{HERE}/dxio_convert.py", *(f"{tmp}/{n}.bin" for n in ("laptop_zp", "donor_zp", "donor_mts")), f"{tmp}/conv")

        print("assembling...")
        out_rom = f"{tmp}/img/{NAME}"
        run(sys.executable, "-I", f"{HERE}/assemble.py", f"{tmp}/prime.rom", f"{tmp}/stock.rom", f"{tmp}/stock.rom.dump",
            f"{tmp}/conv", f"{tmp}/dsdt/out/laptop_dsdt.aml", out_rom)
        img = open(out_rom, "rb").read()
        r = subprocess.run([sys.executable, "-I", f"{HERE}/check.py", out_rom, f"{tmp}/prime.rom", f"{tmp}/stock.rom"],
                           capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"STOP: the image fails its checks:\n{r.stdout[-3000:]}")
        print(r.stdout.strip().splitlines()[-1])
        check_build(img, EXPERIMENTAL_SHA, EXPERIMENTAL_CONTENT, NAME)
        os.makedirs(args.out, exist_ok=True)
        shutil.copy(out_rom, f"{args.out}/{NAME}")
        shutil.copy(out_rom + ".report.md", f"{args.out}/{NAME}.report.md")
        shutil.copy(f"{tmp}/conv/report.json", f"{args.out}/{NAME}.ports.json")  # dxio_convert.py's evidence per port
    print(f"\n{args.out}/{NAME}\n  sha256 {sha(img)}\n"
          f"Next: python3 -I experimental/personalize.py YOUR_READ.bin {shlex.quote(f'{args.out}/{NAME}')} my_experimental.rom")


if __name__ == "__main__":
    main()
