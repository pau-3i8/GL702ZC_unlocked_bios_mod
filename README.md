# unlocked_bios_mod for the ASUS ROG Strix GL702ZC

A modded BIOS for the GL702ZC (AM4 laptop, Ryzen 7 1700, RX 580), built from ASUS's own stock **BIOS 306**: it opens
the hidden AMD menus, updates the microcode, adds Resizable BAR, a bad-RAM page blocker and an RX 580 link watchdog,
raises the PCI address window and can show your own boot logo.

One command takes ASUS's stock 306, your own chip read and, if you want, a picture, and gives you an image ready to
write with an SPI programmer. Your read is only used for your serial number, LAN MAC and Windows key (plus two SPI mode
bytes, see below), and to work out which parts of your chip need writing.

**Status:** running on the author's GL702ZC since 2026-12-31, written as zones over BIOS 306 (the recommended way,
below), built with a custom boot logo; the released file differs from that build only in having ASUS's logo and in
the drivers' debug records (see [Drivers](#drivers)). A whole-chip write of the personalized image has not been done
on hardware yet. Use it only if you can write your backup back with your programmer.

## Contents

- [What it adds, and why](#what-it-adds-and-why)
- [The RX 580 boot failures: fix them in the OS too](#the-rx-580-boot-failures-fix-them-in-the-os-too)
- [You need](#you-need)
- [Building your image](#building-your-image)
- [Flashing: zones or whole chip](#flashing-zones-or-whole-chip)
- [Checking the chip, and why hashes never match a read-back](#checking-the-chip-and-why-hashes-never-match-a-read-back)
- [Going back](#going-back)
- [BIOS settings after flashing](#bios-settings-after-flashing)
- [Custom boot logo](#custom-boot-logo)
- [Windows](#windows)
- [Experimental: Zen 2 and Zen 3 support](#experimental-zen-2-and-zen-3-support)
- [Drivers](#drivers)
- [Repository layout](#repository-layout)
- [Licences and credits](#licences-and-credits)

## What it adds, and why

| Addition | What it does | Why |
|---|---|---|
| **AMD CBS and PBS menus, Chipset tab** | Shows AMD CBS and AMD PBS under Adv. AMI, the Chipset tab (South Bridge, GFX Configuration, North Bridge) and the options ASUS hid in its own Setup. Done by editing ASUS's menu code (AMITSE). | ASUS hides AMD's own menus. They hold the memory clock and timings, Power Supply Idle Control and C-states (the usual fix for Zen 1 idle freezes), and PSPP Policy (PCIe link power). |
| **Tab names** | The two tabs that would both read "Advanced" become "Adv. AMI" and "Adv. ASUS". | After the unlock you cannot tell them apart. |
| **Newer Zen 1 microcode** | `0x08001139` for the Ryzen 7 1700 (`0x800F11`, stock `0x08001137`), `0x08001250` for `0x800F12`, `0x0800100C` for `0x800F10`, taken from ASUS's official ROG STRIX B350-F GAMING BIOS 6254. | The newest microcode ASUS shipped for these CPUs; BIOS 306 is from 2019. |
| **Resizable BAR** | ReBarDxe 0.3 by [xCuri0/ReBarUEFI](https://github.com/xCuri0/ReBarUEFI) (MIT), unchanged. | Lets the CPU map all of the GPU's memory at once instead of a 256 MB window: faster in some games and compute work, and needed for big external GPUs. |
| **PCI window raised from 128 GB to 512 GB** | One byte in the PEI volume: CPU address space 37 to 39 bits. | Stock leaves 128 GB of address space, which large BARs (an eGPU's, with Resizable BAR) and 64 GB of RAM share. |
| **BadRamDxe** (ours) | Adv. AMI > Bad RAM Pages: up to 16 ranges of defective RAM pages (page number = address >> 12, e.g. from a MemTest86 report). The firmware marks them unusable, so every OS skips them. | Keeps a RAM module with a few bad cells usable instead of binning it. |
| **LinkRetrainDxe** (ours) | At every boot it checks the RX 580's PCIe link before the OS starts. If it is narrower than x16 or down, it pulses the GPU's reset line (`GPU_RST#`), retrains the link and retries up to 3 times (4 s at most). If the GPU is still missing it restarts the laptop, **at most twice in a row**, never in a loop. It logs the result (see [Checking it works](#checking-it-works)). | About 1 boot in 10 the RX 580 comes up missing or at x1/x2, decided by firmware link training before any OS. On Windows that is a black screen you can only escape by holding the power button. |
| **Custom boot logo** (optional) | Your picture or animation instead of ASUS's logo, drawn and animated by AMI's own logo code. | It is your laptop. |

Everything else is ASUS's 306 byte for byte: EC firmware, GOP and VBIOS, Secure Boot keys, AGESA, memory training.

## The RX 580 boot failures: fix them in the OS too

This laptop's RX 580 often comes up broken at boot: a black screen, or the AMD driver failing (Linux: SMU replies
`0xFFFF`, then `uvd_v6_0` `-110`; Windows: Device Manager code 43). In the author's logs it was 22 of 47 boots. The
cause is **PCIe DPM** in the AMD driver: in the failed boot traced message by message, the GPU dropped off the bus the
moment the driver sent `PPSMC_MSG_PCIeDPM_Enable`. The lead came from [t2linux/wiki#743](https://github.com/t2linux/wiki/issues/743), where
an intermittent SMU timeout at boot on another AMD GPU was traced to one DPM feature. With PCIe DPM off: 11 of 11
clean GPU starts on Linux, and 20 of 20 boots on Windows. **The BIOS cannot do this: it is a driver setting.**

- **Linux:** `sudo linux/amdgpu-pcie-dpm-off.sh`, then reboot. It clears bit `0x4` of `amdgpu.ppfeaturemask` (keeping
  your other bits) in `/etc/modprobe.d/` and rebuilds the initramfs; `--undo` reverts it. If you already set
  `amdgpu.ppfeaturemask` on the kernel command line or in another modprobe.d file, the script stops: change it there
  instead (the author uses `0xfff7fffb`).
- **Windows:** double-click `windows/rx580_pcie_dpm_off.reg`, reboot (`rx580_pcie_dpm_on.reg` undoes it). **Every AMD
  driver install or update deletes it**: apply it again afterwards. The file writes to display-class subkey `0000`;
  check first, in `regedit`, that `DriverDesc` there is your RX 580 (with a second GPU it can be `0001`).

The rarer fault, the GPU missing from PCI altogether, is what LinkRetrainDxe is for. Its retrain and restart paths
have not yet been seen running on the author's laptop.

## You need

- An SPI programmer (CH341A, a Raspberry Pi, ...) with a SOIC-8 clip **and a 1.8 V adapter**. The chip is a
  Macronix MX25U12835F (some boards are marked MX25U12873F), a **1.8 V** part: 3.3 V can destroy it. Software
  flashing is not possible: ASUS's EZ Flash only takes ASUS-signed files.
- To build: Linux with Python 3, git, make, gcc, g++, curl and libuuid's headers (`uuid-dev` on Debian and
  Ubuntu, `libuuid-devel` on Fedora). For a custom logo also ffmpeg and Pillow
  (your distribution's `python3-pil`, or `pip install pillow` in a virtual environment: `python3 -I` ignores
  `pip install --user`).
- To only personalize a released image: Python 3, on Linux, macOS or Windows.

## Building your image

```bash
# 1. With the laptop off, AC unplugged and the battery disconnected, read the chip three times:
flashrom -p <programmer> -r read1.bin      # e.g. -p ch341a_spi, or -p linux_spi:dev=/dev/spidev0.0,spispeed=512
flashrom -p <programmer> -r read2.bin
flashrom -p <programmer> -r read3.bin
sha256sum read*.bin                        # all three must be identical; if not, fix the clip and read again

# 2. Once: download ASUS's BIOS 306 and 6254 (checked by SHA-256) and build EDK2's GenSec, GenFfs, LzmaCompress
./setup.sh

# 3. Build (optional: put one picture in logo/ first)
python3 -I build.py read1.bin read2.bin read3.bin
```

`build.py` writes into `out/`:

- `unlocked_bios_mod.rom`: the mod, holding nobody's data;
- `unlocked_bios_mod_personal.rom`: the mod with **your** serial, MAC and Windows key (do not share it). Only ASUS's
  GPNV store (`0x37000-0x39FFF`, where the laptop keeps them) and two SPI mode bytes at `0x20043` come from your read;
- `zones.txt`: a flashrom layout with only the zones your chip needs, when a zones-only write is possible;

and prints the flashrom and check commands for your chip. Keep your three reads safe: they are your way back.

Before anything else it rebuilds `unlocked_bios_mod.rom` without a logo and compares it with the released image,
SHA-256 `23aeca3c61926f5f4f89db8785114fadde13d9fddaac0586e489699523684ce2`. That hash identifies the **file**; it
is never what you read back from a chip (see
[Checking the chip](#checking-the-chip-and-why-hashes-never-match-a-read-back)). Normally the build gives exactly
those bytes. If your compressor packs differently (another LZMA or zlib version, a future compiler), the bytes and
the hash change although the firmware does not, so `build.py` then compares content with `canon.py`: it decompresses
every compressed section, hashes what the firmware is made of (leaving out positions, sizes, checksums and padding,
which follow from the compressed sizes) and checks every structure the firmware relies on: volume and file
checksums, alignment, erased free space, and LZMA headers that carry the real size, which the firmware's decoder
needs. Same content and valid structures: it goes on, with a note that those compressed bytes have never been booted.
Anything else: it stops.

**No build tools?** Download `unlocked_bios_mod.rom` from the Releases page (releases are not part of a `git clone`),
check its SHA-256 against the one above, and run
`python3 -I personalize.py unlocked_bios_mod.rom read1.bin read2.bin read3.bin` (standard library only). Same outputs;
only a custom logo needs `build.py`.

## Flashing: zones or whole chip

### Zones only (recommended)

If your chip runs BIOS 306, only three zones change: the microcode (`0x399000-0x39BFFF`), the DXE volume
(`0x607000-0x948FFF`; a logo moves its end) and one 4 KB block of the PEI volume (`0xD90000-0xD90FFF`). Writing only
those **leaves everything else on your chip untouched**, above all the NVRAM (BIOS settings, boot entries) and the
fTPM (the firmware TPM). The scripts write `zones.txt` only when the result is exactly the mod; otherwise they tell
you to write the whole chip.

```bash
flashrom -p <programmer> -l out/zones.txt -i ucode -i dxe -i pei -w out/unlocked_bios_mod_personal.rom
```

### Whole chip

For a chip on another BIOS version (the scripts tell you), or if you want a clean start. Your serial, MAC and Windows
key are kept, but the NVRAM and the fTPM start empty:

- all BIOS settings go back to defaults, and the boot entries go (the firmware usually finds Windows Boot Manager
  again; a Linux entry may need re-adding from a live USB);
- **the fTPM starts empty**: BitLocker asks for its recovery key at the next boot, Windows Hello PINs and anything
  else sealed in the TPM (Linux LUKS keys bound to the TPM, passkeys, some VPN or work certificates) are gone. If
  BitLocker is on, suspend it and note the recovery key **before** writing.

None of this should be a problem, until it is. Writing zones avoids all of it.

```bash
flashrom -p <programmer> -w out/unlocked_bios_mod_personal.rom
```

## Checking the chip, and why hashes never match a read-back

After writing, read the chip back and check it:

```bash
flashrom -p <programmer> -r readback.bin
python3 -I verify.py out/unlocked_bios_mod_personal.rom readback.bin     # prints IDENTICAL or GOOD and exits 0, or MISMATCH
```

A read-back will **not** have the image's SHA-256, and that is normal. As soon as the laptop boots, the firmware
rewrites the NVRAM (settings), the fTPM, a copy of the memory configuration (APCB) and the memory-training data
(APOB). After a zones-only write those areas also still hold your own data, not the image's. So comparing whole files
or hashes says nothing; `verify.py` compares everything except those areas and lists them apart. The author's own
read-backs of four builds all differ from their images only there. Three reads of the chip in a row, without booting
in between, are always identical, which is how you know your clip reads reliably.

## Going back

Write your original read back, whole chip, and check it the same way:

```bash
flashrom -p <programmer> -w read1.bin
flashrom -p <programmer> -r readback.bin && python3 -I verify.py read1.bin readback.bin
```

## BIOS settings after flashing

**Resizable BAR**:

1. Adv. AMI > PCI Subsystem Settings > **Above 4G Decoding = Enabled**.
2. Adv. AMI > CSM Configuration > **CSM Support = Disabled** (ReBarUEFI needs it off; the OS must boot in UEFI mode).
3. Set the BAR size with **ReBarState**, from [ReBarUEFI's releases](https://github.com/xCuri0/ReBarUEFI/releases)
   (Windows: run it as administrator; Linux: build it with CMake from ReBarUEFI's `ReBarState` folder and run it with
   sudo). It asks for a number *n* and stores it in an EFI variable: `0` turns Resizable BAR off, `1` to `31` mean a
   BAR of 2<sup>n</sup> MB (`10` = 1 GB, `11` = 2 GB, `12` = 4 GB), `32` means as large as the card allows. Reboot.
4. **Windows with the RX 580** also needs `windows/rx580_rebar_on.reg` (from the ReBarUEFI wiki, "unsupported AMD
   GPUs"; `rx580_rebar_off.reg` undoes it), and **a BAR of 2 GB at most, `ReBarState` 11**: with 4 GB on a 4 GB card
   DirectX, Vulkan and OpenGL stop working. Like the DPM file, apply it again after every AMD driver install.
5. **Linux** resizes the RX 580's BAR to its full 4 GB by itself once Above 4G Decoding is on, whatever ReBarState
   says; ReBarState matters for Windows and for cards Linux does not resize.

**Bad RAM Pages** (Adv. AMI, enabled by default): enter each defective range as page numbers (address >> 12) from your
memory test. The status line shows how many pages were reserved at this boot.

**What the author also sets** on this laptop, for stability (not needed by the mod):

- Chipset > GFX Configuration > **PSPP Policy = Disabled**: keeps the GPU link from changing speed for power saving.
- AMD CBS > Zen Common Options > **Power Supply Idle Control = Typical Current Idle**, and Adv. AMI > CPU
  Configuration > **C6 Mode = Disabled**: the usual cure for Zen 1 freezes at idle (on Linux,
  `processor.max_cstate=1 idle=nomwait` does the same).
- AMD CBS > UMC Common Options > DDR4 Common Options > DRAM Timing Configuration > I Accept > **Overclock =
  Enabled**, then Memory Clock Speed, to run RAM faster than Auto, which probably holds dual-rank modules to DDR4-2400.

### Checking it works

On Linux:

```bash
grep -m1 microcode /proc/cpuinfo                    # 0x8001139 on a Ryzen 7 1700
sudo od -An -tu1 -j4 /sys/firmware/efi/efivars/LinkRetrainStatus-b94550fe-ac4c-40a0-91f8-6213f141dc8d
```

A good boot reads `3 0 16 16 16 3 3 0 0 0 0`. The bytes: format version (3); result (0 full link, 1 fixed by a
retrain, 2 still narrow, 3 link down, 4 GPU port hidden, 5 not the expected port); maximum width; width before and
after; speed before and after (3 = 8 GT/s); retrain attempts; GPU reset used; the reset pin's IOMUX byte as found
(1 = GPIO, read only when a retrain is needed); automatic restarts before this boot.

## Custom boot logo

Put **one** file in `logo/` (GIF, JPEG, PNG, or a short video) and run `build.py`; with none, ASUS's logo stays. The
converter:

- scales it to fit ASUS's logo area (328x281), keeping its aspect ratio, and centres it on screen;
- resamples animations to 10 frames per second (the firmware shows each frame at least 100 ms, so more would never be
  seen);
- picks **one 16-colour palette for all frames** (Pillow's max-coverage quantizer refined by k-means; one shared
  palette is what stops colours flickering between frames) and dithers with ffmpeg;
- saves a GIF without transparency, with full-size frames, which is what AMI's decoder and the menu unlock need.

A default logo of a few seconds comes out at a few hundred KB at most: ASUS's own is 117 KB, a 44-frame test
animation 341 KB, a still test picture 7 KB. Settings are in `logo/settings.py`: frames per second, colours, box
size, dithering, an optional line of text under the logo, and `MAX_KB` (800). `build.py` warns when you change the
defaults, stops when the GIF is over `MAX_KB`, and always stops when it does not fit in the BIOS (about 4.4 MB
free). The animation plays while POST lasts and stops when POST ends: under 3 s on the author's laptop, so a
44-frame (4.4 s) animation is cut short. Two or three seconds of animation is all that will be seen.

Tested on hardware: a 44-frame animated GIF (the palette was then chosen by ffmpeg; same GIF layout). A still picture
has been converted and built, not booted.

## Windows

`personalize.py`, `verify.py` and `experimental/personalize.py` use only Python's standard library, so they should
run the same in PowerShell with Python installed (`py -3 -I personalize.py ...`); this has not been tried on
Windows. `build.py` and `setup.sh` need Linux: they build EDK2's C tools with make and gcc. On Windows, use WSL
(untested) or download the released image and personalize it. flashrom itself is mainly a Linux tool.

## Experimental: Zen 2 and Zen 3 support

**Never booted, on any laptop.** For testers who can recover a dead BIOS with their programmer and their own backup.
Test first on a Zen 1 or Zen+ CPU (the laptop's own Ryzen 7 1700 is ideal); only if that works, try Zen 2 or Zen 3.
Do not buy a CPU for it before that.

**What it adds over unlocked_bios_mod.** The base changes: instead of the laptop's BIOS 306 (AGESA SummitPI-AM4
1.0.0.7, Zen 1 only), it is ASUS's desktop **PRIME B350-PLUS BIOS 6254** with the GL702ZC's board data moved in.

- AGESA, PSP, SMU and memory-training (ABL) firmware from the donor, with PSP directories for Zen 1, Zen+, Zen 2 and
  Zen 3: the aim is Ryzen 3000 and 5000 support (e.g. Ryzen 9 5900 or 5950X). Also the donor's microcode for every
  family.
- The laptop's board data carried in: PCIe lane map (converted to the donor's format), GPIO table, audio verbs,
  SODIMM memory tables (Zen 1 and Zen+ only, and without the DataBus table, which keeps the donor's format; for
  Zen 2 and Zen 3 the donor's newer memory configuration already has its own SODIMM tables, which are kept), its ACPI
  DSDT (one for Zen 1 and Zen+, a variant for Zen 2 and Zen 3), the EC firmware, the ASUS EC, ACPI and SMBIOS modules
  and Windows key (MSDM) support.
- **65 W Eco limits by default on Zen 2 and Zen 3**: PPT 88 W, TDC 60 A, EDC 90 A, written into the firmware's own
  defaults, so Load Defaults or an NVRAM reset keeps them. The laptop's power stage is sized for 65 W CPUs; a 105 W
  5950X is held to them. AMD CBS's own PBO defaults to Manual with these values. Leave Ai Tweaker / AMD
  Overclocking PBO on **Auto**, which leaves CBS in charge: setting it to Disabled removes the limit (the CPU's own
  142 W).
- The donor's desktop menus: Ai Tweaker, AMD Overclocking (ECO mode, PBO limits, Curve Optimizer, boost override),
  AMD CBS for each family.
- From unlocked_bios_mod: BadRamDxe, LinkRetrainDxe (on Zen 2/3 it only retrains: the GPU reset pin has another
  number there) and ReBarDxe. The donor already has the 512 GB PCI window. Not carried over: the tab names and menu
  unlock (the donor's own menus replace them) and the custom logo.

**What you lose.** It has another flash layout, so it is always a whole-chip write and nothing of your current BIOS
stays: settings, boot entries and the fTPM start empty (see [Whole chip](#whole-chip): suspend BitLocker first).

**Steps.**

1. Read your chip three times, as above. Keep the reads: your way back.
2. Download `unlocked_bios_mod_experimental.rom` from the release; its SHA-256 must be
   `5b93842d787b81e7e4f2943ac7be7d4a976ec52671c184d4da3c8540564d0cdb`. Or build it yourself (Linux; also needs cmake,
   bison, flex and objdump): `./setup.sh --experimental`, then `python3 -I experimental/build.py`, which writes
   `out/unlocked_bios_mod_experimental.rom` and stops unless it is byte for byte the released file or, as for the
   mod, the same content in valid structures.
3. `python3 -I experimental/personalize.py read1.bin unlocked_bios_mod_experimental.rom my_experimental.rom` copies
   ASUS's GPNV store and its four NVRAM variables `CNFG` (LAN MAC), `MFG0`, `OA30` (Windows key) and `Col1`, checks
   that they read back identical and that nothing else changed. It refuses a read that is not from a GL702ZC.
4. Write the whole `my_experimental.rom`, read it back **before the first boot** and check it with
   `python3 -I verify.py my_experimental.rom readback.bin`: it must say IDENTICAL (`verify.py` only knows the run-time
   areas of the normal layout).
5. The first boot can take up to 3 minutes (memory training from scratch). Then check the CPU and microcode, the RX 580
   at PCIe x16, fans, keyboard, battery, Wi-Fi, sound, NVMe, LAN MAC and Windows activation.
6. If it does not boot or misbehaves: write your original read back.

**Known unknowns:** whether it boots at all; display on the RX 580 (the only GPU: a wrong lane map means a black
screen); NVMe on Zen 2 and Zen 3 (lane map inferred); memory training with the donor's tables; the EC (fans, keyboard,
battery); brightness keys on Zen 2 and Zen 3; whether the NIC keeps your MAC; Windows activation; sleep. Please
report what you tried: CPU, what showed on screen, and whether fans, keyboard and display worked.

The image is built only from ASUS's official files and the three drivers above, so it holds nobody's data.
`experimental/build.py` does it in four steps, each its own script: it dumps BIOS 306 and ROG STRIX B350-F GAMING
6254 with [UEFIExtract](https://github.com/LongSoft/UEFITool) and disassembles their DSDTs with
[iasl](https://github.com/open-acpica/acpica); `make_dsdt.py` removes the laptop DSDT's fixed CPU objects (the donor
declares CPUs at boot) and makes a Matisse/Vermeer variant from the STRIX's; `dxio_convert.py` converts the laptop's
PCIe lane and GPIO tables to the donor's format, with the evidence for each port in a report
(`out/unlocked_bios_mod_experimental.rom.ports.json`); `assemble.py` puts it all into the PRIME's image and
`check.py` reads the result back independently. `setup.sh` fetches UEFIExtract and iasl at fixed commits because
iasl writes its own version into the AML, so any other version gives other bytes.

## Drivers

`drivers/` holds the two drivers as they run on the author's laptop, and `src/` their source. `build.py`
refuses any other file.

| File | SHA-256 | Source |
|---|---|---|
| `BadRamDxe.efi` | `1c7637192416a77961950c8a2c9d184728884641da7bc859bde062a90ebb9a3f` | `src/BadRamPkg` |
| `LinkRetrainDxe.efi` | `7b6ea0975830463a2ec66f9175640de8db80afdc8fff5940822f9d7dafd843d5` | `src/LinkRetrainPkg` |

The `.depex` files are the dependency sections EDK2 generated with them. The only change from the build that ran on
the laptop is in the debug record, which EDK2 fills with the build machine's full path to the file: it now holds only
the file name. Code and data are byte-identical.

Rebuilding them needs EDK2 `edk2-stable202408`, GCC and NASM (X64, RELEASE, the platform-neutral package builds):

```bash
git clone --branch edk2-stable202408 https://github.com/tianocore/edk2.git && cd edk2
# Only the submodules these builds need: --recurse-submodules fails at this tag, whose subhook URL no longer exists.
git submodule update --init MdePkg/Library/MipiSysTLib/mipisyst MdeModulePkg/Library/BrotliCustomDecompressLib/brotli \
  BaseTools/Source/C/BrotliCompress/brotli
make -C BaseTools/Source/C
export WORKSPACE=$PWD PACKAGES_PATH=$PWD:/path/to/this/repo/src
. ./edksetup.sh BaseTools
build -a X64 -t GCC5 -b RELEASE -p BadRamPkg/BadRamPkg.dsc
build -a X64 -t GCC5 -b RELEASE -p LinkRetrainPkg/LinkRetrainPkg.dsc
```

Outputs: `Build/<Pkg>/RELEASE_GCC5/X64/<Name>.efi`, depex under `.../<Pkg>/<Name>/<Name>/OUTPUT/`. A rebuild carries
your own path in its debug record and may differ with another compiler, so it has a different hash: test it before
putting it into `build.py`. `src/gen_form.py` regenerates BadRamDxe's menu files. `src/linkretrain_host_test.c`
drives LinkRetrainDxe's logic against a simulated link and reset pin, 133 scenarios:
`gcc -O1 -Wall -Werror -o lrt src/linkretrain_host_test.c && ./lrt`.

## Repository layout

| Path | What |
|---|---|
| `build.py` | the one command: stock 306 + your reads (+ logo) -> images and zones |
| `personalize.py` | released image + your reads -> your image and zones (standard library only) |
| `verify.py` | checks a read-back against the image you wrote |
| `canon.py` | content digest and structure checks, so that a build can be compared with the release however it was compressed |
| `setup.sh` | downloads ASUS's BIOS files and builds the tools into `tools/` (not in the repo); `--experimental` adds what the experimental image needs |
| `mod/` | image editing: menus and tab names, volume repacking, microcode, PCI window, logo conversion |
| `logo/settings.py` | logo settings; your picture goes next to it |
| `drivers/`, `src/` | BadRamDxe and LinkRetrainDxe, prebuilt, and their source |
| `third_party/ReBarUEFI/` | ReBarDxe.ffs 0.3 and its MIT licence |
| `third_party/edk2/` | EDK2's licence, for the EDK2 library code inside the prebuilt drivers |
| `windows/`, `linux/` | the RX 580 driver settings |
| `experimental/` | the experimental image: `build.py` (the one command) and its steps, `personalize.py` |

## Licences and credits

Our code (scripts, BadRamDxe, LinkRetrainDxe) is MIT, see `LICENSE`. ReBarDxe is by xCuri0, MIT
(`third_party/ReBarUEFI/LICENSE`). The prebuilt drivers (ours and ReBarDxe) contain EDK2 library code, licensed
BSD-2-Clause-Patent (`third_party/edk2/License.txt`). EDK2's tools (same licence), UEFIExtract (BSD-2-Clause),
iasl (ACPICA's Intel/BSD/GPL-2.0 licence) and ASUS's BIOS files are downloaded by `setup.sh`, not included. The
released images contain code by ASUS, AMD and AMI, which remains theirs; the MIT licence covers only our part.
The menu unlock follows the Setup data layout used by
[UEFI-Editor](https://github.com/BoringBoredom/UEFI-Editor), and the experimental image's board port the method of
[am4ever](https://github.com/asadityas67/am4ever) (GPL-2.0); in both cases their approach, not their code.

No warranty. Writing a BIOS chip can leave a laptop unable to start until you write your backup back.
