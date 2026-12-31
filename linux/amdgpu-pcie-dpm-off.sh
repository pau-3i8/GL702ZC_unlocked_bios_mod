#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Turns off PCIe DPM in amdgpu (ppfeaturemask bit 0x4, PP_PCIE_DPM_MASK), which avoids the RX 580's SMU dying at boot
# on the GL702ZC. Keeps every other bit of the mask you run now. Writes /etc/modprobe.d/amdgpu-pcie-dpm-off.conf and
# rebuilds the initramfs, because amdgpu loads from it. Run as root; reboot afterwards. Undo: sudo ./amdgpu-pcie-dpm-off.sh --undo
set -euo pipefail
CONF=/etc/modprobe.d/amdgpu-pcie-dpm-off.conf
case "${1:-}" in "" | --undo) ;; *) echo "usage: sudo $0 [--undo]" >&2; exit 2 ;; esac
[ "$(id -u)" = 0 ] || { echo "run as root: sudo $0 $*" >&2; exit 1; }

rebuild_initramfs() {
  if command -v update-initramfs >/dev/null; then update-initramfs -u
  elif command -v dracut >/dev/null; then dracut -f
  elif command -v mkinitcpio >/dev/null; then mkinitcpio -P
  else echo "rebuild your initramfs by hand, then reboot" >&2; fi
}

if [ "${1:-}" = --undo ]; then
  rm -f "$CONF"; rebuild_initramfs; echo "removed $CONF; reboot"; exit 0
fi
if grep -q 'amdgpu.ppfeaturemask=' /proc/cmdline; then
  echo "your kernel command line already sets amdgpu.ppfeaturemask, and it wins over modprobe.d:" >&2
  grep -o 'amdgpu.ppfeaturemask=[^ ]*' /proc/cmdline >&2
  echo "clear bit 0x4 in that value instead (in GRUB: /etc/default/grub, then update-grub)." >&2
  exit 1
fi
# Another modprobe.d file setting the mask could be read after ours and win, so the change would do nothing.
other=$(grep -ls '^[^#]*ppfeaturemask' /etc/modprobe.d/*.conf /run/modprobe.d/*.conf /lib/modprobe.d/*.conf \
  /usr/lib/modprobe.d/*.conf 2>/dev/null | grep -vxF "$CONF" || true)
if [ -n "$other" ]; then
  echo "amdgpu ppfeaturemask is already set in:" >&2
  echo "$other" >&2
  echo "clear bit 0x4 in that value instead, then rebuild the initramfs." >&2
  exit 1
fi
# The running mask, or the kernel's default when amdgpu is not loaded.
cur=$(cat /sys/module/amdgpu/parameters/ppfeaturemask 2>/dev/null || echo 0xfff7bfff)
new=$(printf '0x%08x' $(( cur & ~0x4 )))
echo "# PCIe DPM off for the RX 580 (GL702ZC). Was $cur." > "$CONF"
echo "options amdgpu ppfeaturemask=$new" >> "$CONF"
rebuild_initramfs
echo "wrote $CONF (ppfeaturemask $cur -> $new). Reboot, then check: cat /sys/module/amdgpu/parameters/ppfeaturemask"
