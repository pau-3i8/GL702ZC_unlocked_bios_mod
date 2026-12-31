// SPDX-License-Identifier: MIT
/** @file
  If the root port's link is narrower than the port or down, toggle Link Disable so the LTSSM goes back
  through Detect and renegotiates the width, with the GPU held in reset through GPU_RST# meanwhile when that pin
  checks out. A plain Retrain Link only goes through Recovery, which does
  not bring back lanes lost at Detect. Runs before PCI enumeration, so nothing behind the port is set up yet.
**/
#include "LinkRetrain.h"

#define CAP_PTR      0x34
#define CAP_ID_PCIE  0x10
#define LNKCAP       0x0C
#define LNKCTL       0x10
#define LNKSTA       0x12
#define LNKCTL_LD    (1 << 4)
#define LNKCTL_RL    (1 << 5)
#define LNKSTA_LT    (1 << 11)
#define LNKSTA_DLLLA (1 << 13)
#define LNKCAP_DLLLA (1u << 20)

STATIC UINT8
FindPcieCap (CONST LINK_RETRAIN_HAL *Hal)
{
  UINT8  Ptr = (UINT8)(Hal->Read16 (CAP_PTR) & 0xFC);
  UINTN  Guard;

  for (Guard = 0; Ptr >= 0x40 && Guard < 48; Guard++) {
    UINT16  Hdr = Hal->Read16 (Ptr);
    if ((Hdr & 0xFF) == CAP_ID_PCIE) {
      return Ptr;
    }
    Ptr = (UINT8)((Hdr >> 8) & 0xFC);
  }
  return 0;
}

// Link up. A port that reports DLLLA (Link Capabilities bit 20) is up only with DLLLA set: the laptop's 03.1 keeps
// reading x16 in Negotiated Link Width with the link down (the author's logs of 4 link-down boots), so width alone lies.
// Ports without DLLLA reporting: training done with a width.
STATIC BOOLEAN
LinkUp (CONST LINK_RETRAIN_HAL *Hal, UINT8 Cap, BOOLEAN Dllla, UINT16 *Sta)
{
  *Sta = Hal->Read16 (Cap + LNKSTA);
  if (Dllla) {
    return (*Sta & LNKSTA_DLLLA) != 0;
  }
  return (*Sta & LNKSTA_LT) == 0 && ((*Sta >> 4) & 0x3F) != 0;
}

STATIC VOID
Record (UINT16 Sta, BOOLEAN Up, UINT8 *Width, UINT8 *Speed)
{
  *Width = Up ? (UINT8)((Sta >> 4) & 0x3F) : 0;
  *Speed = Up ? (UINT8)(Sta & 0xF) : 0;
}

VOID
LinkRetrainRun (CONST LINK_RETRAIN_HAL *Hal, LINK_RETRAIN_STATUS *St)
{
  UINT8    Cap;
  UINT32   LnkCap;
  UINT16   Sta;
  UINT16   Ctl;
  BOOLEAN  Up;
  BOOLEAN  Dllla;
  UINTN    Waited;
  UINT32   Gpio;

  St->Version     = 3;
  St->Result      = LrPortAbsent;
  St->MaxWidth    = 0;
  St->WidthBefore = St->WidthAfter = St->SpeedBefore = St->SpeedAfter = St->Attempts = 0;
  St->GpuReset    = St->Iomux = 0;

  if (Hal->Read16 (0) == 0xFFFF) {
    return;
  }
  Cap = FindPcieCap (Hal);
  // Port type 4 is a root port. The cap must leave room for LNKSTA inside the 256-byte space.
  if (Cap == 0 || Cap > 0xFF - LNKSTA - 1 || ((Hal->Read16 (Cap + 2) >> 4) & 0xF) != 4) {
    St->Result = LrNotRootPort;
    return;
  }
  LnkCap       = Hal->Read32 (Cap + LNKCAP);
  St->MaxWidth = (UINT8)((LnkCap >> 4) & 0x3F);
  Dllla        = (LnkCap & LNKCAP_DLLLA) != 0;

  Up = LinkUp (Hal, Cap, Dllla, &Sta);
  Record (Sta, Up, &St->WidthBefore, &St->SpeedBefore);
  St->WidthAfter = St->WidthBefore;
  St->SpeedAfter = St->SpeedBefore;
  if (Up && St->WidthBefore >= St->MaxWidth) {
    St->Result = LrFullWidth;
    return;
  }

  // Pulse GPU_RST# only if the pin is exactly as the CPM table leaves it: GPIO function, driven high.
  // Anything else means this is not the board we think, so the link is retrained without touching the pin.
  St->Iomux = Hal->IomuxRead ();
  Gpio      = Hal->GpioRead ();
  if (St->Iomux == LR_IOMUX_GPIO && Gpio != 0xFFFFFFFF && (Gpio & (LR_GPIO_OE | LR_GPIO_OUT)) == (LR_GPIO_OE | LR_GPIO_OUT)) {
    St->GpuReset = 1;
  }

  while (St->Attempts < LR_ATTEMPTS) {
    St->Attempts++;
    Ctl = Hal->Read16 (Cap + LNKCTL) & ~LNKCTL_RL;
    Hal->Write16 (Cap + LNKCTL, Ctl | LNKCTL_LD);
    Hal->Stall (LR_DISABLE_US);
    if (St->GpuReset) {
      // Link held disabled while the GPU is in reset, so the port does not train against it.
      Hal->GpioWrite (Gpio & ~(LR_GPIO_OUT | LR_GPIO_W1C));
      Hal->Stall (LR_PERST_US);
      Hal->GpioWrite (Gpio & ~LR_GPIO_W1C);
      Hal->Stall (LR_PERST_EXIT_US);
    }
    Hal->Write16 (Cap + LNKCTL, Ctl & ~LNKCTL_LD);

    for (Waited = 0, Up = FALSE; Waited < LR_LINKUP_US; Waited += LR_POLL_US) {
      Hal->Stall (LR_POLL_US);
      if (LinkUp (Hal, Cap, Dllla, &Sta)) {
        Up = TRUE;
        break;
      }
    }
    if (Up) {
      Hal->Stall (LR_SETTLE_US);
      Up = LinkUp (Hal, Cap, Dllla, &Sta);
    }
    Record (Sta, Up, &St->WidthAfter, &St->SpeedAfter);
    if (Up && St->WidthAfter >= St->MaxWidth) {
      St->Result = LrFixed;
      return;
    }
  }
  St->Result = St->WidthAfter != 0 ? LrStillNarrow : LrLinkDown;
}

BOOLEAN
LinkRetrainNeedReboot (UINT8 Result, UINT8 *Count)
{
  // Missing GPU (port hidden in PEI, or link still down after the retrains): PEI trains again after a reset.
  // The counter ends the run after LR_MAX_REBOOTS, so a dead GPU costs two extra reboots per boot, never a loop.
  if ((Result == LrPortAbsent || Result == LrLinkDown) && *Count < LR_MAX_REBOOTS) {
    (*Count)++;
    return TRUE;
  }
  *Count = 0;
  return FALSE;
}
