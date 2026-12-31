// SPDX-License-Identifier: MIT
/** @file
  Link retrain logic for one PCIe root port, kept free of UEFI services so a host test can drive it
  with a simulated link (src/linkretrain_host_test.c).
**/
#ifndef LINK_RETRAIN_H_
#define LINK_RETRAIN_H_

// GL702ZC: the RX 580 hangs from root port 00:03.1 (x16 lanes 31..16 in the DXIO table).
#define LR_BUS  0
#define LR_DEV  3
#define LR_FUNC 1

// GL702ZC schematic p.90: GPU_PEX_RST# = BUF_PLT_RST# AND GPU_RST#, and GPU_RST# is FCH EGPIO95 (10k pull-down).
// FCH GPIO register at 0xFED81500 + pin * 4: bit 22 output value, bit 23 output enable (the laptop's DSDT STD0/STD3
// use the same bits). IOMUX byte at 0xFED80D00 + pin. The CPM table sets pin 95 to function 1, output high.
#define LR_GPIO_PIN     95
#define LR_GPIO_REG     (0xFED81500 + LR_GPIO_PIN * 4)
#define LR_IOMUX_REG    (0xFED80D00 + LR_GPIO_PIN)
#define LR_IOMUX_GPIO   1
#define LR_GPIO_OUT     (1u << 22)
#define LR_GPIO_OE      (1u << 23)
#define LR_CPU_MASK     0x0FFF0F00  // family and extended model, without base model and stepping
#define LR_CPU_SUMMIT   0x00800F00  // Summit and Pinnacle Ridge (same test as the donor BIOS board modules)
#define LR_GPIO_W1C     (3u << 28)  // interrupt and wake status, write 1 to clear: always written as 0

#define LR_ATTEMPTS        3
#define LR_DISABLE_US      20000    // time the link is held in Disabled
#define LR_PERST_US        100000   // GPU held in reset, link disabled
#define LR_PERST_EXIT_US   100000   // after reset release, before the link is enabled again
#define LR_LINKUP_US       1000000  // wait for the link to come back
#define LR_POLL_US         1000
#define LR_SETTLE_US       100000   // PCIe: 100 ms after link up before config requests to the device
#define LR_MAX_REBOOTS     2        // automatic reboots in a row when the GPU is missing

enum {
  LrFullWidth   = 0,  // nothing to do
  LrFixed       = 1,  // narrow or down before, full width after
  LrStillNarrow = 2,  // link up after the attempts, but still narrower than the port
  LrLinkDown    = 3,  // link not up after the attempts
  LrPortAbsent  = 4,  // port reads all ones: hidden by PEI or not there
  LrNotRootPort = 5   // no PCIe capability, or not a root port
};

#pragma pack(1)
typedef struct {
  UINT8  Version;      // 3
  UINT8  Result;
  UINT8  MaxWidth;     // the root port's Link Capabilities
  UINT8  WidthBefore;  // 0 = link down
  UINT8  WidthAfter;
  UINT8  SpeedBefore;  // 1 = 2.5, 2 = 5, 3 = 8 GT/s; 0 = link down
  UINT8  SpeedAfter;
  UINT8  Attempts;
  UINT8  GpuReset;     // 1 = GPU_RST# pulsed in each attempt, 0 = Link Disable only
  UINT8  Iomux;        // IOMUX byte of the reset pin as found (read only when a retrain is needed)
  UINT8  Reboots;      // automatic reboots in a row that came before this boot
} LINK_RETRAIN_STATUS;
#pragma pack()

typedef struct {
  UINT16 (*Read16)(UINT8 Reg);
  UINT32 (*Read32)(UINT8 Reg);
  VOID   (*Write16)(UINT8 Reg, UINT16 Value);
  VOID   (*Stall)(UINTN Microseconds);
  UINT8  (*IomuxRead)(VOID);
  UINT32 (*GpioRead)(VOID);
  VOID   (*GpioWrite)(UINT32 Value);
} LINK_RETRAIN_HAL;

VOID LinkRetrainRun (CONST LINK_RETRAIN_HAL *Hal, LINK_RETRAIN_STATUS *St);

// TRUE when the caller must reboot; *Count is the reboots-in-a-row counter, updated for the caller to store.
BOOLEAN LinkRetrainNeedReboot (UINT8 Result, UINT8 *Count);

#endif
