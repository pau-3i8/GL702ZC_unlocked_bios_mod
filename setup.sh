#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Fetches what build.py needs into tools/ (git-ignored), once:
#  - ASUS GL702ZC BIOS 306 and ASUS ROG STRIX B350-F GAMING BIOS 6254 (its Zen 1 microcode), official downloads,
#    checked by SHA-256;
#  - EDK2 (tianocore, BSD-2-Clause-Patent) at a fixed tag, from which only GenSec, GenFfs and LzmaCompress are built.
# With --experimental, also what experimental/build.py needs:
#  - ASUS PRIME B350-PLUS BIOS 6254 (the experimental image's base), official download, checked by SHA-256;
#  - UEFIExtract from LongSoft/UEFITool (BSD-2-Clause) and iasl from open-acpica/acpica (Intel/BSD/GPL-2.0 triple
#    licence), each at a fixed commit, so that the build is byte for byte the published one.
# Needs: git, make, gcc, g++, curl, python3, libuuid headers (uuid-dev); ffmpeg and Pillow only for a custom logo; for
# --experimental also cmake, bison, flex and objdump. Never touches a chip.
set -euo pipefail
cd "$(dirname "$0")"
EXPERIMENTAL=0
case "${1:-}" in
  "") ;;
  --experimental) EXPERIMENTAL=1 ;;
  *) echo "usage: ./setup.sh [--experimental]" >&2; exit 2 ;;
esac
mkdir -p tools

EDK2_URL=${EDK2_URL:-https://github.com/tianocore/edk2.git}
EDK2_TAG=edk2-stable202408

fetch() {  # url file sha256
  if [ ! -f "$2" ]; then
    curl -fL --retry 3 -o "$2.part" "$1"
    mv "$2.part" "$2"
  fi
  echo "$3  $2" | sha256sum -c - || { echo "$2 is not the expected file; delete it and run again." >&2; exit 1; }
}

fetch https://dlcdnets.asus.com/pub/ASUS/GamingNB/GL702ZC/GL702ZCAS306.zip tools/GL702ZCAS306.zip \
  4ea5733734484f170819f049023f467b1479a78764a80f4fe4fd2972bd541458
fetch https://dlcdnets.asus.com/pub/ASUS/mb/BIOS/ROG-STRIX-B350-F-GAMING-ASUS-6254.zip \
  tools/ROG-STRIX-B350-F-GAMING-ASUS-6254.zip 155e91a66b252913e565db0f8d3a123402c79d23343a09e110bd5cbe53124bb9

if [ ! -d tools/edk2 ]; then
  git -c advice.detachedHead=false clone --depth 1 --branch "$EDK2_TAG" "$EDK2_URL" tools/edk2
fi
# A tag can be moved, so check the commit it named when this was published.
[ "$(git -C tools/edk2 rev-parse HEAD)" = b158dad150bf02879668f72ce306445250838201 ] ||
  { echo "tools/edk2 is not $EDK2_TAG; delete it and run again." >&2; exit 1; }
make -C tools/edk2/BaseTools/Source/C -j"$(nproc)" GenSec GenFfs LzmaCompress >tools/basetools.log 2>&1 ||
  { tail -30 tools/basetools.log; echo "EDK2 BaseTools build failed, log in tools/basetools.log" >&2; exit 1; }
ls tools/edk2/BaseTools/Source/C/bin/{GenSec,GenFfs,LzmaCompress} >/dev/null

if [ "$EXPERIMENTAL" = 1 ]; then
  fetch https://dlcdnets.asus.com/pub/ASUS/mb/BIOS/PRIME-B350-PLUS-ASUS-6254.zip \
    tools/PRIME-B350-PLUS-ASUS-6254.zip d2b165fe8de708beb9a58ffe616e57a87d5651463d26ac72b458613c8edce0c7
  pinned() {  # url dir commit: one commit, fetched by its hash
    if [ ! -d "$2/.git" ]; then
      git init -q "$2" && git -C "$2" remote add origin "$1"
      git -C "$2" fetch -q --depth 1 origin "$3"
      git -C "$2" -c advice.detachedHead=false checkout -q FETCH_HEAD
    fi
    [ "$(git -C "$2" rev-parse HEAD)" = "$3" ] || { echo "$2 is not at $3; delete it and run again." >&2; exit 1; }
  }
  pinned "${UEFITOOL_URL:-https://github.com/LongSoft/UEFITool.git}" tools/UEFITool de73942df908b9466c055e15108ac4e4c0b1688c
  pinned "${ACPICA_URL:-https://github.com/open-acpica/acpica.git}" tools/acpica f16a0b4d0f0edd7b78a332fcf507be2187fac21e  # tag R06_28_23
  # NOWERROR: newer GCCs warn on this 2023 ACPICA code, which it builds with -Werror otherwise.
  { cmake -S tools/UEFITool/UEFIExtract -B tools/UEFITool/build/UEFIExtract -DCMAKE_BUILD_TYPE=Release &&
    cmake --build tools/UEFITool/build/UEFIExtract -j"$(nproc)" &&
    make -C tools/acpica -j"$(nproc)" NOWERROR=TRUE iasl; } >tools/experimental.log 2>&1 ||
    { tail -30 tools/experimental.log; echo "UEFIExtract or iasl build failed, log in tools/experimental.log" >&2; exit 1; }
  tools/acpica/generate/unix/bin/iasl -v | grep -q 20230628
  ls tools/UEFITool/build/UEFIExtract/uefiextract >/dev/null
  echo "setup done. Next: python3 -I experimental/build.py"
else
  echo "setup done. Next: python3 -I build.py YOUR_READ_1.bin YOUR_READ_2.bin YOUR_READ_3.bin"
fi
