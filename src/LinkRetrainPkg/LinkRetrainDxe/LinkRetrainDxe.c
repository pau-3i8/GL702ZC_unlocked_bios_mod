// SPDX-License-Identifier: MIT
/** @file
  LinkRetrainDxe: retrains root port 00:03.1 at DXE dispatch, before PCI enumeration, when its link is
  narrower than the port or down, pulsing the RX 580's GPU_RST# (FCH EGPIO95) meanwhile when the pin checks out.
  If the GPU is still missing (port hidden by PEI, or link down), it cold-resets the machine, at most
  LR_MAX_REBOOTS times in a row (counter in the non-volatile variable LinkRetrainReboots).
  The result goes to the volatile variable LinkRetrainStatus, readable from the OS
  (Linux: /sys/firmware/efi/efivars/LinkRetrainStatus-b94550fe-ac4c-40a0-91f8-6213f141dc8d).
  Config space through CF8/CFC: the registers used are in the first 256 bytes.
**/
#include <Uefi.h>
#include <Library/BaseLib.h>
#include <Library/DebugLib.h>
#include <Library/IoLib.h>
#include <Library/PciCf8Lib.h>
#include <Library/UefiBootServicesTableLib.h>
#include <Library/UefiRuntimeServicesTableLib.h>
#include "LinkRetrain.h"

STATIC EFI_GUID  mStatusGuid = {
  0xb94550fe, 0xac4c, 0x40a0, { 0x91, 0xf8, 0x62, 0x13, 0xf1, 0x41, 0xdc, 0x8d }
};

#define ADDR(Reg)  PCI_CF8_LIB_ADDRESS (LR_BUS, LR_DEV, LR_FUNC, (Reg))

STATIC UINT16 Rd16 (UINT8 Reg) { return PciCf8Read16 (ADDR (Reg)); }
STATIC UINT32 Rd32 (UINT8 Reg) { return PciCf8Read32 (ADDR (Reg)); }
STATIC VOID   Wr16 (UINT8 Reg, UINT16 V) { PciCf8Write16 (ADDR (Reg), V); }
STATIC VOID   Delay (UINTN Us) { gBS->Stall (Us); }
// EGPIO95 is GPU_RST# only on Summit and Pinnacle (the laptop's own CPUs): the experimental BIOS maps board pins to other
// FCH numbers on Matisse and Vermeer (70 vs 143 in its board module). Elsewhere report IOMUX 0, so only Link Disable is used.
STATIC UINT8
Iomux (VOID)
{
  UINT32  Eax;

  AsmCpuid (1, &Eax, NULL, NULL, NULL);
  return (Eax & LR_CPU_MASK) == LR_CPU_SUMMIT ? MmioRead8 (LR_IOMUX_REG) : 0;
}
STATIC UINT32 GpioRd (VOID) { return MmioRead32 (LR_GPIO_REG); }
STATIC VOID   GpioWr (UINT32 V) { MmioWrite32 (LR_GPIO_REG, V); }

EFI_STATUS
EFIAPI
LinkRetrainEntry (
  IN EFI_HANDLE        ImageHandle,
  IN EFI_SYSTEM_TABLE  *SystemTable
  )
{
  STATIC CONST LINK_RETRAIN_HAL  Hal = { Rd16, Rd32, Wr16, Delay, Iomux, GpioRd, GpioWr };
  LINK_RETRAIN_STATUS            St;
  UINT8                          Count;
  UINT8                          Old;
  UINTN                          Size;
  BOOLEAN                        Reboot;
  EFI_STATUS                     Status;

  LinkRetrainRun (&Hal, &St);

  Size = sizeof Count;
  if (gRT->GetVariable (L"LinkRetrainReboots", &mStatusGuid, NULL, &Size, &Count) != EFI_SUCCESS || Size != sizeof Count) {
    Count = 0;
  }
  St.Reboots = Count;
  Old        = Count;
  Reboot     = LinkRetrainNeedReboot (St.Result, &Count);
  Status     = EFI_SUCCESS;
  if (Count != Old) {
    // Non-volatile, written only when the counter changes: on a missing GPU and on the boot after.
    Status = gRT->SetVariable (L"LinkRetrainReboots", &mStatusGuid, EFI_VARIABLE_NON_VOLATILE | EFI_VARIABLE_BOOTSERVICE_ACCESS,
                               sizeof Count, &Count);
  }

  DEBUG ((DEBUG_INFO, "LinkRetrainDxe: result %u max x%u before x%u gen%u after x%u gen%u attempts %u reset %u iomux %u reboots %u%a\n",
          St.Result, St.MaxWidth, St.WidthBefore, St.SpeedBefore, St.WidthAfter, St.SpeedAfter, St.Attempts,
          St.GpuReset, St.Iomux, St.Reboots, Reboot ? " -> reboot" : ""));
  // Volatile: no flash write at every boot.
  gRT->SetVariable (L"LinkRetrainStatus", &mStatusGuid, EFI_VARIABLE_BOOTSERVICE_ACCESS | EFI_VARIABLE_RUNTIME_ACCESS,
                    sizeof St, &St);
  // Without a stored counter a reboot could repeat forever, so a failed write means no reboot.
  if (Reboot && !EFI_ERROR (Status)) {
    gRT->ResetSystem (EfiResetCold, EFI_SUCCESS, 0, NULL);
  }
  return EFI_SUCCESS;
}
